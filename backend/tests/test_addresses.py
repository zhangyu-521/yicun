from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import create_access_token
from app.core.security import hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models.address import Address
from app.models.user import User


def auth_headers(user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def address_payload() -> dict[str, str]:
    return {
        "kind": "hotel",
        "name": "  陈晨  ",
        "phone": "138 0013 8000",
        "address": "上海市黄浦区南京东路 100 号 8 楼 806 室",
        "note": "前台代收，从东门进入",
    }


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    testing_session = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    Base.metadata.create_all(bind=engine)
    with testing_session() as session:
        session.add_all(
            [
                User(
                    id="user-1",
                    username="user_1",
                    password_hash=hash_password("Test123456", iterations=10_000),
                    display_name="测试用户一",
                ),
                User(
                    id="user-2",
                    username="user_2",
                    password_hash="test-only",
                    display_name="测试用户二",
                ),
            ]
        )
        session.commit()

    def override_get_db():
        with testing_session() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    test_client = TestClient(app)
    yield test_client

    app.dependency_overrides.clear()
    engine.dispose()


def test_address_crud_flow(client: TestClient) -> None:
    headers = auth_headers("user-1")
    payload = address_payload()

    created_response = client.post("/api/v1/addresses", json=payload, headers=headers)
    assert created_response.status_code == 201
    assert created_response.headers["content-type"] == "application/json; charset=utf-8"
    created = created_response.json()["data"]
    assert created["id"]
    assert created["name"] == "陈晨"
    assert created["createdAt"].endswith("Z")
    assert created["updatedAt"].endswith("Z")

    list_response = client.get("/api/v1/addresses?kind=hotel", headers=headers)
    assert list_response.status_code == 200
    assert [item["id"] for item in list_response.json()["data"]] == [created["id"]]

    updated_payload = {
        "kind": "company",
        "name": "陈晨（公司）",
        "phone": "+86 (21) 5555-1234",
        "address": "上海市浦东新区世纪大道 100 号",
    }
    updated_response = client.put(
        f"/api/v1/addresses/{created['id']}",
        json=updated_payload,
        headers=headers,
    )
    assert updated_response.status_code == 200
    updated = updated_response.json()["data"]
    assert updated["kind"] == "company"
    assert updated["note"] == ""
    assert updated["createdAt"] == created["createdAt"]

    deleted_response = client.delete(
        f"/api/v1/addresses/{created['id']}", headers=headers
    )
    assert deleted_response.status_code == 204
    assert deleted_response.content == b""

    empty_list = client.get("/api/v1/addresses", headers=headers)
    assert empty_list.status_code == 200
    assert empty_list.json() == {"data": []}


def test_missing_required_fields_return_400(client: TestClient) -> None:
    response = client.post(
        "/api/v1/addresses",
        json={"kind": "hotel"},
        headers=auth_headers("user-1"),
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["message"] == "姓名、电话和详细地址不能为空"
    assert set(error["fields"]) == {"name", "phone", "address"}


def test_invalid_phone_returns_400(client: TestClient) -> None:
    payload = address_payload()
    payload["phone"] = "abc"

    response = client.post(
        "/api/v1/addresses", json=payload, headers=auth_headers("user-1")
    )

    assert response.status_code == 400
    assert response.json()["error"]["fields"]["phone"] == "电话号码格式不正确"


def test_missing_or_invalid_token_returns_401(client: TestClient) -> None:
    missing = client.get("/api/v1/addresses")
    invalid = client.get(
        "/api/v1/addresses", headers={"Authorization": "Bearer invalid-token"}
    )

    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "UNAUTHORIZED"
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "UNAUTHORIZED"


def test_cross_user_access_returns_404(client: TestClient) -> None:
    owner_headers = auth_headers("user-1")
    other_headers = auth_headers("user-2")
    created = client.post(
        "/api/v1/addresses", json=address_payload(), headers=owner_headers
    ).json()["data"]

    updated = client.put(
        f"/api/v1/addresses/{created['id']}",
        json=address_payload(),
        headers=other_headers,
    )
    deleted = client.delete(
        f"/api/v1/addresses/{created['id']}", headers=other_headers
    )
    other_list = client.get("/api/v1/addresses", headers=other_headers)
    owner_list = client.get("/api/v1/addresses", headers=owner_headers)

    assert updated.status_code == 404
    assert updated.json()["error"]["code"] == "NOT_FOUND"
    assert deleted.status_code == 404
    assert other_list.json() == {"data": []}
    assert len(owner_list.json()["data"]) == 1


def test_cors_allows_address_requests(client: TestClient) -> None:
    response = client.options(
        "/api/v1/addresses",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type,Authorization",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "Authorization" in response.headers["access-control-allow-headers"]


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
def test_cors_allows_current_frontend(client: TestClient, method: str) -> None:
    response = client.options(
        "/api/v1/addresses",
        headers={
            "Origin": "http://127.0.0.1:8000",
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "Content-Type,Authorization",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:8000"
    assert method in response.headers["access-control-allow-methods"]
    assert "Authorization" in response.headers["access-control-allow-headers"]
    assert "Content-Type" in response.headers["access-control-allow-headers"]
    assert "access-control-allow-credentials" not in response.headers


def test_cors_header_on_business_response(client: TestClient) -> None:
    response = client.get(
        "/api/v1/addresses",
        headers={
            **auth_headers("user-1"),
            "Origin": "http://127.0.0.1:8000",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:8000"
    assert "access-control-allow-credentials" not in response.headers


def test_openapi_documents_error_responses(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    addresses = schema["paths"]["/api/v1/addresses"]
    address_by_id = schema["paths"]["/api/v1/addresses/{address_id}"]

    assert {"200", "400", "401"} <= set(addresses["get"]["responses"])
    assert {"201", "400", "401"} <= set(addresses["post"]["responses"])
    assert {"200", "400", "401", "404"} <= set(address_by_id["put"]["responses"])
    assert {"204", "401", "404"} <= set(address_by_id["delete"]["responses"])

    for path_item in schema["paths"].values():
        for operation in path_item.values():
            assert "422" not in operation.get("responses", {})

    error_content = addresses["post"]["responses"]["400"]["content"]
    assert "application/json; charset=utf-8" in error_content


def test_register_login_and_database_user_auth(client: TestClient) -> None:
    registered = client.post(
        "/api/v1/auth/register",
        json={
            "username": "New_User",
            "password": "Pass123456",
            "displayName": "新注册用户",
        },
    )

    assert registered.status_code == 201
    registered_data = registered.json()["data"]
    assert registered_data["user"]["username"] == "new_user"
    assert registered_data["user"]["displayName"] == "新注册用户"
    assert registered_data["tokenType"] == "Bearer"
    assert registered_data["expiresAt"].endswith("Z")

    token_headers = {"Authorization": f"Bearer {registered_data['token']}"}
    assert client.get("/api/v1/addresses", headers=token_headers).status_code == 200

    logged_in = client.post(
        "/api/v1/auth/login",
        json={"username": "NEW_USER", "password": "Pass123456"},
    )
    assert logged_in.status_code == 200
    assert logged_in.json()["data"]["user"]["id"] == registered_data["user"]["id"]

    wrong_password = client.post(
        "/api/v1/auth/login",
        json={"username": "new_user", "password": "Wrong123456"},
    )
    assert wrong_password.status_code == 401
    assert wrong_password.json()["error"]["code"] == "INVALID_CREDENTIALS"

    duplicate = client.post(
        "/api/v1/auth/register",
        json={"username": "new_user", "password": "Pass123456"},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "USERNAME_EXISTS"


def test_token_for_unknown_user_returns_401(client: TestClient) -> None:
    response = client.get(
        "/api/v1/addresses", headers=auth_headers("unknown-user")
    )

    assert response.status_code == 401
    assert response.json()["error"]["message"] == "用户不存在或已禁用"


def test_every_database_field_has_comment() -> None:
    for table in (User.__table__, Address.__table__):
        for column in table.columns:
            assert column.comment, f"{table.name}.{column.name} 缺少字段注释"
