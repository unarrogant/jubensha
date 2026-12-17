from fastapi import HTTPException

from app.application.game.stage_poll import valid_player_token
from app.infrastructure.repositories.room import RoomRepository
from app.application.role.service import RoleService
from app.infrastructure.scripts.bundle import ScriptBundleLoader
from app.application.game.service import GameService
from app.application.game.snapshot import RoomSync
from app.application.investigation.service import InvestigationService
from app.application.messaging.service import MessageService
from app.application.messaging.dm import DMService
from app.infrastructure.realtime.manager import connection_manager
from app.infrastructure.agent.idempotency import IdempotencyService
from app.infrastructure.agent.checkpoint import RedisCheckpointFactory
from app.infrastructure.realtime.room_lock import RedisRoomExecutionLock
from app.application.agent.service import DMAgentService
from app.application.game.orchestrator import GameOrchestratorService
from app.services.reasoning_service import ReasoningService
from app.application.expression.service import ExpressionAssistantService

room_repository = RoomRepository()
bundle_loader = ScriptBundleLoader()
idempotency_service = IdempotencyService()
checkpoint_factory = RedisCheckpointFactory()
execution_lock = RedisRoomExecutionLock()
role_service = RoleService(
    room_repository=room_repository,
    bundle_loader=bundle_loader,
)
game_service = GameService(room_repository=room_repository, bundle_loader=bundle_loader)
investigation_service = InvestigationService(
    room_repository=room_repository, bundle_loader=bundle_loader
)
room_sync = RoomSync(bundle_loader, game_service, investigation_service)
message_service = MessageService(room_repository=room_repository, bundle_loader=bundle_loader)
dm_service = DMService(
    room_repository=room_repository,
)
reasoning_service = ReasoningService(
    room_repository=room_repository,
    bundle_loader=bundle_loader,
)
expression_assistant = ExpressionAssistantService()
dm_agent_service = DMAgentService(
    room_repository=room_repository,
    bundle_loader=bundle_loader,
    investigation_service=investigation_service,
    reasoning_service=reasoning_service,
    idempotency_service=idempotency_service,
    checkpoint_factory=checkpoint_factory,
)
game_orchestrator_service = GameOrchestratorService(
    room_repository=room_repository,
    bundle_loader=bundle_loader,
    game_service=game_service,
    dm_agent_service=dm_agent_service,
    dm_service=dm_service,
    connection_manager=connection_manager,
    execution_lock=execution_lock,
)


def require_player(room_id: str, player_id: str, token: str) -> tuple[dict, dict]:
    room = room_repository.get(room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="房间不存在")
    player = next((p for p in room["players"] if p["id"] == player_id), None)
    if player is None or not valid_player_token(room, player_id, token):
        raise HTTPException(
            status_code=403, detail="无法确认本局玩家身份，请使用加入房间时的标签页"
        )
    return room, player
