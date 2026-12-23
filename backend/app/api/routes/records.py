from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query
from sqlalchemy.orm import Session

from app.core.auth import get_current_user_id
from app.db.session import get_db
from app.schemas.error import openapi_error
from app.schemas.records import RecordUpdate, VoidRecordRequest
from app.services import blocks as blocks_service
from app.services import kinds as kinds_service
from app.services import records as records_service
from app.services.time_utils import get_user_timezone

router = APIRouter()

DBDependency = Annotated[Session, Depends(get_db)]
UserDependency = Annotated[str, Depends(get_current_user_id)]

UNAUTHORIZED_RESPONSE = openapi_error(
    "缺少 Token，或 Token 无效、过期", "UNAUTHORIZED", "未登录或 Token 无效"
)
NOT_FOUND_RESPONSE = openapi_error(
    "记录不存在或不属于当前用户", "RECORD_NOT_FOUND", "记录不存在"
)
VALIDATION_RESPONSE = openapi_error(
    "记录字段校验失败或版本字段非法", "VALIDATION_ERROR", "记录数据校验失败"
)
CONFLICT_RESPONSE = openapi_error(
    "版本冲突、记录已作废或状态不允许", "RECORD_VERSION_CONFLICT", "记录已被修改，请刷新后重试"
)


def _card_for_record(
    db: Session, record: Any, *, kind: Any, metrics: list[Any], tz_name: str
) -> dict[str, Any]:
    return blocks_service.record_card_props(
        record, kind=kind, metrics=metrics, tz_name=tz_name
    )


@router.get(
    "",
    responses={401: UNAUTHORIZED_RESPONSE, 400: VALIDATION_RESPONSE},
)
def list_record_cards(
    db: DBDependency,
    user_id: UserDependency,
    kind: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    category: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[str, Query(pattern=r"^(active|voided|all)$")] = "active",
) -> dict[str, Any]:
    """List records as canonical record_card props, newest first, current user only."""
    rows, next_cursor = records_service.list_records(
        db,
        user_id,
        kind=kind,
        category=category,
        status=status,  # type: ignore[arg-type]
        limit=limit,
        cursor=cursor,
    )
    tz_name = get_user_timezone(db, user_id)
    kinds = {k.code: k for k in kinds_service.list_kinds(db)}
    metrics_map = records_service.metrics_for_records(db, [r.id for r in rows])
    cards = [
        _card_for_record(
            db,
            record,
            kind=kinds.get(record.kind),
            metrics=metrics_map.get(record.id, []),
            tz_name=tz_name,
        )
        for record in rows
    ]
    return {"data": {"records": cards, "nextCursor": next_cursor}}


@router.get(
    "/{record_id}",
    responses={401: UNAUTHORIZED_RESPONSE, 404: NOT_FOUND_RESPONSE},
)
def get_record(
    record_id: str,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    record, full = records_service.get_record_full(db, user_id, record_id)
    kind = kinds_service.get_kind(db, record.kind)
    return {
        "data": {
            "record": full,
            "kind": kinds_service.kind_to_dict(kind) if kind is not None else None,
        }
    }


@router.patch(
    "/{record_id}",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
        409: CONFLICT_RESPONSE,
    },
)
def patch_record(
    record_id: str,
    payload: RecordUpdate,
    db: DBDependency,
    user_id: UserDependency,
) -> dict[str, Any]:
    record = records_service.update_record(db, user_id, record_id, payload)
    record, full = records_service.get_record_full(db, user_id, record.id)
    kind = kinds_service.get_kind(db, record.kind)
    metrics = records_service.metrics_for_records(db, [record.id]).get(record.id, [])
    tz_name = get_user_timezone(db, user_id)
    card = blocks_service.record_card_props(
        record, kind=kind, metrics=metrics, tz_name=tz_name
    )
    return {"data": {"record": full, "card": card}}


@router.post(
    "/{record_id}/void",
    responses={
        400: VALIDATION_RESPONSE,
        401: UNAUTHORIZED_RESPONSE,
        404: NOT_FOUND_RESPONSE,
        409: CONFLICT_RESPONSE,
    },
)
def void_record(
    record_id: str,
    db: DBDependency,
    user_id: UserDependency,
    payload: Annotated[VoidRecordRequest | None, Body()] = None,
) -> dict[str, Any]:
    """Soft-void a record. Repeated void is idempotent and returns current state."""
    request = payload or VoidRecordRequest()
    records_service.void_record(
        db,
        user_id,
        record_id,
        expected_version=request.expected_version,
        reason=request.reason,
    )
    record, full = records_service.get_record_full(db, user_id, record_id)
    kind = kinds_service.get_kind(db, record.kind)
    metrics = records_service.metrics_for_records(db, [record.id]).get(record.id, [])
    tz_name = get_user_timezone(db, user_id)
    card = blocks_service.record_card_props(
        record, kind=kind, metrics=metrics, tz_name=tz_name
    )
    return {"data": {"record": full, "card": card}}
