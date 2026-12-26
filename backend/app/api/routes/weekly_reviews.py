"""Weekly review API: derived in-app weekly summaries and read markers.

All endpoints are scoped to the user in the JWT; no user id is accepted from
the request. Statistics are computed on read from active records only.
"""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.db.session import get_db
from app.schemas.error import openapi_error
from app.services import weekly_review_commentary as commentary_service
from app.services import weekly_reviews as service

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期", "UNAUTHORIZED", "未登录或 Token 无效"
)
NOT_FOUND_RESPONSE = openapi_error(
    "该周不是已结束的周一、没有 active 记录，或日期不是周一",
    "WEEKLY_REVIEW_NOT_FOUND",
    "该周没有可回顾的记录",
)
VALIDATION_RESPONSE = openapi_error(
    "limit 超出 1..52 或日期格式不是 YYYY-MM-DD", "VALIDATION_ERROR", "请求参数校验失败"
)


@router.get(
    "/current",
    responses={401: UNAUTHORIZED_RESPONSE},
)
def get_current_weekly_review(
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    """Most recently completed local week's review; ``review`` is null when empty."""
    review = service.get_current_review(db, user_id)
    return {"data": {"review": review}}


@router.get(
    "",
    responses={400: VALIDATION_RESPONSE, 401: UNAUTHORIZED_RESPONSE},
)
def list_weekly_reviews(
    db: DBDependency,
    user_id: UserDependency,
    limit: Annotated[int, Query(ge=1, le=52)] = 12,
) -> dict[str, Any]:
    """Recent completed weeks that have active records, newest first."""
    reviews = service.list_reviews(db, user_id, limit=limit)
    return {"data": {"reviews": reviews}}


@router.post(
    "/{week_start}/seen",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
    },
)
def mark_weekly_review_seen(
    week_start: date,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    """Idempotently mark a completed week's review as seen for the current user."""
    review = service.mark_seen(db, user_id, week_start)
    return {"data": {"review": review}}


@router.post(
    "/{week_start}/commentary",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
    },
)
def generate_weekly_review_commentary(
    week_start: date,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    """Generate or return the cached LLM commentary ("一寸点评") for one week.

    No request body is required. A same-fingerprint cache hit never calls the
    model; rule/unconfigured/failing providers return deterministic fallback
    text (not cached) with HTTP 200 so the review itself stays usable.
    """
    commentary = commentary_service.generate_commentary(db, user_id, week_start)
    return {"data": {"commentary": commentary}}
