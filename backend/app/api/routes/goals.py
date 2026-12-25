"""Goal API: user-scoped CRUD with live progress and optimistic versioning.

All endpoints are scoped to the user in the JWT; no user id is accepted from
the request.  Progress is computed on read from active records only.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.db.session import get_db
from app.schemas.error import openapi_error
from app.schemas.goals import GoalCreate, GoalUpdate
from app.services import goals as goals_service

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期", "UNAUTHORIZED", "未登录或 Token 无效"
)
NOT_FOUND_RESPONSE = openapi_error(
    "目标不存在或不属于当前用户", "GOAL_NOT_FOUND", "目标不存在"
)
VALIDATION_RESPONSE = openapi_error(
    "目标字段校验失败或 status 过滤值非法", "VALIDATION_ERROR", "目标数据校验失败"
)
CONFLICT_RESPONSE = openapi_error(
    "expectedVersion 与当前版本不一致", "GOAL_VERSION_CONFLICT", "目标已被修改，请刷新后重试"
)


@router.get(
    "",
    responses={400: VALIDATION_RESPONSE, 401: UNAUTHORIZED_RESPONSE},
)
def list_goals(
    db: DBDependency,
    user_id: UserDependency,
    status: Annotated[
        str, Query(pattern=r"^(active|paused|achieved|abandoned|all)$")
    ] = "all",
) -> dict[str, Any]:
    """List the current user's goals with live progress; active first."""
    goals = goals_service.list_goal_views(db, user_id, status=status)
    return {"data": {"goals": goals}}


@router.post(
    "",
    status_code=201,
    responses={400: VALIDATION_RESPONSE, 401: UNAUTHORIZED_RESPONSE},
)
def create_goal(
    payload: GoalCreate,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    """Create one goal for the token user (always starts active, version 1)."""
    goal = goals_service.create_goal(db, user_id, payload)
    return {"data": {"goal": goals_service.goal_view(db, goal)}}


@router.patch(
    "/{goal_id}",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
        409: CONFLICT_RESPONSE,
    },
)
def patch_goal(
    goal_id: str,
    payload: GoalUpdate,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    """Partially update an owned goal; stale expectedVersion is a 409."""
    goal = goals_service.update_goal(db, user_id, goal_id, payload)
    return {"data": {"goal": goals_service.goal_view(db, goal)}}
