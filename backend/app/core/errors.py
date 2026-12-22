from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class APIError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        fields: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields or {}
        super().__init__(message)


def error_response(
    status_code: int,
    code: str,
    message: str,
    fields: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "fields": fields or {},
            }
        },
        media_type="application/json; charset=utf-8",
    )


def _validation_message(field: str, error_type: str) -> str:
    if error_type == "missing":
        return "该字段为必填项"
    if field == "phone":
        return "电话号码格式不正确"
    if field == "kind":
        return "地址类型必须是 hotel、company 或 other"
    if error_type == "json_invalid":
        return "请求体必须是有效的 JSON"
    if error_type == "string_too_short":
        return "字段长度不足"
    if error_type == "string_too_long":
        return "字段长度超出限制"
    return "字段格式不正确"


def _validation_fields(exc: RequestValidationError) -> dict[str, str]:
    fields: dict[str, str] = {}
    for error in exc.errors():
        location = [
            str(part)
            for part in error.get("loc", ())
            if part not in {"body", "query", "path", "header"} and isinstance(part, str)
        ]
        field = ".".join(location) or "request"
        fields[field] = _validation_message(field, error.get("type", ""))
    return fields


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(APIError)
    async def handle_api_error(_request: Request, exc: APIError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.fields)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields = _validation_fields(exc)
        required_missing = any(
            error.get("type") == "missing"
            and any(part in {"name", "phone", "address"} for part in error.get("loc", ()))
            for error in exc.errors()
        )
        message = (
            "姓名、电话和详细地址不能为空"
            if required_missing
            else "请求参数校验失败"
        )
        return error_response(400, "VALIDATION_ERROR", message, fields)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        codes = {
            400: "BAD_REQUEST",
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
        }
        messages = {
            400: "请求参数错误",
            401: "未登录或 Token 无效",
            403: "没有访问权限",
            404: "请求的资源不存在",
            405: "请求方法不允许",
        }
        return error_response(
            exc.status_code,
            codes.get(exc.status_code, "HTTP_ERROR"),
            exc.detail if isinstance(exc.detail, str) else messages.get(exc.status_code, "请求失败"),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, _exc: Exception) -> JSONResponse:
        return error_response(500, "INTERNAL_ERROR", "服务器内部错误")
