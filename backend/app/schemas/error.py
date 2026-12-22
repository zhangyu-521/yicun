from typing import Any

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str
    message: str
    fields: dict[str, str] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    error: ErrorDetail


def openapi_error(
    description: str,
    code: str,
    message: str,
    fields: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "description": description,
        "model": ErrorResponse,
        "content": {
            "application/json; charset=utf-8": {
                "example": {
                    "error": {
                        "code": code,
                        "message": message,
                        "fields": fields or {},
                    }
                }
            }
        },
    }
