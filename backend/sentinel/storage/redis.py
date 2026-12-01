import redis.asyncio as aioredis


def connect(url: str, *, blocking_reads: bool = False, max_connections: int = 64) -> aioredis.Redis:
    """Workers use bounded timeouts; long-lived pub/sub listeners must not time out between messages."""
    if blocking_reads:
        return aioredis.from_url(url, socket_timeout=None, health_check_interval=30)
    # Under a burst, wait briefly for a free connection instead of failing the request outright.
    pool = aioredis.BlockingConnectionPool.from_url(
        url,
        max_connections=max_connections,
        timeout=5,
        socket_timeout=30,
        socket_connect_timeout=5,
        health_check_interval=30,
    )
    return aioredis.Redis(connection_pool=pool)
