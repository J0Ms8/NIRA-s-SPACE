import ipaddress
import logging
import time
from collections import defaultdict

from fastapi import Depends, HTTPException, Request, Response, status

from app.config.settings import Settings
from app.gateway.auth.dependencies import AuthActor, get_current_actor, get_settings_dep
from app.storage.redis_client import QueueNamespaces, RedisWrapper

logger = logging.getLogger("nira.gateway.rate_limit")

type IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def _parse_trusted_networks(cidrs: list[str]) -> list[IPNetwork]:
    networks: list[IPNetwork] = []
    for raw in cidrs:
        item = (raw or "").strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid trusted proxy CIDR: %s", item)
    return networks


def _is_trusted_proxy(ip: IPAddress, networks: list[IPNetwork]) -> bool:
    return any(ip in net for net in networks)


def resolve_client_ip(request: Request, settings: Settings) -> str:
    """Resolve client IP, trusting X-Forwarded-For only when peer is a trusted proxy."""
    peer_host = request.client.host if request.client and request.client.host else ""
    if not peer_host:
        return "unknown"

    try:
        peer_ip = ipaddress.ip_address(peer_host)
    except ValueError:
        # Non-IP peer hosts (e.g., Starlette 'testclient') are never trusted proxies.
        return peer_host

    trusted_nets = _parse_trusted_networks(settings.trusted_proxy_networks)
    if not trusted_nets or not _is_trusted_proxy(peer_ip, trusted_nets):
        return str(peer_ip)

    xff_header = request.headers.get("X-Forwarded-For", "")
    if not xff_header:
        return str(peer_ip)

    # Walk right-to-left to find the right-most hop not in trusted_proxy_networks.
    hops = [part.strip() for part in xff_header.split(",") if part.strip()]
    last_valid_ip: IPAddress | None = None
    for hop in reversed(hops):
        try:
            hop_ip = ipaddress.ip_address(hop)
        except ValueError:
            break
        last_valid_ip = hop_ip
        if not _is_trusted_proxy(hop_ip, trusted_nets):
            return str(hop_ip)

    if last_valid_ip is not None:
        return str(last_valid_ip)
    return str(peer_ip)


class RateLimiter:
    """Per-actor minute-window rate limiter backed by Redis (or in-memory for isolated tests)."""

    def __init__(self, backend: str = "redis") -> None:
        self.backend = backend
        self._memory_counters: dict[str, int] = defaultdict(int)

    def _prune_stale_buckets(self, current_bucket: int) -> None:
        suffix = f":{current_bucket}"
        stale = [k for k in self._memory_counters if not k.endswith(suffix)]
        for k in stale:
            self._memory_counters.pop(k, None)

    def _increment_memory(self, key: str, current_bucket: int) -> int:
        self._prune_stale_buckets(current_bucket)
        self._memory_counters[key] += 1
        return self._memory_counters[key]

    async def check(
        self,
        *,
        actor_key: str,
        limit_rpm: int,
        redis_wrapper: RedisWrapper | None,
    ) -> tuple[bool, int, int]:
        bucket = int(time.time() // 60)
        reset_seconds = 60 - int(time.time() % 60)
        key = QueueNamespaces.rate_limit_key(actor_key, bucket)

        if self.backend == "memory" or redis_wrapper is None:
            count = self._increment_memory(key, bucket)
        else:
            try:
                count = int(await redis_wrapper.client.incr(key))
                if count == 1:
                    await redis_wrapper.client.expire(key, 65)
            except Exception as exc:
                # Fail open on Redis outage with bounded, pruned memory fallback.
                logger.warning(
                    "Redis rate limiter unavailable (%s); using pruned in-memory fallback",
                    exc.__class__.__name__,
                )
                count = self._increment_memory(key, bucket)

        remaining = max(0, limit_rpm - count)
        allowed = count <= limit_rpm
        return allowed, remaining, reset_seconds


async def _apply_limit(
    *,
    request: Request,
    response: Response,
    actor_key: str,
    limit: int,
) -> None:
    limiter: RateLimiter = request.app.state.rate_limiter
    redis_wrapper: RedisWrapper | None = getattr(request.app.state, "redis_wrapper", None)
    allowed, remaining, reset_seconds = await limiter.check(
        actor_key=actor_key, limit_rpm=limit, redis_wrapper=redis_wrapper
    )
    rl_headers = {
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": str(remaining),
        "X-RateLimit-Reset": str(reset_seconds),
    }
    request.state.rate_limit_headers = rl_headers
    for header_name, header_val in rl_headers.items():
        response.headers[header_name] = header_val
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={
                "Retry-After": str(reset_seconds),
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset_seconds),
            },
        )


async def enforce_rate_limit(
    request: Request,
    response: Response,
    actor: AuthActor = Depends(get_current_actor),
    settings: Settings = Depends(get_settings_dep),
) -> AuthActor:
    actor_key = f"key:{actor.api_key_id}" if actor.api_key_id else f"user:{actor.user_id}"
    limit = actor.rate_limit_rpm or settings.rate_limit_default_rpm
    await _apply_limit(request=request, response=response, actor_key=actor_key, limit=limit)
    return actor


async def enforce_auth_rate_limit(
    request: Request,
    response: Response,
    settings: Settings = Depends(get_settings_dep),
) -> None:
    """Rate limit unauthenticated auth endpoints (register/login/refresh/bootstrap) by IP + path."""
    client_ip = resolve_client_ip(request, settings)
    route_tag = request.url.path.rsplit("/", 1)[-1] or "auth"
    actor_key = f"auth:{route_tag}:{client_ip}"
    await _apply_limit(
        request=request,
        response=response,
        actor_key=actor_key,
        limit=settings.auth_rate_limit_rpm,
    )
