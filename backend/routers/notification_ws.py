"""Authenticated WebSocket endpoint for real-time notification hints."""

import logging
from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from database import SessionLocal
from services.auth import get_user_from_token
from services.notification_ws_manager import notification_ws_manager

logger = logging.getLogger("notification_ws")

router = APIRouter()


def _connection_token(websocket: WebSocket) -> Optional[str]:
    token = websocket.query_params.get("token")
    if token:
        return token
    return websocket.cookies.get("crm_token")


@router.websocket("/ws/notifications")
async def notifications_websocket(websocket: WebSocket) -> None:
    """Keep one authenticated socket per browser tab.

    The HTTP-only ``crm_token`` cookie authenticates the browser handshake.
    Native clients may pass their bearer token as ``?token=``. A token in the
    query string is never logged by this module.
    """
    token = _connection_token(websocket)
    if not token:
        await websocket.close(code=1008)
        return

    db = SessionLocal()
    try:
        user = get_user_from_token(token, db)
        user_id = int(user.id)
    except Exception:
        # Authentication/tenancy failures intentionally reveal no detail.
        await websocket.close(code=1008)
        return
    finally:
        db.close()

    await notification_ws_manager.connect(user_id, websocket)
    try:
        await websocket.send_json({"type": "connected"})
        # The client does not need to send anything yet. Reading keeps the
        # connection open and lets the server notice a closed tab promptly.
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # pragma: no cover - transport race
        logger.debug("Notification WebSocket closed for user %s: %s", user_id, exc)
    finally:
        notification_ws_manager.disconnect(user_id, websocket)
