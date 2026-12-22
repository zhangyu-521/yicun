from datetime import UTC, datetime
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, field_serializer
from pydantic.alias_generators import to_camel


class AddressKind(str, Enum):
    HOTEL = "hotel"
    COMPANY = "company"
    OTHER = "other"


class AddressInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: AddressKind
    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=50),
    ]
    phone: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=5,
            max_length=24,
            pattern=r"^[0-9+() \-]+$",
        ),
    ]
    address: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
    ]
    note: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=200),
    ] = ""


class AddressResponse(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )

    id: str
    kind: AddressKind
    name: str
    phone: str
    address: str
    note: str
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_datetime(self, value: datetime) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return (
            value.astimezone(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )


class AddressDataResponse(BaseModel):
    data: AddressResponse


class AddressListResponse(BaseModel):
    data: list[AddressResponse]
