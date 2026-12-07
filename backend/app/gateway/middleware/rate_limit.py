import time
from collections import defaultdict

from fastapi import Depends, HTTPException, Request, Response, status

from app.config.settings import Settings
from app.gateway.auth.dependencies import AuthActor, get_current_actor, get_settings_dep
from app.storage.redis_client import QueueNamespaces, RedisWrapper


class RateLimiter:
    """Per-actor minute-window rate limiter backed by Redis (or in-memory for isolated tests)."""

    def __init__(self, backend: str = "redis") -> None:
        self.backend = backend
        self._memory_counters: dict[str, int] = defaultdict(int)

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
            # Prune stale buckets lazily
            stale = [k for k in self._memory_counters if not k.endswith(f":{bucket}")]
            for k in stale:
                self._memory_counters.pop(k, None)
            self._memory_counters[key] += 1
            count = self._memory_counters[key]
        else:
            try:
                count = int(await redis_wrapper.client.incr(key))
                if count == 1:
                    await redis_wrapper.client.expire(key, 65)
            except Exception:
                # Fail open on Redis outage rather than bricking health/dev loops,
                # while keeping memory fallback isolated.
                self._memory_counters[key] += 1
                count = self._memory_counters[key]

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
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    client_ip = forwarded or (request.client.host if request.client else "unknown")
    route_tag = request.url.path.rsplit("/", 1)[-1] or "auth"
    actor_key = f"auth:{route_tag}:{client_ip}"
    await _apply_limit(
        request=request,
        response=response,
        actor_key=actor_key,
        limit=settings.auth_rate_limit_rpm,
    )
