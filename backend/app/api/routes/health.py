from fastapi import APIRouter
from pydantic import BaseModel

from app.ai.factory import detect_provider_mode
from app.core.config import get_settings

router = APIRouter()


class HealthResponse(BaseModel):
    status: str
    # Effective provider mode only ("rule" or "openai"); never the key itself.
    providerMode: str


@router.get("/health", response_model=HealthResponse, tags=["system"])
def health_check() -> HealthResponse:
    return HealthResponse(status="ok", providerMode=detect_provider_mode(get_settings()))
