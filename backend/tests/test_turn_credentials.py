import base64
import hashlib
import hmac

from app.services.turn import create_turn_credentials


def test_turn_credentials_use_coturn_rest_auth_format():
    credentials = create_turn_credentials(
        secret="shared-secret",
        player_id="player-123",
        ttl_seconds=3600,
        now=1_700_000_000,
    )
    username = "1700003600:player-123"
    expected = base64.b64encode(
        hmac.new(
            b"shared-secret",
            username.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode("ascii")

    assert credentials == {
        "username": username,
        "credential": expected,
        "expires_at": 1_700_003_600,
    }
