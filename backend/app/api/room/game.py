from fastapi import APIRouter, Header, HTTPException
from app.api.room.runtime import (
    game_service,
    game_orchestrator_service,
    room_repository,
    require_player,
)
from app.application.game.stage_poll import update_stage_poll
from app.infrastructure.realtime.manager import connection_manager
from app.schemas.game import (
    GameStatePublic,
    StagePollCommand,
    PeerReviewCreate,
    PeerReviewResponse,
    PeerReviewStatus,
    VoteCreate,
    VoteResponse,
    VoteStatus,
)

router = APIRouter()


@router.get(
    "/{room_id}/state",
    response_model=GameStatePublic,
)
async def get_game_state(room_id: str):
    try:
        return game_service.get_public_state(room_id)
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


@router.post("/{room_id}/stage-poll", response_model=GameStatePublic)
async def stage_poll(room_id: str, data: StagePollCommand):
    try:
        updated = room_repository.mutate(room_id, lambda room: update_stage_poll(room, data))
        if updated is None:
            raise FileNotFoundError("房间不存在")
        _, poll = updated
        if poll["status"] == "passed" or data.action in {"advance", "extend"}:
            game_orchestrator_service.timer_changed(room_id)
        state = game_service.get_public_state(room_id)
        await connection_manager.broadcast_room(
            room_id=room_id,
            event={"type": "STAGE_POLL_UPDATED", "game": state},
        )
        return state
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get(
    "/{room_id}/vote",
    response_model=VoteStatus,
)
async def get_vote_status(room_id: str, player_id: str, x_player_token: str = Header(default="")):
    require_player(room_id, player_id, x_player_token)
    try:
        return game_service.get_vote_status(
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
    "/{room_id}/vote",
    response_model=VoteResponse,
)
async def cast_vote(room_id: str, data: VoteCreate, x_player_token: str = Header(default="")):
    require_player(room_id, data.player_id, x_player_token)
    try:
        result = game_service.cast_vote(
            room_id=room_id,
            player_id=data.player_id,
            suspect_id=data.suspect_id,
        )
        room_repository.record_event(
            room_id,
            "VOTE_CAST",
            actor_player_id=data.player_id,
            target_player_id=data.suspect_id,
            payload={
                "vote_count": result["vote_count"],
                "required_votes": result["required_votes"],
            },
        )
        await connection_manager.broadcast_room(
            room_id=room_id,
            event={
                "type": "VOTE_UPDATED",
                "vote_count": result["vote_count"],
                "required_votes": result["required_votes"],
            },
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
    "/{room_id}/peer-review",
    response_model=PeerReviewStatus,
)
async def get_peer_review_status(
    room_id: str, player_id: str, x_player_token: str = Header(default="")
):
    require_player(room_id, player_id, x_player_token)
    try:
        return game_service.get_peer_review_status(room_id, player_id)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post(
    "/{room_id}/peer-review",
    response_model=PeerReviewResponse,
)
async def submit_peer_review(
    room_id: str, data: PeerReviewCreate, x_player_token: str = Header(default="")
):
    require_player(room_id, data.player_id, x_player_token)
    try:
        result = game_service.submit_peer_review(
            room_id=room_id,
            player_id=data.player_id,
            best_speaker_id=data.best_speaker_id,
            best_reasoner_id=data.best_reasoner_id,
        )
        room_repository.record_event(
            room_id,
            "PEER_REVIEW_SUBMITTED",
            actor_player_id=data.player_id,
            payload={
                "best_speaker_id": data.best_speaker_id,
                "best_reasoner_id": data.best_reasoner_id,
                "submitted_count": result["submitted_count"],
            },
        )
        await connection_manager.broadcast_room(
            room_id=room_id,
            event={
                "type": "PEER_REVIEW_UPDATED",
                "submitted_count": result["submitted_count"],
                "required_count": result["required_count"],
                "results_revealed": result["results_revealed"],
            },
        )
        return result
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
