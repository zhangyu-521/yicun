from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.db.session import get_db
from app.schemas.error import openapi_error
from app.services import kinds as kinds_service

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期", "UNAUTHORIZED", "未登录或 Token 无效"
)


@router.get(
    "/record-kinds",
    responses={401: UNAUTHORIZED_RESPONSE},
)
def get_record_kinds(
    db: DBDependency,
    _user_id: UserDependency,
) -> dict[str, Any]:
    """List the global record kind catalog for the current authenticated user."""
    return {"data": {"kinds": kinds_service.list_kind_dicts(db)}}
