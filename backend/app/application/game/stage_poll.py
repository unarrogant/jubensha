"""Stage timing decisions. Final accusations are stored and counted separately."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import compare_digest
from uuid import uuid4

from app.schemas.game import StagePollCommand


def voter_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def valid_player_token(room: dict, player_id: str, token: str) -> bool:
    digest = room.get("stage_voter_keys", {}).get(player_id)
    return bool(token and digest and compare_digest(digest, voter_digest(token)))


def public_poll(room: dict, now: datetime) -> dict | None:
    poll = room.get("stage_poll")
    if not poll:
        return None
    status = poll["status"]
    if status == "open" and now >= datetime.fromisoformat(poll["expires_at"]):
        status = "expired"
    ballots = poll["ballots"]
    return {
        "id": poll["id"], "action": poll["action"], "status": status,
        "expires_at": poll["expires_at"], "required": poll["required"],
        "agreed": sum(ballots.values()), "voted_ids": list(ballots),
    }


def update_stage_poll(room: dict, command: StagePollCommand, now: datetime | None = None) -> dict:
    """Run inside repository.mutate, including the final deadline update."""
    now = now or datetime.now(timezone.utc)
    game = room.get("game", {})
    if room["status"] != "playing" or not game.get("stage_deadline"):
        raise ValueError("当前阶段没有可调整的倒计时")
    deadline = datetime.fromisoformat(game["stage_deadline"])
    if deadline <= now or game["stage_started_at"] != command.stage_started_at:
        raise ValueError("阶段已结束，请查看最新进度")

    player_id = command.player_id
    voters = {p["id"] for p in room["players"]}
    if player_id not in voters or not valid_player_token(room, player_id, command.token):
        raise PermissionError("无法确认本局投票身份")

    current = public_poll(room, now)
    if command.action in ("extend", "advance"):
        if player_id != room["host_player_id"]:
            raise PermissionError("只有房主可以发起阶段投票")
        if current and current["status"] == "open":
            raise ValueError("已有进行中的阶段投票")
        # A late retry of a start request must not create another poll.
        if command.poll_id != (current["id"] if current else None):
            raise ValueError("投票状态已更新，请重试")
        poll = room["stage_poll"] = {
            "id": uuid4().hex, "action": command.action, "status": "open",
            "expires_at": min(now + timedelta(seconds=60), deadline).isoformat(),
            "required": max(2, len(voters) - 1), "ballots": {player_id: True},
        }
    else:
        if not current or current["status"] != "open" or current["id"] != command.poll_id:
            raise ValueError("这项提议已结束")
        poll = room["stage_poll"]
        ballots = poll["ballots"]
        if player_id in ballots:
            raise ValueError("你已经参与过这次投票")
        ballots[player_id] = command.action == "agree"
        agreed = sum(ballots.values())
        if agreed >= poll["required"]:
            poll["status"] = "passed"
            if poll["action"] == "extend":
                game["stage_deadline"] = (deadline + timedelta(minutes=5)).isoformat()
                game["stage_duration_seconds"] += 300
            else:
                # The normal stage scheduler owns initial clues, announcements and endings.
                game["stage_deadline"] = now.isoformat()
        elif len(voters) - len(ballots) + agreed < poll["required"]:
            poll["status"] = "rejected"
    return public_poll(room, now)
