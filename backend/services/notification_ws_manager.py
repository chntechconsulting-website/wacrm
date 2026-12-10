"""In-process WebSocket fan-out for CRM notifications.

The web client keeps its authenticated HTTP session in an HttpOnly cookie. A
WebSocket handshake therefore carries the same cookie, and the endpoint maps
the connection to exactly one authenticated user id. All sends are scoped to
that id, so one employee can never receive another employee's assignment
signal.

The manager is deliberately small: this deployment runs a single backend
process. Signals are hints, not the source of truth. If a socket is down, the
persisted notification row remains undelivered and the client's polling
fallback claims it on the next tick (including after the next login).
"""

import asyncio
import logging
import threading
from typing import Dict, Optional, Set

from fastapi import WebSocket

logger = logging.getLogger("notification_ws")


class NotificationWebSocketManager:
    def __init__(self) -> None:
        self._connections: Dict[int, Set[WebSocket]] = {}
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Remember the application event loop so sync routes can publish."""
        self._loop = loop

    async def connect(self, user_id: int, websocket: WebSocket) -> None:
        await websocket.accept()
        with self._lock:
            self._connections.setdefault(int(user_id), set()).add(websocket)

    def disconnect(self, user_id: int, websocket: WebSocket) -> None:
        with self._lock:
            sockets = self._connections.get(int(user_id))
            if not sockets:
                return
            sockets.discard(websocket)
            if not sockets:
                self._connections.pop(int(user_id), None)

    async def _send_to_user(self, user_id: int, message: dict) -> None:
        with self._lock:
            sockets = list(self._connections.get(int(user_id), ()))
        stale = []
        for websocket in sockets:
            try:
                await websocket.send_json(message)
            except Exception:
                stale.append(websocket)
        for websocket in stale:
            self.disconnect(user_id, websocket)

    def publish_to_user(self, user_id: int, message: dict) -> None:
        """Schedule a best-effort send from a synchronous request handler."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._send_to_user(int(user_id), message),
                loop,
            )
        except RuntimeError:
            # The application is shutting down.
            return

        def _consume(fut) -> None:
            try:
                fut.result()
            except Exception as exc:  # pragma: no cover - network race
                logger.debug("Notification WebSocket send failed: %s", exc)

        future.add_done_callback(_consume)


notification_ws_manager = NotificationWebSocketManager()
