from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth import create_access_token
from app.core.errors import APIError
from app.core.security import hash_password, verify_password
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import AuthResponse, LoginInput, RegisterInput
from app.schemas.error import openapi_error

router = APIRouter()
DBDependency = Annotated[Session, Depends(get_db)]

VALIDATION_RESPONSE = openapi_error(
    "注册或登录参数校验失败",
    "VALIDATION_ERROR",
    "请求参数校验失败",
)
INVALID_CREDENTIALS_RESPONSE = openapi_error(
    "用户名或密码错误",
    "INVALID_CREDENTIALS",
    "用户名或密码错误",
)
USERNAME_CONFLICT_RESPONSE = openapi_error(
    "用户名已存在",
    "USERNAME_EXISTS",
    "用户名已存在",
)


def build_auth_response(user: User) -> AuthResponse:
    expires_delta = timedelta(hours=24)
    token = create_access_token(user.id, expires_delta)
    return AuthResponse.model_validate(
        {
            "data": {
                "token": token,
                "token_type": "Bearer",
                "expires_at": datetime.now(UTC) + expires_delta,
                "user": user,
            }
        }
    )


@router.post(
    "/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    responses={400: VALIDATION_RESPONSE, 409: USERNAME_CONFLICT_RESPONSE},
)
def register(payload: RegisterInput, db: DBDependency) -> AuthResponse:
    username = payload.username.lower()
    user = User(
        username=username,
        password_hash=hash_password(payload.password),
        display_name=payload.display_name or username,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise APIError(409, "USERNAME_EXISTS", "用户名已存在") from None
    db.refresh(user)
    return build_auth_response(user)


@router.post(
    "/login",
    response_model=AuthResponse,
    responses={400: VALIDATION_RESPONSE, 401: INVALID_CREDENTIALS_RESPONSE},
)
def login(payload: LoginInput, db: DBDependency) -> AuthResponse:
    user = db.scalar(select(User).where(User.username == payload.username.lower()))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise APIError(401, "INVALID_CREDENTIALS", "用户名或密码错误")
    if not user.is_active:
        raise APIError(403, "ACCOUNT_DISABLED", "账号已被禁用")
    return build_auth_response(user)
