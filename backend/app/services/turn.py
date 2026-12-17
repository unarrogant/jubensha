import base64
import hashlib
import hmac
import time


def create_turn_credentials(
    secret: str,
    player_id: str,
    ttl_seconds: int,
    now: int | None = None,
) -> dict[str, object]:
    expires_at = (int(time.time()) if now is None else now) + ttl_seconds
    username = f"{expires_at}:{player_id}"
    digest = hmac.new(
        secret.encode("utf-8"),
        username.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    return {
        "username": username,
        "credential": base64.b64encode(digest).decode("ascii"),
        "expires_at": expires_at,
    }
