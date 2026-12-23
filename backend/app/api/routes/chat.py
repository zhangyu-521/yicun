"""Chat history and send endpoints for the authenticated user's timeline."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.db.session import get_db
from app.schemas.chat import SendChatMessageRequest
from app.schemas.error import openapi_error
from app.services import chat as chat_service

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期", "UNAUTHORIZED", "未登录或 Token 无效"
)
VALIDATION_RESPONSE = openapi_error(
    "消息内容或客户端消息 ID 校验失败", "VALIDATION_ERROR", "请求参数校验失败"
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
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    """Send a user message and return the user + assistant messages."""
    return {
        "data": chat_service.send_chat_message(
            db,
            user_id,
            payload.content,
            payload.clientMessageId,
        )
    }
