from __future__ import annotations

import hashlib
import time

import asyncpg
import redis.asyncio as aioredis
from fastapi import Depends, Header, HTTPException, Request

from sentinel.config import Settings


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.pool


def get_redis(request: Request) -> aioredis.Redis:
    return request.app.state.redis


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def hash_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


async def current_user(
    x_api_key: str | None = Header(default=None),
    pool: asyncpg.Pool = Depends(get_pool),
) -> asyncpg.Record:
    if not x_api_key:
        raise HTTPException(401, "missing X-API-Key header")
    user = await pool.fetchrow(
        "SELECT id, email, created_at FROM users WHERE api_key_hash = $1", hash_key(x_api_key)
    )
    if user is None:
        raise HTTPException(401, "invalid API key")
    return user


async def check_rate_limit(
    redis: aioredis.Redis, identity: str, limit: int, window_s: int = 60
) -> tuple[bool, int]:
    """Fixed-window counter. Returns (allowed, remaining)."""
    bucket = int(time.time() // window_s)
    key = f"rl:{identity}:{bucket}"
    async with redis.pipeline(transaction=True) as p:
        p.incr(key)
        p.expire(key, window_s + 5)
        count, _ = await p.execute()
    return count <= limit, max(0, limit - count)
