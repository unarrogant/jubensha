import os

from dotenv import load_dotenv


load_dotenv()


def get_deepseek_config() -> dict[str, str]:
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()

    if not api_key:
        raise RuntimeError("缺少 DEEPSEEK_API_KEY")

    return {
        "api_key": api_key,
        "base_url": os.getenv(
            "DEEPSEEK_BASE_URL",
            "https://api.deepseek.com",
        ),
        "model": os.getenv(
            "DEEPSEEK_MODEL",
            "deepseek-v4-pro",
        ),
        "public_model": os.getenv(
            "DEEPSEEK_PUBLIC_MODEL",
            "deepseek-chat",
        ),
        # DeepSeek 思考模式会要求后续请求完整回传 reasoning_content。
        # 当前 LangGraph 历史消息不保证保留该字段，因此默认关闭，
        # 避免连续私聊或工具调用时触发 400。
        "thinking": os.getenv(
            "DEEPSEEK_THINKING",
            "disabled",
        ),
    }


def get_storage_config() -> dict[str, str]:
    """Read the required hybrid storage URLs from environment variables."""
    return {
        "redis_url": os.getenv("REDIS_URL", "redis://localhost:6379/0").strip(),
        "mysql_url": os.getenv("MYSQL_URL", "").strip(),
    }


def get_turn_config() -> dict[str, object] | None:
    """Return TURN REST API settings when TURN is configured."""
    secret = os.getenv("TURN_SHARED_SECRET", "").strip()
    urls = [
        url.strip()
        for url in os.getenv("TURN_URLS", "").split(",")
        if url.strip()
    ]
    if not secret or not urls:
        return None

    return {
        "secret": secret,
        "urls": urls,
        "ttl_seconds": max(300, _int("TURN_CREDENTIAL_TTL_SECONDS", 43200)),
    }


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def get_rate_limit_config() -> dict[str, object]:
    """Per-client token buckets shared by all workers through Redis."""
    return {
        "enabled": os.getenv("RATE_LIMIT_ENABLED", "1").strip() != "0",
        "read_per_sec": _int("RATE_LIMIT_READ_RATE", 40),
        "read_burst": _int("RATE_LIMIT_READ_BURST", 120),
        "write_per_sec": _int("RATE_LIMIT_WRITE_RATE", 12),
        "write_burst": _int("RATE_LIMIT_WRITE_BURST", 40),
        # Set only when a reverse proxy terminates TLS in front of uvicorn,
        # otherwise any client can forge X-Forwarded-For to dodge its bucket.
        "trust_proxy": os.getenv("RATE_LIMIT_TRUST_PROXY", "0").strip() == "1",
    }
