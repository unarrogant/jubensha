from collections.abc import Callable

from fastapi import WebSocket, WebSocketDisconnect

from app.interfaces.ports import EventPublisherPort


class ConnectionManager(EventPublisherPort):
    def is_muted(self, room_id: str, player_id: str) -> bool:
        return self._muted.get((room_id, player_id), True)

    def set_muted(self, room_id: str, player_id: str, muted: bool) -> None:
        self._muted[room_id, player_id] = muted

    def __init__(self):
        self._muted: dict[tuple[str, str], bool] = {}
        self.on_room_empty: Callable[[str], None] | None = None
        self.connections:dict[
            str,
            dict[str,list[WebSocket]],
        ]={}

    async def connect(
        self,
        room_id: str,
        player_id: str,
        websocket: WebSocket,
        subprotocol: str | None = None,
    )->None:
        await websocket.accept(subprotocol=subprotocol)

        room_connections=self.connections.setdefault(
            room_id,
            {},
        )

        player_connections=room_connections.setdefault(
            player_id,
            [],
        )

        player_connections.append(websocket)

    def disconnect(
        self,
        room_id:str,
        player_id: str,
        websocket: WebSocket,
    )->bool:
        room_connections = self.connections.get(room_id)

        if room_connections is None:
            return False

        player_connections = room_connections.get(player_id)

        if player_connections is None:
            return False

        if websocket in player_connections:
            player_connections.remove(websocket)

        if not player_connections:
            room_connections.pop(player_id)
            self._muted.pop((room_id, player_id), None)

        if not room_connections:
            self.connections.pop(room_id)
            if self.on_room_empty is not None:
                self.on_room_empty(room_id)

        return not player_connections

    def get_player_ids(self, room_id: str) -> list[str]:
        return list(self.connections.get(room_id, {}).keys())

    def remove_room(self, room_id: str) -> None:
        for player_id in self.connections.pop(room_id, {}):
            self._muted.pop((room_id, player_id), None)

    def is_connected(self, room_id: str, player_id: str) -> bool:
        return bool(
            self.connections.get(room_id, {}).get(player_id)
        )

    async def broadcast_room(
        self,
        room_id:str,
        event:dict,
        exclude_player_id: str | None = None,
    )->None:
        room_connections = self.connections.get(room_id, {})

        for player_id, player_connections in list(room_connections.items()):
            if player_id == exclude_player_id:
                continue
            for websocket in list(player_connections):
                try:
                    await websocket.send_json(event)
                except (WebSocketDisconnect, RuntimeError, ConnectionError):
                    # A browser may close while a broadcast is in flight.
                    # Remove that socket and keep broadcasting to other players.
                    self.disconnect(room_id, player_id, websocket)

    async def send_to_player(
        self,
        room_id: str,
        player_id: str,
        event: dict,
    ) -> None:
        player_connections = self.connections.get(
            room_id,
            {},
        ).get(player_id, [])

        for websocket in list(player_connections):
            try:
                await websocket.send_json(event)
            except (WebSocketDisconnect, RuntimeError, ConnectionError):
                self.disconnect(room_id, player_id, websocket)

connection_manager = ConnectionManager()
