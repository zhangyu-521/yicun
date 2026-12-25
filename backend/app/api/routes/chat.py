"""Chat history and send endpoints for the authenticated user's timeline."""

import json
import logging
import queue
import threading
from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import get_current_user_id
from app.core.errors import APIError
from app.db.session import get_db
from app.schemas.chat import SendChatMessageRequest
from app.schemas.error import openapi_error
from app.services import chat as chat_service

logger = logging.getLogger(__name__)

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期", "UNAUTHORIZED", "未登录或 Token 无效"
)
VALIDATION_RESPONSE = openapi_error(
    "消息内容、客户端消息 ID 或模式校验失败", "VALIDATION_ERROR", "请求参数校验失败"
)
NOT_FOUND_RESPONSE = openapi_error(
    "历史分页游标对应的消息不存在或不属于当前用户", "MESSAGE_NOT_FOUND", "消息不存在"
)


@router.get(
    "/messages",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
    },
)
def get_chat_messages(
    db: DBDependency,
    user_id: UserDependency,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    before: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
) -> dict[str, Any]:
    """Return a chronological page of the current user's messages only."""
    return {"data": chat_service.list_chat_messages(db, user_id, limit=limit, before=before)}


@router.post(
    "/messages",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        409: openapi_error(
            "同一 clientMessageId 正在处理或重复复用冲突", "CONFLICT", "请求冲突"
        ),
        500: openapi_error(
            "回复暂时未能完成或保存", "CHAT_ERROR", "消息处理失败，请稍后重试"
        ),
    },
)
def post_chat_message(
    payload: SendChatMessageRequest,
    request: Request,
    db: DBDependency,
    user_id: UserDependency,
) -> Any:
    """Send a user message and return the user + assistant messages."""
    if "text/event-stream" not in request.headers.get("accept", "").lower():
        return {
            "data": chat_service.send_chat_message(
                db,
                user_id,
                payload.content,
                payload.clientMessageId,
                mode=payload.mode,
            )
        }

    # The service is synchronous and uses a blocking SQLAlchemy Session.  Run it
    # with an independent session bound to the same engine, leaving the request
    # dependency session untouched, and stream only queued progress summaries.
    events: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()
    bind = db.get_bind()
    factory = sessionmaker(
        bind=bind, autoflush=False, expire_on_commit=False
    )
    recorder = {"closed": False}

    def emit(event_name: str, data: dict[str, Any]) -> None:
        if not recorder["closed"]:
            events.put((event_name, data))

    def worker() -> None:
        try:
            with factory() as worker_db:
                data = chat_service.send_chat_message(
                    worker_db,
                    user_id,
                    payload.content,
                    payload.clientMessageId,
                    mode=payload.mode,
                    on_progress=lambda step: emit(
                        "progress", {"progress": step}
                    ),
                )
            emit("done", {"data": data})
        except APIError as exc:
            emit("error", {"error": _error_payload(exc)})
        except Exception:
            logger.warning("chat stream generation failed")
            emit("error", {"error": _error_payload(
                APIError(500, "CHAT_PERSISTENCE_FAILED", "消息处理失败，请稍后重试")
            )})
        finally:
            events.put(None)

    threading.Thread(
        target=worker, name="yicun-chat-stream", daemon=True
    ).start()

    def sse() -> Iterator[str]:
        try:
            while True:
                item = events.get()
                if item is None:
                    break
                event_name, data = item
                yield (
                    f"event: {event_name}\n"
                    f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
                )
        finally:
            recorder["closed"] = True

    return StreamingResponse(
        sse(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


def _error_payload(exc: APIError) -> dict[str, Any]:
    return {
        "code": exc.code,
        "message": exc.message,
        "fields": dict(exc.fields or {}),
    }
