import logging

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from redis import Redis
from app.api.router import api_router
from app.api.room.lifecycle import room_cleanup_lifespan
from app.config import get_rate_limit_config, get_storage_config
from app.infrastructure.observability import (
    RequestContextMiddleware,
    configure_logging,
    metrics,
)
from app.infrastructure.rate_limit import RateLimitMiddleware, TokenBucket
from app.infrastructure.scripts.loader import CONTENT_ROOT

configure_logging()
logger = logging.getLogger("app.main")

app=FastAPI(
    title="幕间戏语",
    version="0.1.0",
    lifespan=room_cleanup_lifespan,
)


def _install_rate_limit() -> bool:
    """Add the Redis token-bucket limiter, or run without it.

    Rate limiting must never be a new reason for the game to be unavailable,
    so a Redis failure at boot only costs the protection layer.
    """
    try:
        settings = get_rate_limit_config()
        client = Redis.from_url(get_storage_config()["redis_url"], decode_responses=True)
        app.add_middleware(RateLimitMiddleware, bucket=TokenBucket(client), settings=settings)
    except Exception as error:
        logger.warning("rate limit disabled reason=%s", error)
        return False
    return bool(settings["enabled"])


_limit_enabled = _install_rate_limit()

# Added after CORS so it is the outermost layer: every response, including a
# 429 or a preflight, carries the request id and is measured.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    # Vite moves to the next port when 5173 is occupied (for example 5174).
    # Keep local development same-origin through the proxy without rejecting
    # the browser's CORS preflight on that alternate port.
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(RequestContextMiddleware)

app.include_router(
    api_router,
    prefix="/api"
)

@app.get("/api/health")
async def health():
    return {
        "status":"ok",
        "message":"剧本杀后端运行正常",
        "rate_limit":"enabled" if _limit_enabled else "disabled",
    }


@app.get("/api/metrics")
async def runtime_metrics():
    """Latency histograms per route plus internal storage timings."""
    return metrics.snapshot()

class PublicImages(StaticFiles):
    """Keep script data and private clue cards out of the public asset routes."""

    async def get_response(self, path, scope):
        image = Path(path)
        if (
            image.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
            or image.name.lower().startswith("clue")
        ):
            raise HTTPException(status_code=404)
        return await super().get_response(path, scope)


app.mount(
    "/content",
    PublicImages(directory=CONTENT_ROOT),
    name="content",
)

# 线索卡图片由房间接口按玩家归属单独提供。
PUBLIC_IMAGE_ROOT = Path(__file__).resolve().parents[2] / "public" / "img"
if PUBLIC_IMAGE_ROOT.is_dir():
    app.mount(
        "/img",
        PublicImages(directory=PUBLIC_IMAGE_ROOT),
        name="public-images",
    )
