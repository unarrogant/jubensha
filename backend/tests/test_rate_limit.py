import time

import pytest
from redis import Redis
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app.config import get_storage_config
from app.infrastructure.observability import metrics
from app.infrastructure.rate_limit import (
    TOKEN_BUCKET_LUA,
    RateLimitMiddleware,
    TokenBucket,
)

SETTINGS = {
    "enabled": True,
    "read_per_sec": 10,
    "read_burst": 3,
    "write_per_sec": 1,
    "write_burst": 1,
    "trust_proxy": False,
}


class FakeRedis:
    """Records EVALSHA traffic and answers with a fixed allow/deny verdict."""

    def __init__(self, *, allow=True):
        self.allow = allow
        self.loaded_script = None
        self.calls = []

    def script_load(self, script):
        self.loaded_script = script
        return "sha-1"

    def evalsha(self, sha, num_keys, key, capacity, refill, now, cost):
        self.calls.append(
            {"sha": sha, "key": key, "capacity": capacity, "refill": refill, "cost": cost}
        )
        return [1 if self.allow else 0, 100]


class BrokenRedis(FakeRedis):
    def evalsha(self, *args):
        raise ConnectionError("redis is down")


def _client(redis):
    async def endpoint(request):
        return JSONResponse({"ok": True})

    app = Starlette(
        routes=[Route("/api/rooms", endpoint, methods=["GET", "POST"])],
    )
    app.add_middleware(RateLimitMiddleware, bucket=TokenBucket(redis), settings=SETTINGS)
    metrics.reset()
    return TestClient(app)


def test_lua_script_is_registered_once_and_reused_by_sha():
    redis = FakeRedis()
    bucket = TokenBucket(redis)

    bucket.consume("k", capacity=5, refill_per_sec=1)
    bucket.consume("k", capacity=5, refill_per_sec=1)

    assert redis.loaded_script == TOKEN_BUCKET_LUA
    assert {call["sha"] for call in redis.calls} == {"sha-1"}
    assert len(redis.calls) == 2


def test_write_and_read_traffic_use_separate_buckets():
    redis = FakeRedis()
    client = _client(redis)

    client.get("/api/rooms")
    client.post("/api/rooms")

    keys = [call["key"] for call in redis.calls]
    assert len(keys) == 2
    assert keys[0].endswith(":r")
    assert keys[1].endswith(":w")
    assert keys[0] != keys[1]


def test_bucket_profile_follows_the_http_method():
    redis = FakeRedis()
    _client(redis).post("/api/rooms")

    call = redis.calls[0]
    assert (call["capacity"], call["refill"], call["cost"]) == (1, 1, 1)


def test_over_budget_client_gets_429_with_retry_headers():
    redis = FakeRedis(allow=False)

    response = _client(redis).post("/api/rooms")

    assert response.status_code == 429
    assert response.json()["detail"] == "请求过于频繁，请稍后再试"
    assert response.headers["retry-after"] == "1"
    assert response.headers["x-ratelimit-limit"] == "1"
    assert metrics.snapshot()["families"]["ratelimit"]["rejected"]["errors"] == 1


def test_rate_limit_fails_open_when_redis_is_unavailable():
    response = _client(BrokenRedis()).get("/api/rooms")

    assert response.status_code == 200
    assert metrics.snapshot()["families"]["ratelimit"]["fail_open"]["errors"] == 1


def test_disabled_limiter_never_touches_redis():
    redis = FakeRedis()
    app = Starlette(
        routes=[Route("/api/rooms", lambda request: JSONResponse({}), methods=["POST"])],
    )
    app.add_middleware(
        RateLimitMiddleware,
        bucket=TokenBucket(redis),
        settings={**SETTINGS, "enabled": False},
    )

    assert TestClient(app).post("/api/rooms").status_code == 200
    assert redis.calls == []


def _live_redis():
    try:
        client = Redis.from_url(get_storage_config()["redis_url"], decode_responses=True)
        client.ping()
    except Exception as error:
        pytest.skip(f"no local redis: {error}")
    return client


def test_lua_bucket_blocks_then_refills_on_real_redis():
    client = _live_redis()
    bucket = TokenBucket(client)
    key = "script-kill:test:ratelimit:unit"
    client.delete(key)
    try:
        verdicts = [
            bucket.consume(key, capacity=2, refill_per_sec=1)[0]
            for _ in range(4)
        ]
        assert verdicts == [True, True, False, False]

        time.sleep(1.1)
        assert bucket.consume(key, capacity=2, refill_per_sec=1)[0] is True
    finally:
        client.delete(key)
