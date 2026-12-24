from unittest.mock import Mock

from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app

client = TestClient(app)


def test_root() -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"message": "FastAPI backend is running"}


def test_health_check() -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    # Effective provider mode only; the key itself is never exposed.
    assert body["providerMode"] in {"rule", "openai"}
    assert set(body) == {"status", "providerMode"}


def test_health_check_reports_effective_provider_mode(monkeypatch) -> None:
    from app.api.routes import health as health_module

    for mode in ("rule", "openai"):
        monkeypatch.setattr(
            health_module, "detect_provider_mode", lambda _settings=None, _mode=mode: _mode
        )
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "providerMode": mode}


def test_database_health_check() -> None:
    db = Mock()
    app.dependency_overrides[get_db] = lambda: db

    try:
        response = client.get("/api/v1/database/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "mysql"}
    db.execute.assert_called_once()
