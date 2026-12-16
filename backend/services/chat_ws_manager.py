"""In-process WebSocket fan-out for the Internal Team Chat.

The deployment runs one backend process. The manager keeps authenticated
sockets grouped by user id and never accepts a client-supplied recipient list:
every event is delivered only to user ids resolved from authorised channel
membership in the database by the chat service.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Dict, Iterable, Optional, Set

from fastapi import WebSocket

logger = logging.getLogger("internal_chat_ws")


class InternalChatWebSocketManager:
    def __init__(self) -> None:
        self._sockets_by_user: Dict[int, Set[WebSocket]] = {}
        self._employee_by_user: Dict[int, int] = {}
        self._user_by_employee: Dict[int, int] = {}
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(
        self,
        user_id: int,
        employee_id: int,
        websocket: WebSocket,
    ) -> None:
        await websocket.accept()
        with self._lock:
            self._sockets_by_user.setdefault(int(user_id), set()).add(websocket)
            self._employee_by_user[int(user_id)] = int(employee_id)
            self._user_by_employee[int(employee_id)] = int(user_id)

    def disconnect(self, user_id: int, employee_id: int, websocket: WebSocket) -> bool:
        """Remove one tab. Returns True when the user's last tab disconnected."""
        with self._lock:
            sockets = self._sockets_by_user.get(int(user_id))
            if sockets:
                sockets.discard(websocket)
                if not sockets:
                    self._sockets_by_user.pop(int(user_id), None)
            still_online = bool(self._sockets_by_user.get(int(user_id)))
            if not still_online:
                if self._employee_by_user.get(int(user_id)) == int(employee_id):
                    self._employee_by_user.pop(int(user_id), None)
                if self._user_by_employee.get(int(employee_id)) == int(user_id):
                    self._user_by_employee.pop(int(employee_id), None)
            return not still_online

    def is_user_online(self, user_id: Optional[int]) -> bool:
        if not user_id:
            return False
        with self._lock:
            return bool(self._sockets_by_user.get(int(user_id)))

    def is_employee_online(self, employee_id: Optional[int]) -> bool:
        if not employee_id:
            return False
        with self._lock:
            user_id = self._user_by_employee.get(int(employee_id))
            return bool(user_id and self._sockets_by_user.get(int(user_id)))

    def online_employee_ids(self) -> Set[int]:
        with self._lock:
            return {
                employee_id
                for employee_id, user_id in self._user_by_employee.items()
                if self._sockets_by_user.get(int(user_id))
            }

    def online_user_ids(self) -> Set[int]:
        with self._lock:
            return {
                user_id
                for user_id, sockets in self._sockets_by_user.items()
                if sockets
            }

    async def _send_to_users(self, user_ids: Iterable[int], message: dict) -> None:
        targets = {int(uid) for uid in user_ids if uid}
        if not targets:
            return
        with self._lock:
            grouped = {
                user_id: list(self._sockets_by_user.get(user_id, ()))
                for user_id in targets
            }

        stale = []
        for user_id, sockets in grouped.items():
            for websocket in sockets:
                try:
                    await websocket.send_json(message)
                except Exception:
                    stale.append((user_id, websocket))
        for user_id, websocket in stale:
            with self._lock:
                sockets = self._sockets_by_user.get(user_id)
                if sockets:
                    sockets.discard(websocket)
                    if not sockets:
                        self._sockets_by_user.pop(user_id, None)

    async def _send_personalized(
        self, messages_by_user: Dict[int, dict]
    ) -> None:
        with self._lock:
            grouped = {
                int(user_id): (
                    list(self._sockets_by_user.get(int(user_id), ())),
                    message,
                )
                for user_id, message in messages_by_user.items()
            }

        stale = []
        for user_id, (sockets, message) in grouped.items():
            for websocket in sockets:
                try:
                    await websocket.send_json(message)
                except Exception:
                    stale.append((user_id, websocket))
        for user_id, websocket in stale:
            with self._lock:
                sockets = self._sockets_by_user.get(user_id)
                if sockets:
                    sockets.discard(websocket)
                    if not sockets:
                        self._sockets_by_user.pop(user_id, None)

    async def send_to_users(self, user_ids: Iterable[int], message: dict) -> None:
        await self._send_to_users(user_ids, message)

    async def send_to_user(self, user_id: int, message: dict) -> None:
        await self._send_to_users([user_id], message)

    def publish_to_users_sync(self, user_ids: Iterable[int], message: dict) -> None:
        """Schedule a best-effort event from a synchronous request handler."""
        targets = [int(uid) for uid in user_ids if uid]
        if not targets:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._send_to_users(targets, message),
                loop,
            )
        except RuntimeError:
            return

        def _consume(done) -> None:
            try:
                done.result()
            except Exception as exc:  # pragma: no cover - transport race
                logger.debug("Internal chat WebSocket send failed: %s", exc)

        future.add_done_callback(_consume)

    def publish_personalized_sync(
        self, messages_by_user: Dict[int, dict]
    ) -> None:
        """Schedule one viewer-specific event per user.

        Chat payloads are viewer-specific (``is_mine``, read receipts and
        direct-message titles), so sharing a single serialized event across
        recipients would leak the sender's perspective. The recipient list is
        still resolved from authorised channel membership by the caller.
        """
        targets = {
            int(user_id): message
            for user_id, message in messages_by_user.items()
            if user_id
        }
        if not targets:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._send_personalized(targets),
                loop,
            )
        except RuntimeError:
            return

        def _consume(done) -> None:
            try:
                done.result()
            except Exception as exc:  # pragma: no cover - transport race
                logger.debug("Internal chat WebSocket send failed: %s", exc)

        future.add_done_callback(_consume)


internal_chat_ws_manager = InternalChatWebSocketManager()
