"""Redis backed token-bucket rate limiting shared by every worker.

The bucket refill is a Lua script so read-check-write happens in one atomic
round trip; two concurrent requests from the same client can never both draw
the last token.
"""

import time
from typing import Any

from redis import Redis
from starlette.responses import JSONResponse

from app.config import get_rate_limit_config
from app.infrastructure.observability import metrics

# KEYS[1] bucket, ARGV = capacity, refill_per_sec, now_ms, cost
TOKEN_BUCKET_LUA = """
local capacity = tonumber(ARGV[1])
local refill = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])

local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])

if tokens == nil then
  tokens = capacity
end
if ts == nil then
  ts = now
end

local elapsed = now - ts
if elapsed < 0 then
  elapsed = 0
end
tokens = math.min(capacity, tokens + (elapsed / 1000) * refill)

local allowed = 0
if tokens >= cost then
  allowed = 1
  tokens = tokens - cost
end

redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('PEXPIRE', KEYS[1], math.ceil((capacity / refill) * 1000) + 1000)

return {allowed, math.floor(tokens * 100)}
"""

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Room websocket handshakes and DM turns are cheap; script/content reads are
# the chatty ones from the lobby poller, so they get the generous bucket.
EXEMPT_PREFIXES = ("/ws", "/img", "/content")


class TokenBucket:
    def __init__(self, redis_client: Redis, *, script_sha: str | None = None):
        self._client = redis_client
        self._sha = script_sha or self._client.script_load(TOKEN_BUCKET_LUA)

    def consume(self, key: str, *, capacity: int, refill_per_sec: int, cost: int = 1) -> tuple[bool, int]:
        allowed, tokens = self._client.evalsha(
            self._sha,
            1,
            key,
            capacity,
            refill_per_sec,
            int(time.time() * 1000),
            cost,
        )
        return bool(allowed), int(tokens) // 100


class RateLimitMiddleware:
    """Pure ASGI limiter that answers over-budget clients with HTTP 429."""

    def __init__(self, app, bucket: TokenBucket, settings: dict[str, Any] | None = None) -> None:
        self.app = app
        self.bucket = bucket
        self.settings = settings or get_rate_limit_config()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not self.settings["enabled"]:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path.startswith(EXEMPT_PREFIXES):
            await self.app(scope, receive, send)
            return

        is_write = scope.get("method") in WRITE_METHODS
        if is_write:
            capacity = self.settings["write_burst"]
            refill = self.settings["write_per_sec"]
        else:
            capacity = self.settings["read_burst"]
            refill = self.settings["read_per_sec"]

        try:
            allowed, remaining = self.bucket.consume(
                f"script-kill:ratelimit:{self._client_key(scope)}:{'w' if is_write else 'r'}",
                capacity=capacity,
                refill_per_sec=refill,
            )
        except Exception:
            # A Redis outage must not take the game down; fail open and let the
            # error surface through the health check instead.
            metrics.increment("ratelimit", "fail_open")
            await self.app(scope, receive, send)
            return

        if allowed:
            await self.app(scope, receive, send)
            return

        metrics.increment("ratelimit", "rejected")
        scope["rate_limited"] = True
        retry_after = max(1, int(capacity / refill))
        response = JSONResponse(
            status_code=429,
            content={"detail": "请求过于频繁，请稍后再试", "retry_after": retry_after},
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": str(capacity),
                "X-RateLimit-Remaining": str(max(0, remaining)),
            },
        )
        await response(scope, receive, send)

    def _client_key(self, scope) -> str:
        client = scope.get("client")
        remote = client[0] if client else "unknown"
        if not self.settings["trust_proxy"]:
            return remote

        for key, value in scope.get("headers", []):
            if key.decode("latin-1").lower() == "x-forwarded-for":
                return value.decode("latin-1").split(",")[0].strip() or remote
        return remote
