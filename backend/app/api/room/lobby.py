from fastapi import APIRouter, Header, HTTPException
from secrets import token_urlsafe

from app.api.room.runtime import (
    game_orchestrator_service,
    game_service,
    role_service,
    room_repository,
    require_player,
)
from app.api.room.lifecycle import (
    cancel_empty_room_cleanup,
    cancel_waiting_player_cleanup,
    schedule_empty_room_cleanup,
)
from app.api.room.events import broadcast_lobby
from app.api.room.runtime import bundle_loader
from app.application.game.snapshot import build_player_list
from app.application.game.stage_poll import voter_digest
from app.infrastructure.realtime.manager import connection_manager
from app.schemas.players import PlayerJoin, PlayerJoinResponse, PlayerListItem
from app.schemas.room import (
    RoomCreate,
    RoomCreateResponse,
    RoomListItem,
    RoomPublic,
    RoomStart,
    RoomExit,
    RoomExitResponse,
)

router = APIRouter()


@router.post(
    "",
    response_model=RoomCreateResponse,
    status_code=201,
)
async def create_room(data: RoomCreate):
    try:
        token = token_urlsafe(32)
        room = room_repository.create(
            script_id=data.script_id,
            host_name=data.host_name,
            voter_key=voter_digest(token),
        )
        schedule_empty_room_cleanup(room["id"])
        room_repository.record_event(
            room["id"],
            "ROOM_CREATED",
            actor_player_id=room.get("host_player_id"),
            payload={"host_name": data.host_name},
        )
        return {**room, "stage_vote_token": token}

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
    "",
    response_model=list[RoomListItem],
)
async def list_waiting_rooms():
    return room_repository.list_waiting_public()


@router.get(
    "/{room_id}",
    response_model=RoomPublic,
)
async def get_room(room_id: str):
    room = room_repository.get(room_id)

    if room is None:
        raise HTTPException(status_code=404, detail="房间不存在")

    return room


@router.post("/{room_id}/join", response_model=PlayerJoinResponse, status_code=201)
async def join_room(
    room_id: str,
    data: PlayerJoin,
):
    try:
        token = token_urlsafe(32)
        player = room_repository.join(
            room_id=room_id,
            name=data.name,
            voter_key=voter_digest(token),
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if player is None:
        raise HTTPException(
            status_code=404,
            detail="房间不存在",
        )

    schedule_empty_room_cleanup(room_id)
    room = room_repository.get(room_id)
    room_repository.record_event(
        room_id,
        "PLAYER_JOINED",
        actor_player_id=player.get("id"),
        payload={"player_name": player.get("name")},
    )
    await broadcast_lobby(room)
    return {**player, "stage_vote_token": token}


@router.get(
    "/{room_id}/players",
    response_model=list[PlayerListItem],
)
async def list_room_players(room_id: str):
    room = room_repository.get(room_id)

    if room is None:
        raise HTTPException(
            status_code=404,
            detail="房间不存在",
        )

    return build_player_list(room, bundle_loader.load(room["script_id"], room["script_version"]))


@router.post(
    "/{room_id}/start",
    response_model=RoomPublic,
)
async def start_room(room_id: str, data: RoomStart, x_player_token: str = Header(default="")):
    room, _ = require_player(room_id, data.host_player_id, x_player_token)
    if room["host_player_id"] != data.host_player_id:
        raise HTTPException(
            status_code=403,
            detail="只有房主可以开始游戏",
        )

    if room["player_count"] != room["required_players"]:
        raise HTTPException(
            status_code=400,
            detail=f"需要正好{room['required_players']}名玩家才能开始",
        )

    try:
        role_service.assign_roles(room_id)
        game_service.initialize(room_id)
        started_room = room_repository.start(room_id)
        room_repository.record_event(
            room_id,
            "GAME_STARTED",
            actor_player_id=data.host_player_id,
            payload={
                "player_count": started_room.get("player_count"),
                "required_players": started_room.get("required_players"),
            },
        )
        for player in started_room.get("players", []):
            room_repository.record_event(
                room_id,
                "ROLE_ASSIGNED",
                actor_player_id=player.get("id"),
                payload={"character_id": player.get("character_id")},
            )
        await broadcast_lobby(started_room, "GAME_STARTED")
        game_orchestrator_service.start(started_room["id"])
        return started_room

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


@router.post(
    "/{room_id}/exit",
    response_model=RoomExitResponse,
)
async def exit_room(room_id: str, data: RoomExit, x_player_token: str = Header(default="")):
    room, _ = require_player(room_id, data.player_id, x_player_token)
    if room.get("status") == "waiting":
        cancel_waiting_player_cleanup(room_id, data.player_id)
        try:
            result = room_repository.remove_waiting_player(room_id, data.player_id)
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(
                status_code=404 if isinstance(error, FileNotFoundError) else 400,
                detail=str(error),
            ) from error

        if result["destroyed"]:
            cancel_empty_room_cleanup(room_id)
            game_orchestrator_service.stop(room_id)
            connection_manager.remove_room(room_id)
            room_repository.destroy(room_id)
            return {
                **result,
                "destroyed": True,
            }

        room_repository.record_event(
            room_id,
            "PLAYER_EXITED",
            actor_player_id=data.player_id,
            payload={"remaining_players": result["remaining_players"]},
        )
        updated_room = room_repository.get(room_id)
        if updated_room is not None:
            await broadcast_lobby(updated_room)
        return result

    if room.get("status") != "ended":
        raise HTTPException(
            status_code=400,
            detail="游戏结束后才能退出房间",
        )

    try:
        result = room_repository.mark_player_exited(
            room_id=room_id,
            player_id=data.player_id,
        )
    except (FileNotFoundError, ValueError) as error:
        raise HTTPException(
            status_code=404 if isinstance(error, FileNotFoundError) else 400,
            detail=str(error),
        ) from error

    if not result["destroyed"]:
        room_repository.record_event(
            room_id,
            "PLAYER_EXITED",
            actor_player_id=data.player_id,
            payload={"remaining_players": result["remaining_players"]},
        )
    if result["destroyed"]:
        cancel_empty_room_cleanup(room_id)
        game_orchestrator_service.stop(room_id)
        connection_manager.remove_room(room_id)
        room_repository.destroy(room_id)

    return result
