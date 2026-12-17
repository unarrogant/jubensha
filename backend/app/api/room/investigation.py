from fastapi import APIRouter, Header, HTTPException
import re
from fastapi.responses import FileResponse

from app.api.room.runtime import (
    bundle_loader,
    investigation_service,
    require_player,
    room_repository,
)
from app.api.room.events import push_private_message
from app.infrastructure.scripts.loader import PROJECT_ROOT
from app.application.game.clues import player_clues
from app.schemas.investigation import (
    EnterLocationRequest,
    InspectObjectRequest,
    InvestigationMessage,
    InvestigationLocationsPublic,
)
from app.schemas.clue import CluePublic

router = APIRouter()


@router.get(
    "/{room_id}/investigation/locations",
    response_model=InvestigationLocationsPublic,
)
async def list_investigation_locations(
    room_id: str,
    player_id: str,
    x_player_token: str = Header(default=""),
):
    require_player(room_id, player_id, x_player_token)
    try:
        return investigation_service.list_visible_locations(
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


@router.post(
    "/{room_id}/investigation/enter",
    response_model=InvestigationMessage,
)
async def enter_location(
    room_id: str,
    data: EnterLocationRequest,
    x_player_token: str = Header(default=""),
):
    require_player(room_id, data.player_id, x_player_token)
    try:
        result = investigation_service.enter_location(
            room_id=room_id,
            player_id=data.player_id,
            location_id=data.location_id,
            with_objects=True,
        )
        room_repository.record_event(
            room_id,
            "LOCATION_ENTERED",
            actor_player_id=data.player_id,
            payload={"location_id": data.location_id, "message": result.get("message")},
        )

        await push_private_message(
            room_id=room_id,
            player_id=data.player_id,
            content=result["message"],
        )

        return result
    except FileNotFoundError as error:
        raise HTTPException(
            status_code=404,
            detail=str(error),
        ) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post(
    "/{room_id}/investigation/inspect",
    response_model=InvestigationMessage,
)
async def inspect_object(
    room_id: str,
    data: InspectObjectRequest,
    x_player_token: str = Header(default=""),
):
    require_player(room_id, data.player_id, x_player_token)
    try:
        result = investigation_service.inspect_object(
            room_id=room_id,
            player_id=data.player_id,
            location_id=data.location_id,
            object_text=data.object_text,
        )
        room_repository.record_event(
            room_id,
            "OBJECT_INSPECTED",
            actor_player_id=data.player_id,
            payload={
                "location_id": data.location_id,
                "object_text": data.object_text,
                "clue_id": result.get("clue_id"),
                "message": result.get("message"),
            },
        )
        if result.get("clue_id"):
            room_repository.record_event(
                room_id,
                "CLUE_RELEASED",
                actor_player_id=data.player_id,
                target_player_id=data.player_id,
                payload={
                    "clue_id": result["clue_id"],
                    "source": "investigation",
                    "location_id": data.location_id,
                    "object_text": data.object_text,
                },
            )

        await push_private_message(
            room_id=room_id,
            player_id=data.player_id,
            content=result["message"],
            clue_ids=([result["clue_id"]] if result.get("clue_id") else []),
        )

        return result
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
    "/{room_id}/players/{player_id}/clues",
    response_model=list[CluePublic],
)
async def list_my_clues(
    room_id: str,
    player_id: str,
    x_player_token: str = Header(default=""),
):
    room, player = require_player(room_id, player_id, x_player_token)

    bundle = bundle_loader.load(
        room["script_id"],
        room["script_version"],
    )

    return player_clues(room, player, bundle)


@router.get("/{room_id}/players/{player_id}/clues/{clue_id}/image")
async def clue_image(
    room_id: str, player_id: str, clue_id: str, x_player_token: str = Header(default="")
):
    _, player = require_player(room_id, player_id, x_player_token)
    match = re.fullmatch(r"clue[_-]?0*([0-9]+)", clue_id)
    if not match or clue_id not in player.get("clue_ids", []):
        raise HTTPException(status_code=404, detail="线索图片不存在")
    path = PROJECT_ROOT / "public" / "img" / f"clue{match[1]}.jpg"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="线索图片不存在")
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})
