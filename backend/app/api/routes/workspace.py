from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.db.session import get_db
from app.schemas.error import openapi_error
from app.schemas.workspace import (
    WorkspacePutRequest,
    WorkspaceResponse,
)
from app.services import workspace as workspace_service

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

VALIDATION_RESPONSE = openapi_error(
    "工作区快照校验失败，包括非法 baseRevision、字段格式错误、重复 ID 或同日多件关键进展",
    "VALIDATION_ERROR",
    "请求参数校验失败",
    {"actions": "同一天最多只能有一件今日关键进展"},
)
UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期",
    "UNAUTHORIZED",
    "未登录或 Token 无效",
)
CONFLICT_RESPONSE = openapi_error(
    "baseRevision 与云端当前 revision 不一致，或并发首次保存冲突，需要重新加载",
    "SYNC_CONFLICT",
    "云端数据已有更新，请先重新加载。",
)


@router.get(
    "",
    response_model=WorkspaceResponse,
    responses={401: UNAUTHORIZED_RESPONSE},
)
def get_workspace_snapshot(
    db: DBDependency,
    user_id: UserDependency,
) -> WorkspaceResponse:
    return WorkspaceResponse(data=workspace_service.get_workspace(db, user_id))


@router.put(
    "",
    response_model=WorkspaceResponse,
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        409: CONFLICT_RESPONSE,
    },
)
def put_workspace_snapshot(
    payload: WorkspacePutRequest,
    db: DBDependency,
    user_id: UserDependency,
) -> WorkspaceResponse:
    return WorkspaceResponse(
        data=workspace_service.replace_workspace(db, user_id, payload)
    )
