from __future__ import annotations

import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST

from sentinel import metrics
from sentinel.api.deps import check_rate_limit, hash_key
from sentinel.api.live import LiveHub
from sentinel.api.routes import router
from sentinel.config import Settings, get_settings
from sentinel.storage.db import create_pool
from sentinel.storage.redis import connect


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.pool = await create_pool(settings.database_url, max_size=20)
        app.state.redis = connect(settings.redis_url)
        app.state.pubsub_redis = connect(settings.redis_url, blocking_reads=True)
        app.state.http = httpx.AsyncClient(timeout=10, headers={"User-Agent": settings.user_agent})
        app.state.hub = LiveHub(app.state.redis, app.state.pubsub_redis)
        await app.state.hub.start()
        try:
            yield
        finally:
            await app.state.hub.stop()
            await app.state.http.aclose()
            await app.state.redis.aclose()
            await app.state.pubsub_redis.aclose()
            await app.state.pool.close()

    app = FastAPI(
        title="Sentinel",
        description="Real-time GNSS interference detection from public ADS-B data",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and path not in ("/api/health",):
            key = request.headers.get("x-api-key")
            identity = f"key:{hash_key(key)[:16]}" if key else f"ip:{client_ip(request)}"
            limit = settings.api_rate_limit_per_minute
            if path == "/api/accounts" and request.method == "POST":
                identity, limit = f"signup:{client_ip(request)}", 5
            allowed, remaining = await check_rate_limit(request.app.state.redis, identity, limit)
            if not allowed:
                return JSONResponse(
                    {"detail": "rate limit exceeded"}, status_code=429, headers={"Retry-After": "60"}
                )
            response = await call_next(request)
            response.headers["X-RateLimit-Remaining"] = str(remaining)
            return response
        return await call_next(request)

    # Registered last so it runs outermost and times the rate limiter too.
    @app.middleware("http")
    async def observe(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        # Label by route template, never the raw path, to keep cardinality bounded.
        metrics.HTTP_REQUESTS.labels(
            request.method, getattr(route, "path", "unmatched"), str(response.status_code)
        ).observe(time.perf_counter() - t0)
        return response

    app.include_router(router)

    @app.websocket("/ws/live")
    async def live(ws: WebSocket):
        await ws.app.state.hub.serve(ws)

    @app.get("/metrics", include_in_schema=False)
    async def metrics_endpoint():
        return Response(metrics.render(), media_type=CONTENT_TYPE_LATEST)

    return app


def client_ip(request: Request) -> str:
    # X-Real-IP is overwritten by our nginx proxy; X-Forwarded-For can be set by the client.
    real = request.headers.get("x-real-ip")
    if real:
        return real.strip()
    return request.client.host if request.client else "unknown"
