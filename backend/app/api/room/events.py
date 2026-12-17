from app.api.room.runtime import bundle_loader, dm_service, room_repository, room_sync
from app.application.game.snapshot import build_player_list, build_room_public
from app.infrastructure.realtime.manager import connection_manager


async def broadcast_lobby(room: dict, event_type: str = "LOBBY_UPDATED") -> None:
    bundle = (
        None
        if room["status"] == "waiting"
        else bundle_loader.load(room["script_id"], room["script_version"])
    )
    await connection_manager.broadcast_room(
        room_id=room["id"],
        event={
            "type": event_type,
            "room": build_room_public(room),
            "players": build_player_list(room, bundle),
        },
    )


async def push_private_message(
    room_id: str,
    player_id: str,
    content: str,
    clue_ids: list[str] | None = None,
    *,
    reply: bool = False,
) -> dict:
    message = dm_service.send_private(
        room_id=room_id,
        player_id=player_id,
        content=content,
        clue_ids=clue_ids,
        reply=reply,
    )

    room = room_repository.get(room_id)
    player = next((p for p in room["players"] if p["id"] == player_id), None)
    progress = (
        room_sync.progress(room, player)
        if player and (clue_ids or room["game"]["stage_id"] == "investigation")
        else None
    )
    await connection_manager.send_to_player(
        room_id=room_id,
        player_id=player_id,
        event={
            "type": "PRIVATE_MESSAGE",
            "reply": reply,
            "progress": progress,
            "message": message,
        },
    )

    return message
