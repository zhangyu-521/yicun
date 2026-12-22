from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import APIError
from app.db.session import get_db
from app.models.user import User

bearer_scheme = HTTPBearer(auto_error=False)


def create_access_token(user_id: str, expires_delta: timedelta = timedelta(hours=24)) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "iat": now,
        "exp": now + expires_delta,
    }
    return jwt.encode(payload, get_settings().jwt_secret, algorithm="HS256")


def get_current_user_id(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
    db: Annotated[Session, Depends(get_db)],
) -> str:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise APIError(401, "UNAUTHORIZED", "未登录或 Token 无效")

    try:
        payload = jwt.decode(
            credentials.credentials,
            get_settings().jwt_secret,
            algorithms=["HS256"],
            options={"require": ["sub", "exp"]},
        )
        user_id = payload["sub"]
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("Invalid subject")
    except (jwt.InvalidTokenError, ValueError, KeyError):
        raise APIError(401, "UNAUTHORIZED", "未登录或 Token 无效") from None

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise APIError(401, "UNAUTHORIZED", "用户不存在或已禁用")
    return user.id
