from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse

DISCORD_HOSTS = {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}


class TargetError(ValueError):
    pass


async def validate_target(channel: str, url: str, allow_private: bool = False) -> str:
    """Reject alert targets that would let users make the server call internal addresses."""
    parsed = urlparse(url)
    if parsed.scheme != "https" and not (allow_private and parsed.scheme == "http"):
        raise TargetError("target must be an https URL")
    host = parsed.hostname
    if not host:
        raise TargetError("target has no host")
    if channel == "discord" and (host not in DISCORD_HOSTS or not parsed.path.startswith("/api/webhooks/")):
        raise TargetError("discord targets must be Discord webhook URLs")
    if allow_private:
        return url
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, parsed.port or 443, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise TargetError(f"cannot resolve {host}") from exc
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if not addr.is_global:
            raise TargetError("target resolves to a non-public address")
    return url
