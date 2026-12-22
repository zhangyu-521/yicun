from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.core.errors import APIError
from app.db.session import get_db
from app.models.address import Address, utc_now
from app.schemas.address import (
    AddressDataResponse,
    AddressInput,
    AddressKind,
    AddressListResponse,
)
from app.schemas.error import openapi_error

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

VALIDATION_RESPONSE = openapi_error(
    "参数校验失败",
    "VALIDATION_ERROR",
    "姓名、电话和详细地址不能为空",
    {"phone": "电话号码格式不正确"},
)
UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期",
    "UNAUTHORIZED",
    "未登录或 Token 无效",
)
NOT_FOUND_RESPONSE = openapi_error(
    "地址不存在或不属于当前用户",
    "NOT_FOUND",
    "地址不存在或无权访问",
)


@router.get(
    "",
    response_model=AddressListResponse,
    responses={400: VALIDATION_RESPONSE, 401: UNAUTHORIZED_RESPONSE},
)
def list_addresses(
    db: DBDependency,
    user_id: UserDependency,
    kind: Annotated[AddressKind | None, Query()] = None,
) -> AddressListResponse:
    statement = select(Address).where(Address.user_id == user_id)
    if kind is not None:
        statement = statement.where(Address.kind == kind.value)
    statement = statement.order_by(Address.created_at.desc(), Address.id.desc())

    addresses = db.scalars(statement).all()
    return AddressListResponse.model_validate({"data": addresses})


@router.post(
    "",
    response_model=AddressDataResponse,
    status_code=status.HTTP_201_CREATED,
    responses={400: VALIDATION_RESPONSE, 401: UNAUTHORIZED_RESPONSE},
)
def create_address(
    payload: AddressInput,
    db: DBDependency,
    user_id: UserDependency,
) -> AddressDataResponse:
    address = Address(user_id=user_id, **payload.model_dump(mode="json"))
    db.add(address)
    db.commit()
    db.refresh(address)
    return AddressDataResponse.model_validate({"data": address})


@router.put(
    "/{address_id}",
    response_model=AddressDataResponse,
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
    },
)
def update_address(
    address_id: str,
    payload: AddressInput,
    db: DBDependency,
    user_id: UserDependency,
) -> AddressDataResponse:
    address = db.scalar(
        select(Address).where(
            Address.id == address_id,
            Address.user_id == user_id,
        )
    )
    if address is None:
        raise APIError(404, "NOT_FOUND", "地址不存在或无权访问")

    for field, value in payload.model_dump(mode="json").items():
        setattr(address, field, value)
    address.updated_at = utc_now()
    db.commit()
    db.refresh(address)
    return AddressDataResponse.model_validate({"data": address})


@router.delete(
    "/{address_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={401: UNAUTHORIZED_RESPONSE, 404: NOT_FOUND_RESPONSE},
)
def delete_address(
    address_id: str,
    db: DBDependency,
    user_id: UserDependency,
) -> Response:
    address = db.scalar(
        select(Address).where(
            Address.id == address_id,
            Address.user_id == user_id,
        )
    )
    if address is None:
        raise APIError(404, "NOT_FOUND", "地址不存在或无权访问")

    db.delete(address)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
