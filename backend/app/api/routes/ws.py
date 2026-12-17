from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.config import get_turn_config
from app.application.game.stage_poll import valid_player_token
from app.services.turn import create_turn_credentials

from app.api.room.chat import question_pending, submit_question
from app.api.room.runtime import room_repository, room_sync
from app.api.room.lifecycle import (
    cancel_empty_room_cleanup,
    cancel_waiting_player_cleanup,
    schedule_waiting_player_cleanup,
)
from app.infrastructure.realtime.manager import connection_manager

router = APIRouter()


@router.websocket("/{room_id}/ws")
async def room_websocket(websocket: WebSocket, room_id: str, player_id: str):
    room = room_repository.get(room_id)

    if room is None:
        await websocket.close(code=1008)
        return

    player = None

    for item in room.get("players", []):
        if item.get("id") == player_id:
            player = item
            break

    # 浏览器通过握手头传递凭证，避免写入 URL 和访问日志。只回显协议名。
    protocols = websocket.scope.get("subprotocols", [])
    token = next((p.removeprefix("player.") for p in protocols if p.startswith("player.")), "")
    if player is None or "room" not in protocols or not valid_player_token(room, player_id, token):
        await websocket.close(code=1008)
        return

    await connection_manager.connect(
        room_id,
        player_id,
        websocket,
        subprotocol="room",
    )
    cancel_empty_room_cleanup(room_id)
    cancel_waiting_player_cleanup(room_id, player_id)

    try:
        await websocket.send_json(
            {
                "type": "CONNECTED",
                "room_id": room_id,
                "player_id": player_id,
            }
        )

        turn_config = get_turn_config()
        if turn_config:
            credentials = create_turn_credentials(
                secret=turn_config["secret"],
                player_id=player_id,
                ttl_seconds=turn_config["ttl_seconds"],
            )
            await websocket.send_json(
                {
                    "type": "TURN_CREDENTIALS",
                    "urls": turn_config["urls"],
                    **credentials,
                }
            )

        # Re-read after registering the socket so a change during the handshake is not lost.
        room = room_repository.get(room_id)
        player = next((p for p in (room or {}).get("players", []) if p["id"] == player_id), None)
        if not player or not valid_player_token(room, player_id, token):
            await websocket.close(code=1008)
            return
        try:
            snapshot = room_sync.snapshot(room, player)
        except (ValueError, FileNotFoundError):
            await websocket.send_json(
                {"type": "ERROR", "message": "暂时无法加载本局角色或剧本资料。"}
            )
            await websocket.close(code=1011)
            return
        snapshot["question_pending"] = question_pending(room, player_id)
        await websocket.send_json(
            {
                "type": "LOBBY_UPDATED" if room["status"] == "waiting" else "ROOM_SYNC",
                **snapshot,
            }
        )

        connected_player_ids = [
            item for item in connection_manager.get_player_ids(room_id) if item != player_id
        ]

        await websocket.send_json(
            {
                "type": "VOICE_PEERS",
                "player_ids": connected_player_ids,
                "players": [
                    {
                        "id": connected_player["id"],
                        "name": connected_player["name"],
                        "muted": connection_manager.is_muted(room_id, connected_player["id"]),
                    }
                    for connected_player in room.get("players", [])
                    if connected_player["id"] in connected_player_ids
                ],
            }
        )

        await connection_manager.broadcast_room(
            room_id=room_id,
            event={
                "type": "VOICE_PEER_JOINED",
                "player_id": player_id,
                "player_name": player["name"],
                "muted": True,
            },
            exclude_player_id=player_id,
        )

        while True:
            data = await websocket.receive_json()

            if data.get("type") == "PING":
                await websocket.send_json(
                    {
                        "type": "PONG",
                    }
                )
            elif data.get("type") == "VOICE_STATE":
                muted = data.get("muted")

                if not isinstance(muted, bool):
                    await websocket.send_json(
                        {
                            "type": "ERROR",
                            "message": "语音状态缺少 muted 布尔值",
                        }
                    )
                    continue

                connection_manager.set_muted(room_id, player_id, muted)
                await connection_manager.broadcast_room(
                    room_id=room_id,
                    event={
                        "type": "VOICE_STATE_CHANGED",
                        "player_id": player_id,
                        "player_name": player["name"],
                        "muted": muted,
                    },
                )
            elif data.get("type") in {
                "WEBRTC_OFFER",
                "WEBRTC_ANSWER",
                "WEBRTC_ICE_CANDIDATE",
            }:
                target_player_id = data.get("target_player_id")

                if not target_player_id or target_player_id == player_id:
                    await websocket.send_json(
                        {
                            "type": "ERROR",
                            "message": "WebRTC 信令缺少有效目标玩家",
                        }
                    )
                    continue

                target_exists = any(
                    item.get("id") == target_player_id for item in room.get("players", [])
                )

                if not target_exists:
                    await websocket.send_json(
                        {
                            "type": "ERROR",
                            "message": "目标玩家不在房间内",
                        }
                    )
                    continue

                await connection_manager.send_to_player(
                    room_id=room_id,
                    player_id=target_player_id,
                    event={
                        "type": data["type"],
                        "from_player_id": player_id,
                        "offer": data.get("offer"),
                        "answer": data.get("answer"),
                        "candidate": data.get("candidate"),
                    },
                )
            elif data.get("type") == "PLAYER_PRIVATE_MESSAGE":
                await submit_question(room_id, player_id, data.get("content", ""))
            else:
                await websocket.send_json(
                    {
                        "type": "ERROR",
                        "message": "不支持的消息类型",
                    }
                )

    except WebSocketDisconnect:
        pass

    finally:
        player_disconnected = connection_manager.disconnect(
            room_id,
            player_id,
            websocket,
        )

        if player_disconnected and connection_manager.get_player_ids(room_id):
            current_room = room_repository.get(room_id)
            if current_room and current_room.get("status") == "waiting":
                schedule_waiting_player_cleanup(room_id, player_id)
            else:
                await connection_manager.broadcast_room(
                    room_id=room_id,
                    event={
                        "type": "VOICE_PEER_LEFT",
                        "player_id": player_id,
                        "player_name": (player or {}).get("name", ""),
                    },
                    exclude_player_id=player_id,
                )
