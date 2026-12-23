from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.db.session import get_db
from app.schemas.assistant_actions import AssistantActionRequest
from app.schemas.error import openapi_error
from app.services import assistant_actions as actions_service

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期", "UNAUTHORIZED", "未登录或 Token 无效"
)
VALIDATION_RESPONSE = openapi_error(
    "动作名、目标或客户端动作 ID 校验失败", "VALIDATION_ERROR", "请求参数校验失败"
)
NOT_FOUND_RESPONSE = openapi_error(
    "目标不存在或不属于当前用户", "NOT_FOUND", "目标不存在"
)
CONFLICT_RESPONSE = openapi_error(
    "版本冲突、对象状态不允许或同一 clientActionId 被用于不同操作",
    "CONFLICT",
    "当前状态已变化，请刷新后重试",
)


@router.post(
    "/assistant-actions",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
        409: CONFLICT_RESPONSE,
    },
)
def post_assistant_action(
    payload: AssistantActionRequest,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    """Execute a server-allowed button action with ownership and replay checks."""
    return {"data": actions_service.execute_assistant_action(db, user_id, payload)}
