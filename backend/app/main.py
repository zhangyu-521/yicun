from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from app.ai.factory import warn_if_rule_provider_in_production
from app.api.routes.assistant_actions import router as assistant_actions_router
from app.api.routes.auth import router as auth_router
from app.api.routes.chat import router as chat_router
from app.api.routes.database import router as database_router
from app.api.routes.goals import router as goals_router
from app.api.routes.health import router as health_router
from app.api.routes.notifications import (
    push_router,
    router as notifications_router,
)
from app.api.routes.record_kinds import router as record_kinds_router
from app.api.routes.records import router as records_router
from app.api.routes.weekly_reviews import router as weekly_reviews_router
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.db.init_db import init_db

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Uvicorn configures its own loggers but not the application/root logger;
    # without a root handler, INFO chat/push metrics are silently dropped in
    # production.  Keep one concise line format for journald.
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    init_db()
    warn_if_rule_provider_in_production(settings)
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)

install_error_handlers(app)


@app.middleware("http")
async def set_json_charset(request, call_next):
    response = await call_next(request)
    if response.headers.get("content-type") == "application/json":
        response.headers["content-type"] = "application/json; charset=utf-8"
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

app.include_router(auth_router, prefix="/api/v1/auth", tags=["auth"])
app.include_router(health_router, prefix="/api/v1")
app.include_router(database_router, prefix="/api/v1")
app.include_router(record_kinds_router, prefix="/api/v1", tags=["records"])
app.include_router(records_router, prefix="/api/v1/records", tags=["records"])
app.include_router(goals_router, prefix="/api/v1/goals", tags=["goals"])
app.include_router(
    notifications_router,
    prefix="/api/v1/notifications",
    tags=["notifications"],
)
app.include_router(push_router, prefix="/api/v1/push", tags=["push"])
app.include_router(chat_router, prefix="/api/v1/chat", tags=["chat"])
app.include_router(
    weekly_reviews_router,
    prefix="/api/v1/weekly-reviews",
    tags=["weekly-reviews"],
)
app.include_router(
    assistant_actions_router, prefix="/api/v1", tags=["assistant-actions"]
)


@app.get("/", tags=["system"])
def root() -> dict[str, str]:
    return {"message": "FastAPI backend is running"}


def custom_openapi():
    if app.openapi_schema is None:
        schema = get_openapi(
            title=app.title,
            version=app.version,
            routes=app.routes,
        )
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if isinstance(operation, dict):
                    operation.get("responses", {}).pop("422", None)
        app.openapi_schema = schema
    return app.openapi_schema


app.openapi = custom_openapi
