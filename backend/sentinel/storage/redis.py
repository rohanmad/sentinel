import redis.asyncio as aioredis


def connect(url: str, *, blocking_reads: bool = False) -> aioredis.Redis:
    """Workers use bounded timeouts; long-lived pub/sub listeners must not time out between messages."""
    if blocking_reads:
        return aioredis.from_url(url, socket_timeout=None, health_check_interval=30)
    return aioredis.from_url(url, socket_timeout=30, socket_connect_timeout=5, health_check_interval=30)
