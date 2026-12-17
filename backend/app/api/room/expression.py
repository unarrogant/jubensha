import asyncio
import logging

from fastapi import APIRouter, Header, HTTPException

from app.api.room.runtime import expression_assistant, require_player
from app.schemas.players import ExpressionRequest, ExpressionResponse

router = APIRouter()
logger = logging.getLogger(__name__)


@router.post(
    "/{room_id}/players/{player_id}/expression",
    response_model=ExpressionResponse,
)
async def assist_expression(
    room_id: str,
    player_id: str,
    request: ExpressionRequest,
    x_player_token: str = Header(default=""),
):
    require_player(room_id, player_id, x_player_token)
    try:
        expression_assistant.validate_input(request)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    try:
        return await asyncio.wait_for(
            asyncio.to_thread(expression_assistant.assist, request),
            timeout=21,
        )
    except asyncio.TimeoutError as error:
        raise HTTPException(
            status_code=504,
            detail="The language assistant timed out. Please try again.",
        ) from error
    except Exception as error:
        logger.exception("English expression assistance failed in room %s", room_id)
        raise HTTPException(
            status_code=502,
            detail="The language assistant is temporarily unavailable. Please try again.",
        ) from error
