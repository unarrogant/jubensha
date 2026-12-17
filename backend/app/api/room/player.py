from fastapi import APIRouter, Header, HTTPException
from app.api.room.runtime import bundle_loader, message_service, require_player, room_repository
from app.schemas.players import CharacterPrivate
from app.infrastructure.realtime.manager import connection_manager
from app.api.room.runtime import room_sync
from app.application.game.snapshot import character_card
from app.schemas.message import PlayerPrivateMessageCreate, PlayerPrivateMessagePublic
from app.schemas.dm import DMMessagePublic

router = APIRouter()


@router.get("/{room_id}/players/{player_id}/character", response_model=CharacterPrivate)
async def get_my_character(
    room_id: str,
    player_id: str,
    x_player_token: str = Header(default=""),
):
    room, player = require_player(room_id, player_id, x_player_token)

    if room["status"] not in {"playing", "ended"}:
        raise HTTPException(
            status_code=400,
            detail="游戏尚未开始",
        )

    bundle = bundle_loader.load(room["script_id"], room["script_version"])
    try:
        return character_card(room, player, bundle)
    except ValueError as error:
        raise HTTPException(status_code=404, detail="角色资料不存在") from error


@router.get("/{room_id}/players/{player_id}/sync")
async def sync_room(
    room_id: str, player_id: str, since: str = "", x_player_token: str = Header(default="")
):
    room, player = require_player(room_id, player_id, x_player_token)
    try:
        return room_sync.snapshot(room, player, since)
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail="暂时无法加载本局角色或剧本资料。") from error


@router.post(
    "/{room_id}/messages",
    response_model=PlayerPrivateMessagePublic,
    status_code=201,
)
async def send_message(
    room_id: str,
    data: PlayerPrivateMessageCreate,
    x_player_token: str = Header(default=""),
):
    require_player(room_id, data.player_id, x_player_token)
    try:
        message = message_service.send_player_message(
            room_id=room_id,
            player_id=data.player_id,
            content=data.content,
        )
        room_repository.record_event(
            room_id,
            "PLAYER_MESSAGE",
            actor_player_id=data.player_id,
            payload={"message_id": message.get("id"), "content": data.content},
        )
        await connection_manager.send_to_player(
            room_id, data.player_id, {"type": "CHAT_MESSAGE", "message": message}
        )
        return message
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        ) from error
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        ) from error


@router.get(
    "/{room_id}/messages",
    response_model=list[PlayerPrivateMessagePublic | DMMessagePublic],
)
async def list_messages(room_id: str, player_id: str, x_player_token: str = Header(default="")):
    require_player(room_id, player_id, x_player_token)
    try:
        return message_service.list_messages(
            room_id=room_id,
            player_id=player_id,
        )
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        ) from error
    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error),
        ) from error
