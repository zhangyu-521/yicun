from __future__ import annotations

import json
import re
from collections.abc import Generator
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import create_access_token
from app.core.errors import APIError
from app.core.security import hash_password
from app.db.session import Base, get_db
from app.main import app
from app.models.address import Address
from app.models.user import User
from app.models.workspace import Action, AppStateRevision, Goal, Reflection
from app.schemas.workspace import WorkspacePutRequest
from app.services.workspace import get_workspace, replace_workspace

WORKSPACE_URL = "/api/v1/workspace"
SYNC_CONFLICT_MESSAGE = "云端数据已有更新，请先重新加载。"
DAILY_FOCUS_MESSAGE = "同一天最多只能有一件今日关键进展"
UTC_Z_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"


def auth_headers(user_id: str = "user-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def make_goal(goal_id: str = "goal-1", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": goal_id,
        "title": "完成 App 第一阶段",
        "why": "让闭环真正可用",
        "targetDate": "2027-01-31",
        "progress": 35,
        "nextAction": "完成地址簿注册联调",
        "createdAt": "2026-12-21T08:00:00.000Z",
    }
    data.update(overrides)
    return data


def make_action(action_id: str = "action-1", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": action_id,
        "title": "完成地址簿注册联调",
        "date": "2026-12-21",
        "goalId": "goal-1",
        "completed": False,
        "createdAt": "2026-12-21T08:05:00.000Z",
        "isDailyFocus": True,
        "fromGoalNextAction": True,
    }
    data.update(overrides)
    return data


def make_reflection(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "date": "2026-12-20",
        "win": "把注册流程走通了。",
        "lesson": "小步验证更可靠。",
        "nextStep": "明天补充错误提示。",
    }
    data.update(overrides)
    return data


def make_snapshot(base_revision: int = 0, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "baseRevision": base_revision,
        "goals": [make_goal()],
        "actions": [make_action()],
        "reflections": [make_reflection()],
    }
    data.update(overrides)
    return data


def put_workspace(
    client: TestClient,
    payload: dict[str, Any],
    user_id: str = "user-1",
) -> Any:
    return client.put(WORKSPACE_URL, json=payload, headers=auth_headers(user_id))


def get_workspace_response(
    client: TestClient,
    user_id: str = "user-1",
) -> Any:
    return client.get(WORKSPACE_URL, headers=auth_headers(user_id))


def assert_error(
    response: Any,
    status_code: int,
    code: str,
    message: str | None = None,
) -> dict[str, Any]:
    assert response.status_code == status_code
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "fields"}
    assert error["code"] == code
    if message is not None:
        assert error["message"] == message
    return error


def assert_has_field(error: dict[str, Any], field: str) -> None:
    """Pydantic field paths drop list indexes in the shared error adapter."""
    keys = error["fields"]
    assert any(key == field or key.endswith(f".{field}") for key in keys), keys


def field_message(error: dict[str, Any], field: str) -> str:
    for key, value in error["fields"].items():
        if key == field or key.endswith(f".{field}"):
            return value
    raise AssertionError(f"{field!r} not found in {error['fields']!r}")


@pytest.fixture
def database() -> Generator[tuple[Engine, sessionmaker[Session]], None, None]:
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )
    with factory() as session:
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

    yield engine, factory
    engine.dispose()


@pytest.fixture
def client(
    database: tuple[Engine, sessionmaker[Session]],
) -> Generator[TestClient, None, None]:
    _engine, factory = database

    def override_get_db() -> Generator[Session, None, None]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    # Do not use TestClient as a context manager: the lifespan hook would seed
    # and touch the real MySQL database instead of the isolated SQLite one.
    test_client = TestClient(app)
    yield test_client
    app.dependency_overrides.clear()


def test_empty_workspace_returns_version_3_revision_0(client: TestClient) -> None:
    response = get_workspace_response(client)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert response.json() == {
        "data": {
            "version": 3,
            "revision": 0,
            "updatedAt": None,
            "goals": [],
            "actions": [],
            "reflections": [],
        }
    }


def test_first_put_returns_snapshot_and_get_reads_it_back(client: TestClient) -> None:
    payload = make_snapshot()

    response = put_workspace(client, payload)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    data = response.json()["data"]
    assert data["version"] == 3
    assert data["revision"] == 1
    assert data["updatedAt"] == data["reflections"][0]["updatedAt"]
    assert re.fullmatch(UTC_Z_PATTERN, data["updatedAt"])
    assert datetime.fromisoformat(data["updatedAt"].replace("Z", "+00:00")) is not None
    assert data["goals"] == [
        {
            "id": "goal-1",
            "title": "完成 App 第一阶段",
            "why": "让闭环真正可用",
            "targetDate": "2027-01-31",
            "progress": 35,
            "createdAt": "2026-12-21T08:00:00.000Z",
            "nextAction": "完成地址簿注册联调",
        }
    ]
    assert data["actions"] == [
        {
            "id": "action-1",
            "title": "完成地址簿注册联调",
            "date": "2026-12-21",
            "goalId": "goal-1",
            "completed": False,
            "createdAt": "2026-12-21T08:05:00.000Z",
            "isDailyFocus": True,
            "fromGoalNextAction": True,
        }
    ]
    assert data["reflections"] == [
        {
            "date": "2026-12-20",
            "win": "把注册流程走通了。",
            "lesson": "小步验证更可靠。",
            "nextStep": "明天补充错误提示。",
            "updatedAt": data["updatedAt"],
        }
    ]

    read_back = get_workspace_response(client)
    assert read_back.status_code == 200
    assert read_back.json() == response.json()


def test_second_put_increments_revision_and_replaces_old_rows(
    client: TestClient,
) -> None:
    first = put_workspace(client, make_snapshot())
    assert first.status_code == 200
    assert first.json()["data"]["revision"] == 1

    second_payload = {
        "baseRevision": 1,
        "goals": [
            make_goal(
                "goal-2",
                title="第二阶段目标",
                progress=60,
                createdAt="2026-12-22T01:00:00.000Z",
            )
        ],
        "actions": [
            make_action(
                "action-2",
                title="新的关键行动",
                date="2026-12-22",
                goalId="goal-2",
                createdAt="2026-12-22T01:05:00.000Z",
            )
        ],
        "reflections": [
            make_reflection(
                date="2026-12-21",
                win="今天完成了目标拆解。",
            )
        ],
    }
    second = put_workspace(client, second_payload)

    assert second.status_code == 200
    data = second.json()["data"]
    assert data["revision"] == 2
    assert [goal["id"] for goal in data["goals"]] == ["goal-2"]
    assert [action["id"] for action in data["actions"]] == ["action-2"]
    assert [item["date"] for item in data["reflections"]] == ["2026-12-21"]
    assert data["goals"][0]["progress"] == 60
    assert data["actions"][0]["isDailyFocus"] is True

    read_back = get_workspace_response(client)
    assert read_back.status_code == 200
    assert read_back.json() == second.json()
    assert read_back.json()["data"]["revision"] == 2


@pytest.mark.parametrize("stale_revision", [0, 2, 99])
def test_stale_base_revision_returns_409_and_keeps_data(
    client: TestClient,
    stale_revision: int,
) -> None:
    first = put_workspace(client, make_snapshot())
    assert first.status_code == 200
    before = get_workspace_response(client).json()

    stale_payload = {
        "baseRevision": stale_revision,
        "goals": [make_goal("goal-stale", title="不应写入")],
        "actions": [],
        "reflections": [],
    }
    rejected = put_workspace(client, stale_payload)

    error = assert_error(rejected, 409, "SYNC_CONFLICT", SYNC_CONFLICT_MESSAGE)
    assert error["fields"] == {}
    assert get_workspace_response(client).json() == before


@pytest.mark.parametrize(
    "bad_revision",
    [-1, -100, True, False, "0", "1", 1.0, 0.5, None, [], {}],
)
def test_illegal_base_revision_returns_400(
    client: TestClient,
    bad_revision: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(baseRevision=bad_revision),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "baseRevision")
    assert get_workspace_response(client).json()["data"]["revision"] == 0
    assert get_workspace_response(client).json()["data"]["goals"] == []


def test_missing_base_revision_returns_400(client: TestClient) -> None:
    payload = make_snapshot()
    payload.pop("baseRevision")

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["fields"]["baseRevision"] == "该字段为必填项"


@pytest.mark.parametrize("missing_key", ["goals", "actions", "reflections"])
def test_missing_snapshot_sections_return_400(
    client: TestClient,
    missing_key: str,
) -> None:
    payload = make_snapshot()
    payload.pop(missing_key)

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, missing_key)


def test_next_action_is_trimmed_and_blank_saved_as_empty(client: TestClient) -> None:
    payload = make_snapshot(
        goals=[
            make_goal("goal-trim", nextAction="  完成联调  "),
            make_goal(
                "goal-blank",
                nextAction=" \t\n ",
                createdAt="2026-12-21T08:01:00.000Z",
            ),
            make_goal(
                "goal-default",
                createdAt="2026-12-21T08:02:00.000Z",
            ),
        ],
        actions=[],
        reflections=[],
    )
    payload["goals"][2].pop("nextAction")

    response = put_workspace(client, payload)

    assert response.status_code == 200
    goals = {goal["id"]: goal for goal in response.json()["data"]["goals"]}
    assert goals["goal-trim"]["nextAction"] == "完成联调"
    assert goals["goal-blank"]["nextAction"] == ""
    assert goals["goal-default"]["nextAction"] == ""


@pytest.mark.parametrize("length", [100, 101])
def test_next_action_length_limit(client: TestClient, length: int) -> None:
    payload = make_snapshot(actions=[], reflections=[])
    payload["goals"][0]["nextAction"] = "步" * length

    response = put_workspace(client, payload)

    if length == 100:
        assert response.status_code == 200
        assert response.json()["data"]["goals"][0]["nextAction"] == "步" * 100
    else:
        error = assert_error(response, 400, "VALIDATION_ERROR")
        assert_has_field(error, "nextAction")
        assert get_workspace_response(client).json()["data"]["revision"] == 0


def test_next_action_100_chars_after_trim_is_allowed(client: TestClient) -> None:
    payload = make_snapshot(actions=[], reflections=[])
    payload["goals"][0]["nextAction"] = "  " + ("x" * 100) + "  "

    response = put_workspace(client, payload)

    assert response.status_code == 200
    assert response.json()["data"]["goals"][0]["nextAction"] == "x" * 100


@pytest.mark.parametrize("bad_progress", [-1, -50, 101, 999, True, False, "50", 50.0, 50.5, None])
def test_progress_out_of_range_or_wrong_type_returns_400(
    client: TestClient,
    bad_progress: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(goals=[make_goal(progress=bad_progress)]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "progress")
    assert get_workspace_response(client).json()["data"]["goals"] == []


@pytest.mark.parametrize("progress", [0, 1, 50, 35, 100])
def test_progress_boundaries_are_accepted(client: TestClient, progress: int) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal(progress=progress)],
            actions=[],
            reflections=[],
        ),
    )

    assert response.status_code == 200
    assert response.json()["data"]["goals"][0]["progress"] == progress


def test_progress_defaults_to_zero_when_omitted(client: TestClient) -> None:
    goal = make_goal()
    goal.pop("progress")

    response = put_workspace(
        client,
        make_snapshot(goals=[goal], actions=[], reflections=[]),
    )

    assert response.status_code == 200
    assert response.json()["data"]["goals"][0]["progress"] == 0


def test_duplicate_goal_ids_are_rejected_after_trimming(client: TestClient) -> None:
    payload = make_snapshot(
        goals=[
            make_goal("goal-dup"),
            make_goal("  goal-dup  ", createdAt="2026-12-21T08:01:00.000Z"),
        ],
        actions=[],
        reflections=[],
    )

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["fields"] == {"goals": "目标 ID 不能重复"}
    assert get_workspace_response(client).json()["data"] == {
        "version": 3,
        "revision": 0,
        "updatedAt": None,
        "goals": [],
        "actions": [],
        "reflections": [],
    }


def test_duplicate_action_ids_are_rejected(client: TestClient) -> None:
    payload = make_snapshot(
        actions=[
            make_action("action-dup", isDailyFocus=False),
            make_action(
                " action-dup ",
                date="2026-12-22",
                isDailyFocus=False,
                createdAt="2026-12-21T08:06:00.000Z",
            ),
        ],
        reflections=[],
    )

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["fields"] == {"actions": "行动 ID 不能重复"}
    assert get_workspace_response(client).json()["data"]["revision"] == 0


def test_goal_and_action_id_spaces_are_independent(client: TestClient) -> None:
    payload = make_snapshot(
        goals=[make_goal("shared-id")],
        actions=[make_action("shared-id", goalId="shared-id")],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["goals"][0]["id"] == "shared-id"
    assert data["actions"][0]["id"] == "shared-id"
    assert data["actions"][0]["goalId"] == "shared-id"
    assert data["actions"][0]["isDailyFocus"] is True


def test_two_daily_focus_actions_on_same_date_return_400(client: TestClient) -> None:
    payload = make_snapshot(
        actions=[
            make_action("focus-1"),
            make_action(
                "focus-2",
                title="另一件关键进展",
                createdAt="2026-12-21T08:06:00.000Z",
            ),
        ],
        reflections=[],
    )

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR", DAILY_FOCUS_MESSAGE)
    assert error["fields"] == {"actions": DAILY_FOCUS_MESSAGE}
    assert get_workspace_response(client).json()["data"]["revision"] == 0
    assert get_workspace_response(client).json()["data"]["actions"] == []


def test_completed_daily_focus_still_counts_for_uniqueness(client: TestClient) -> None:
    payload = make_snapshot(
        actions=[
            make_action(
                "focus-done",
                completed=True,
                completedAt="2026-12-21T09:00:00.000Z",
            ),
            make_action(
                "focus-second",
                date="2026-12-21",
                createdAt="2026-12-21T09:10:00.000Z",
            ),
        ],
        reflections=[],
    )

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR", DAILY_FOCUS_MESSAGE)
    assert error["fields"] == {"actions": DAILY_FOCUS_MESSAGE}


def test_daily_focus_on_different_dates_is_allowed(client: TestClient) -> None:
    payload = make_snapshot(
        actions=[
            make_action("focus-day-1"),
            make_action(
                "focus-day-2",
                date="2026-12-22",
                createdAt="2026-12-21T08:06:00.000Z",
            ),
            make_action(
                "ordinary-same-day",
                goalId="goal-1",
                isDailyFocus=False,
                createdAt="2026-12-21T08:07:00.000Z",
            ),
        ],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    actions = {action["id"]: action for action in response.json()["data"]["actions"]}
    assert actions["focus-day-1"]["isDailyFocus"] is True
    assert actions["focus-day-2"]["isDailyFocus"] is True
    assert actions["ordinary-same-day"]["isDailyFocus"] is False
    assert actions["ordinary-same-day"]["goalId"] == "goal-1"


def test_daily_focus_without_goal_is_normalized_to_false(client: TestClient) -> None:
    payload = make_snapshot(
        actions=[
            make_action("focus-no-goal", goalId=None, fromGoalNextAction=True),
            make_action(
                "focus-dangling",
                goalId="missing-goal",
                createdAt="2026-12-21T08:06:00.000Z",
            ),
            make_action(
                "ordinary-dangling",
                goalId="also-missing",
                isDailyFocus=False,
                fromGoalNextAction=True,
                createdAt="2026-12-21T08:07:00.000Z",
            ),
        ],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    actions = {action["id"]: action for action in response.json()["data"]["actions"]}
    assert actions["focus-no-goal"]["isDailyFocus"] is False
    assert "goalId" not in actions["focus-no-goal"]
    assert actions["focus-no-goal"]["fromGoalNextAction"] is True
    assert actions["focus-dangling"]["isDailyFocus"] is False
    assert "goalId" not in actions["focus-dangling"]
    assert actions["focus-dangling"]["fromGoalNextAction"] is True
    assert actions["ordinary-dangling"]["isDailyFocus"] is False
    assert "goalId" not in actions["ordinary-dangling"]
    assert actions["ordinary-dangling"]["fromGoalNextAction"] is True

    for action in actions.values():
        assert "completedAt" not in action
        assert action["completed"] is False


def test_completed_focus_action_keeps_daily_focus_and_completed_at(
    client: TestClient,
) -> None:
    payload = make_snapshot(
        actions=[
            make_action(
                "focus-done",
                completed=True,
                completedAt="2026-12-21T16:30:00.000+08:00",
            )
        ],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    action = response.json()["data"]["actions"][0]
    assert action["completed"] is True
    assert action["isDailyFocus"] is True
    assert action["goalId"] == "goal-1"
    assert action["completedAt"] == "2026-12-21T08:30:00.000Z"


@pytest.mark.parametrize(
    ("completed_at", "expected"),
    [
        ("2026-12-21T16:30:00.000+08:00", "2026-12-21T08:30:00.000Z"),
        ("2026-12-21T08:30:00.000Z", "2026-12-21T08:30:00.000Z"),
        ("2026-12-21T08:30:00", "2026-12-21T08:30:00.000Z"),
        ("2026-12-21T03:30:00-05:00", "2026-12-21T08:30:00.000Z"),
        ("2026-12-21T08:30:00.250Z", "2026-12-21T08:30:00.250Z"),
    ],
)
def test_completed_at_is_converted_to_utc_milliseconds(
    client: TestClient,
    completed_at: str,
    expected: str,
) -> None:
    payload = make_snapshot(
        actions=[make_action(completed=True, completedAt=completed_at)],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    assert response.json()["data"]["actions"][0]["completedAt"] == expected


@pytest.mark.parametrize("completed_at", [None])
def test_completed_action_without_completed_at_omits_key(
    client: TestClient,
    completed_at: Any,
) -> None:
    payload = make_snapshot(
        actions=[make_action(completed=True, completedAt=completed_at)],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    action = response.json()["data"]["actions"][0]
    assert action["completed"] is True
    assert action["isDailyFocus"] is True
    assert "completedAt" not in action


@pytest.mark.parametrize(
    "bad_completed_at",
    ["", "not-a-date", "2026-12-21", "2026-12-21T8:00:00Z", 1234567890, True, []],
)
def test_invalid_completed_at_returns_400(
    client: TestClient,
    bad_completed_at: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            actions=[make_action(completed=True, completedAt=bad_completed_at)],
            reflections=[],
        ),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "completedAt")


@pytest.mark.parametrize("completed_at", ["2026-12-21T09:00:00.000Z", None])
def test_unfinished_action_clears_completed_at(
    client: TestClient,
    completed_at: Any,
) -> None:
    payload = make_snapshot(
        actions=[make_action(completed=False, completedAt=completed_at)],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    action = response.json()["data"]["actions"][0]
    assert action["completed"] is False
    assert "completedAt" not in action
    assert action["isDailyFocus"] is True


def test_goal_id_is_trimmed_and_blank_becomes_no_goal(client: TestClient) -> None:
    payload = make_snapshot(
        actions=[
            make_action("trim-goal", goalId="  goal-1  "),
            make_action(
                "blank-goal",
                goalId="   ",
                isDailyFocus=True,
                createdAt="2026-12-21T08:06:00.000Z",
            ),
            make_action(
                "null-goal",
                goalId=None,
                isDailyFocus=False,
                createdAt="2026-12-21T08:07:00.000Z",
            ),
        ],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    actions = {action["id"]: action for action in response.json()["data"]["actions"]}
    assert actions["trim-goal"]["goalId"] == "goal-1"
    assert actions["trim-goal"]["isDailyFocus"] is True
    assert "goalId" not in actions["blank-goal"]
    assert actions["blank-goal"]["isDailyFocus"] is False
    assert "goalId" not in actions["null-goal"]
    assert actions["null-goal"]["isDailyFocus"] is False


@pytest.mark.parametrize(
    "bad_goal_id",
    [123, True, [], {}],
)
def test_goal_id_must_be_string_or_null(client: TestClient, bad_goal_id: Any) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            actions=[make_action(goalId=bad_goal_id)],
            reflections=[],
        ),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "goalId")


@pytest.mark.parametrize(
    "completed",
    ["false", "true", 0, 1, None, [], {}],
)
def test_boolean_flags_are_strict(client: TestClient, completed: Any) -> None:
    response = put_workspace(
        client,
        make_snapshot(actions=[make_action(completed=completed)], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "completed")


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("isDailyFocus", "yes"),
        ("isDailyFocus", 1),
        ("isDailyFocus", None),
        ("fromGoalNextAction", "true"),
        ("fromGoalNextAction", 0),
        ("fromGoalNextAction", None),
    ],
)
def test_focus_and_origin_flags_are_strict(
    client: TestClient,
    field: str,
    bad_value: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(actions=[make_action(**{field: bad_value})], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, field)


def test_action_defaults_when_optional_fields_omitted(client: TestClient) -> None:
    action = {
        "id": "action-minimal",
        "title": "普通待办",
        "date": "2026-12-21",
        "createdAt": "2026-12-21T08:10:00.000Z",
    }
    response = put_workspace(
        client,
        make_snapshot(actions=[action], reflections=[]),
    )

    assert response.status_code == 200
    assert response.json()["data"]["actions"] == [
        {
            "id": "action-minimal",
            "title": "普通待办",
            "date": "2026-12-21",
            "completed": False,
            "createdAt": "2026-12-21T08:10:00.000Z",
            "isDailyFocus": False,
            "fromGoalNextAction": False,
        }
    ]


@pytest.mark.parametrize(
    "target_date",
    ["", None],
)
def test_empty_target_date_is_omitted(
    client: TestClient,
    target_date: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal(targetDate=target_date)],
            actions=[],
            reflections=[],
        ),
    )

    assert response.status_code == 200
    goal = response.json()["data"]["goals"][0]
    assert "targetDate" not in goal
    assert set(goal) == {
        "id",
        "title",
        "why",
        "progress",
        "createdAt",
        "nextAction",
    }


@pytest.mark.parametrize(
    "bad_date",
    [
        "2027-1-31",
        "2027-01-3",
        "2027-02-30",
        "2027-13-01",
        "2027/01/31",
        "2027-01-31T00:00:00.000Z",
        20270131,
        True,
        [],
        "not-a-date",
    ],
)
def test_invalid_target_date_returns_400(client: TestClient, bad_date: Any) -> None:
    response = put_workspace(
        client,
        make_snapshot(goals=[make_goal(targetDate=bad_date)]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "targetDate")


@pytest.mark.parametrize(
    "target_date",
    [None, ""],
)
def test_missing_target_date_key_or_null(
    client: TestClient,
    target_date: Any,
) -> None:
    goal = make_goal()
    if target_date is None:
        goal.pop("targetDate")
    else:
        goal["targetDate"] = ""
    response = put_workspace(
        client,
        make_snapshot(goals=[goal], actions=[], reflections=[]),
    )

    assert response.status_code == 200
    assert "targetDate" not in response.json()["data"]["goals"][0]


def test_valid_target_date_is_serialized_as_ymd(client: TestClient) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal(targetDate="2028-02-29")],
            actions=[],
            reflections=[],
        ),
    )

    assert response.status_code == 200
    assert response.json()["data"]["goals"][0]["targetDate"] == "2028-02-29"


@pytest.mark.parametrize(
    ("created_at", "expected"),
    [
        ("2026-12-21T08:00:00.000Z", "2026-12-21T08:00:00.000Z"),
        ("2026-12-21T16:00:00+08:00", "2026-12-21T08:00:00.000Z"),
        ("2026-12-21T03:00:00-05:00", "2026-12-21T08:00:00.000Z"),
        ("2026-12-21T08:00:00", "2026-12-21T08:00:00.000Z"),
        ("2026-12-21T08:00:00.000+00:00", "2026-12-21T08:00:00.000Z"),
        ("2026-12-20T23:30:00.000-05:30", "2026-12-21T05:00:00.000Z"),
        ("2026-12-21T08:00:00.000z", "2026-12-21T08:00:00.000Z"),
    ],
)
def test_created_at_is_converted_to_utc(
    client: TestClient,
    created_at: str,
    expected: str,
) -> None:
    payload = make_snapshot(
        goals=[make_goal(createdAt=created_at)],
        actions=[make_action(createdAt=created_at)],
        reflections=[],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["goals"][0]["createdAt"] == expected
    assert data["actions"][0]["createdAt"] == expected
    assert get_workspace_response(client).json()["data"]["goals"][0][
        "createdAt"
    ] == expected


@pytest.mark.parametrize(
    "bad_created_at",
    [
        "2026-12-21",
        "not-a-datetime",
        "2026-13-01T08:00:00Z",
        "2026-12-21T25:00:00Z",
        "2026-12-21T08:00:00+25:00",
        1234567890,
        True,
        None,
        [],
    ],
)
def test_invalid_created_at_returns_400(
    client: TestClient,
    bad_created_at: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal(createdAt=bad_created_at)],
            actions=[],
            reflections=[],
        ),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "createdAt")


@pytest.mark.parametrize("bad_created_at", [None, "2026-12-21"])
def test_missing_created_at_returns_400(
    client: TestClient,
    bad_created_at: Any,
) -> None:
    goal = make_goal()
    goal.pop("createdAt")
    if bad_created_at is not None:
        goal["createdAt"] = bad_created_at
    response = put_workspace(
        client,
        make_snapshot(goals=[goal], actions=[], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "createdAt")


@pytest.mark.parametrize(
    "bad_date",
    ["2026-1-1", "2026-02-30", "2026/12/21", "2026-12-21T00:00:00Z", 20261221, None, ""],
)
def test_action_date_validation(client: TestClient, bad_date: Any) -> None:
    response = put_workspace(
        client,
        make_snapshot(actions=[make_action(date=bad_date)], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "date")


def test_action_missing_date_returns_400(client: TestClient) -> None:
    action = make_action()
    action.pop("date")

    response = put_workspace(
        client,
        make_snapshot(actions=[action], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert field_message(error, "date") == "该字段为必填项"


@pytest.mark.parametrize(
    "bad_id",
    ["", "   ", "\t\n", "x" * 65, None, 123, True, [], "  " + "x" * 65],
)
def test_goal_id_validation(client: TestClient, bad_id: Any) -> None:
    response = put_workspace(
        client,
        make_snapshot(goals=[make_goal(id=bad_id)], actions=[], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "id")


def test_goal_id_is_trimmed_and_64_chars_allowed(client: TestClient) -> None:
    long_id = "g" * 64
    response = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal(id=f"  {long_id}  ")],
            actions=[],
            reflections=[],
        ),
    )

    assert response.status_code == 200
    assert response.json()["data"]["goals"][0]["id"] == long_id


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("title", ""),
        ("title", "   "),
        ("title", "题" * 501),
        ("title", None),
        ("title", 123),
        ("why", "因" * 5001),
        ("why", None),
        ("why", 123),
    ],
)
def test_goal_text_validation(
    client: TestClient,
    field: str,
    bad_value: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(goals=[make_goal(**{field: bad_value})], actions=[], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, field)


def test_goal_text_is_trimmed_and_defaults_are_applied(client: TestClient) -> None:
    goal = {
        "id": "  goal-minimal  ",
        "title": "  最小目标  ",
        "createdAt": "2026-12-21T08:00:00.000Z",
    }
    response = put_workspace(
        client,
        make_snapshot(goals=[goal], actions=[], reflections=[]),
    )

    assert response.status_code == 200
    assert response.json()["data"]["goals"][0] == {
        "id": "goal-minimal",
        "title": "最小目标",
        "why": "",
        "progress": 0,
        "createdAt": "2026-12-21T08:00:00.000Z",
        "nextAction": "",
    }


def test_why_is_trimmed(client: TestClient) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal(why="  为了每天都能看见进展。  ")],
            actions=[],
            reflections=[],
        ),
    )

    assert response.status_code == 200
    assert response.json()["data"]["goals"][0]["why"] == "为了每天都能看见进展。"


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("title", ""),
        ("title", "   "),
        ("title", "题" * 501),
        ("title", None),
        ("title", 123),
        ("id", "   "),
        ("id", "a" * 65),
        ("id", None),
    ],
)
def test_action_text_validation(
    client: TestClient,
    field: str,
    bad_value: Any,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(actions=[make_action(**{field: bad_value})], reflections=[]),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, field)


def test_action_title_is_trimmed(client: TestClient) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            actions=[make_action(title="  完成注册联调  ")],
            reflections=[],
        ),
    )

    assert response.status_code == 200
    assert response.json()["data"]["actions"][0]["title"] == "完成注册联调"


@pytest.mark.parametrize(
    "extra_key",
    ["version", "userId", "updatedAt", "goals_extra"],
)
def test_unknown_top_level_fields_are_rejected(
    client: TestClient,
    extra_key: str,
) -> None:
    payload = make_snapshot()
    payload[extra_key] = "unexpected"

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, extra_key)
    assert get_workspace_response(client).json()["data"]["revision"] == 0


@pytest.mark.parametrize(
    ("section", "extra_key"),
    [
        ("goals", "userId"),
        ("goals", "updatedAt"),
        ("actions", "updatedAt"),
        ("actions", "dailyFocusDate"),
        ("actions", "userId"),
        ("reflections", "updatedAt"),
        ("reflections", "userId"),
    ],
)
def test_unknown_nested_fields_are_rejected(
    client: TestClient,
    section: str,
    extra_key: str,
) -> None:
    payload = make_snapshot()
    payload[section][0][extra_key] = "unexpected"

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, extra_key)


def test_request_fields_must_use_camel_case(client: TestClient) -> None:
    payload = {
        "base_revision": 0,
        "goals": [],
        "actions": [],
        "reflections": [],
    }

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "base_revision")


def test_reflection_preserves_user_text_and_defaults(client: TestClient) -> None:
    payload = make_snapshot(
        actions=[],
        reflections=[
            make_reflection(
                date="2026-12-20",
                win="  今天把注册流程走通了，  真的很好。\n",
                lesson="",
                nextStep="   ",
            ),
            {"date": "2026-12-19"},
        ],
    )

    response = put_workspace(client, payload)

    assert response.status_code == 200
    reflections = {
        item["date"]: item for item in response.json()["data"]["reflections"]
    }
    assert reflections["2026-12-20"]["win"] == "  今天把注册流程走通了，  真的很好。\n"
    assert reflections["2026-12-20"]["lesson"] == ""
    assert reflections["2026-12-20"]["nextStep"] == "   "
    assert reflections["2026-12-20"]["updatedAt"] == response.json()["data"]["updatedAt"]
    assert reflections["2026-12-19"] == {
        "date": "2026-12-19",
        "win": "",
        "lesson": "",
        "nextStep": "",
        "updatedAt": response.json()["data"]["updatedAt"],
    }
    assert get_workspace_response(client).json() == response.json()


def test_reflection_fields_accept_5000_chars(client: TestClient) -> None:
    text = "复" * 5000
    response = put_workspace(
        client,
        make_snapshot(
            goals=[],
            actions=[],
            reflections=[make_reflection(win=text, lesson=text, nextStep=text)],
        ),
    )

    assert response.status_code == 200
    reflection = response.json()["data"]["reflections"][0]
    assert reflection["win"] == text
    assert reflection["lesson"] == text
    assert reflection["nextStep"] == text


@pytest.mark.parametrize("field", ["win", "lesson", "nextStep"])
def test_reflection_field_over_5000_chars_returns_400(
    client: TestClient,
    field: str,
) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[],
            actions=[],
            reflections=[make_reflection(**{field: "复" * 5001})],
        ),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, field)
    assert get_workspace_response(client).json()["data"]["revision"] == 0


@pytest.mark.parametrize("field", ["win", "lesson", "nextStep"])
def test_reflection_null_fields_are_rejected(client: TestClient, field: str) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[],
            actions=[],
            reflections=[make_reflection(**{field: None})],
        ),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, field)


def test_duplicate_reflection_dates_return_400(client: TestClient) -> None:
    payload = make_snapshot(
        goals=[],
        actions=[],
        reflections=[
            make_reflection(date="2026-12-20", win="第一份"),
            make_reflection(date="2026-12-20", win="第二份"),
        ],
    )

    response = put_workspace(client, payload)

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["fields"] == {"reflections": "同一天只能保存一份复盘"}
    assert get_workspace_response(client).json()["data"]["revision"] == 0


@pytest.mark.parametrize(
    "bad_date",
    ["2026-1-1", "2026-02-30", "2026-12-21T00:00:00Z", 20261221, None, ""],
)
def test_reflection_date_validation(client: TestClient, bad_date: Any) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[],
            actions=[],
            reflections=[make_reflection(date=bad_date)],
        ),
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert_has_field(error, "date")


def test_reflections_are_ordered_by_date(client: TestClient) -> None:
    response = put_workspace(
        client,
        make_snapshot(
            goals=[],
            actions=[],
            reflections=[
                make_reflection(date="2026-12-22"),
                make_reflection(date="2026-12-20"),
                make_reflection(date="2026-12-21"),
            ],
        ),
    )

    assert response.status_code == 200
    assert [item["date"] for item in response.json()["data"]["reflections"]] == [
        "2026-12-20",
        "2026-12-21",
        "2026-12-22",
    ]


def test_empty_snapshot_is_allowed_and_clears_existing_data(
    client: TestClient,
    database: tuple[Engine, sessionmaker[Session]],
) -> None:
    _engine, factory = database

    first = put_workspace(client, make_snapshot())
    assert first.status_code == 200

    cleared = put_workspace(
        client,
        {
            "baseRevision": 1,
            "goals": [],
            "actions": [],
            "reflections": [],
        },
    )

    assert cleared.status_code == 200
    data = cleared.json()["data"]
    assert data["version"] == 3
    assert data["revision"] == 2
    assert data["updatedAt"] is not None
    assert data["goals"] == []
    assert data["actions"] == []
    assert data["reflections"] == []
    assert get_workspace_response(client).json() == cleared.json()

    with factory() as session:
        assert session.scalars(select(Goal)).all() == []
        assert session.scalars(select(Action)).all() == []
        assert session.scalars(select(Reflection)).all() == []
        revision_row = session.get(AppStateRevision, "user-1")
        assert revision_row is not None
        assert revision_row.revision == 2


def test_first_put_can_be_empty_snapshot(client: TestClient) -> None:
    response = put_workspace(
        client,
        {
            "baseRevision": 0,
            "goals": [],
            "actions": [],
            "reflections": [],
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["revision"] == 1
    assert data["updatedAt"] is not None
    assert data["goals"] == []
    assert data["actions"] == []
    assert data["reflections"] == []
    assert get_workspace_response(client).json() == response.json()

    next_save = put_workspace(client, make_snapshot(base_revision=1))
    assert next_save.status_code == 200
    assert next_save.json()["data"]["revision"] == 2
    assert next_save.json()["data"]["goals"][0]["id"] == "goal-1"

    cleared_again = put_workspace(
        client,
        {
            "baseRevision": 2,
            "goals": [],
            "actions": [],
            "reflections": [],
        },
    )
    assert cleared_again.status_code == 200
    assert cleared_again.json()["data"]["revision"] == 3
    assert cleared_again.json()["data"]["goals"] == []
    assert get_workspace_response(client).json() == cleared_again.json()


def test_same_client_ids_are_isolated_between_users(client: TestClient) -> None:
    alice_first = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal("goal-1", title="用户 A 的目标")],
            actions=[make_action("action-1", title="用户 A 的行动", goalId="goal-1")],
            reflections=[make_reflection(win="用户 A 的复盘")],
        ),
        user_id="user-1",
    )
    assert alice_first.status_code == 200

    bob_empty = get_workspace_response(client, user_id="user-2")
    assert bob_empty.status_code == 200
    assert bob_empty.json()["data"] == {
        "version": 3,
        "revision": 0,
        "updatedAt": None,
        "goals": [],
        "actions": [],
        "reflections": [],
    }

    bob_first = put_workspace(
        client,
        make_snapshot(
            goals=[make_goal("goal-1", title="用户 B 的目标")],
            actions=[make_action("action-1", title="用户 B 的行动", goalId="goal-1")],
            reflections=[make_reflection(win="用户 B 的复盘")],
        ),
        user_id="user-2",
    )
    assert bob_first.status_code == 200
    assert bob_first.json()["data"]["revision"] == 1
    assert bob_first.json()["data"]["goals"][0]["title"] == "用户 B 的目标"

    alice_read = get_workspace_response(client, user_id="user-1").json()["data"]
    bob_read = get_workspace_response(client, user_id="user-2").json()["data"]
    assert alice_read["revision"] == 1
    assert bob_read["revision"] == 1
    assert alice_read["goals"][0]["title"] == "用户 A 的目标"
    assert alice_read["actions"][0]["title"] == "用户 A 的行动"
    assert alice_read["reflections"][0]["win"] == "用户 A 的复盘"
    assert bob_read["goals"][0]["title"] == "用户 B 的目标"
    assert bob_read["actions"][0]["title"] == "用户 B 的行动"
    assert bob_read["reflections"][0]["win"] == "用户 B 的复盘"

    bob_second = put_workspace(
        client,
        make_snapshot(
            base_revision=1,
            goals=[make_goal("goal-1", title="用户 B 的第二版")],
            actions=[],
            reflections=[],
        ),
        user_id="user-2",
    )
    assert bob_second.status_code == 200
    assert bob_second.json()["data"]["revision"] == 2
    assert bob_second.json()["data"]["goals"][0]["title"] == "用户 B 的第二版"

    alice_after_bob_save = get_workspace_response(client, user_id="user-1").json()["data"]
    assert alice_after_bob_save == alice_read
    assert alice_after_bob_save["revision"] == 1
    assert alice_after_bob_save["goals"][0]["title"] == "用户 A 的目标"
    assert alice_after_bob_save["actions"][0]["id"] == "action-1"

    alice_stale = put_workspace(
        client,
        make_snapshot(
            base_revision=0,
            goals=[make_goal("goal-1", title="不应覆盖")],
            actions=[],
            reflections=[],
        ),
        user_id="user-1",
    )
    assert_error(alice_stale, 409, "SYNC_CONFLICT", SYNC_CONFLICT_MESSAGE)
    assert get_workspace_response(client, user_id="user-1").json()["data"] == alice_read


@pytest.mark.parametrize("method", ["get", "put"])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer invalid-token"},
        {"Authorization": "Bearer "},
        {"Authorization": "Basic dXNlcjox"},
        {"Authorization": "Bearer not.a.jwt"},
    ],
)
def test_missing_or_invalid_token_returns_401(
    client: TestClient,
    method: str,
    headers: dict[str, str],
) -> None:
    if method == "get":
        response = client.get(WORKSPACE_URL, headers=headers)
    else:
        response = client.put(WORKSPACE_URL, json=make_snapshot(), headers=headers)

    error = assert_error(response, 401, "UNAUTHORIZED")
    assert error["fields"] == {}
    assert get_workspace_response(client).json()["data"]["revision"] == 0
    assert get_workspace_response(client).json()["data"]["goals"] == []


def test_token_for_unknown_user_returns_401(client: TestClient) -> None:
    response = client.get(WORKSPACE_URL, headers=auth_headers("ghost-user"))
    error = assert_error(response, 401, "UNAUTHORIZED")
    assert error["fields"] == {}


def test_expired_and_wrong_secret_tokens_return_401(client: TestClient) -> None:
    from datetime import timedelta

    expired = create_access_token("user-1", expires_delta=timedelta(seconds=-1))
    wrong_secret = create_access_token("user-1")
    import jwt

    wrong_secret_token = jwt.encode(
        {"sub": "user-1", "exp": datetime(2099, 1, 1)},
        "wrong-secret-wrong-secret-wrong-secret",
        algorithm="HS256",
    )

    for token in (expired, wrong_secret_token):
        response = client.get(
            WORKSPACE_URL,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert_error(response, 401, "UNAUTHORIZED")
    assert wrong_secret != wrong_secret_token


def test_malformed_json_returns_400(client: TestClient) -> None:
    response = client.put(
        WORKSPACE_URL,
        content=b"{not valid json",
        headers={**auth_headers(), "Content-Type": "application/json"},
    )

    error = assert_error(response, 400, "VALIDATION_ERROR")
    assert error["fields"]
    assert get_workspace_response(client).json()["data"]["revision"] == 0


def test_non_object_json_body_returns_400(client: TestClient) -> None:
    response = client.put(WORKSPACE_URL, json=["not", "an", "object"], headers=auth_headers())

    assert_error(response, 400, "VALIDATION_ERROR")


def test_workspace_save_does_not_touch_addresses_or_users(
    client: TestClient,
    database: tuple[Engine, sessionmaker[Session]],
) -> None:
    _engine, factory = database
    address_payload = {
        "kind": "hotel",
        "name": "  陈晨  ",
        "phone": "138 0013 8000",
        "address": "上海市黄浦区南京东路 100 号 8 楼 806 室",
        "note": "前台代收，从东门进入",
    }
    created_address = client.post(
        "/api/v1/addresses",
        json=address_payload,
        headers=auth_headers("user-1"),
    )
    assert created_address.status_code == 201
    addresses_before = client.get(
        "/api/v1/addresses", headers=auth_headers("user-1")
    ).json()
    with factory() as session:
        users_before = [
            (user.id, user.username, user.display_name, user.is_active, user.updated_at)
            for user in session.scalars(select(User).order_by(User.id)).all()
        ]

    saved = put_workspace(client, make_snapshot(), user_id="user-1")
    assert saved.status_code == 200
    assert get_workspace_response(client, user_id="user-1").status_code == 200

    addresses_after = client.get(
        "/api/v1/addresses", headers=auth_headers("user-1")
    ).json()
    assert addresses_after == addresses_before
    assert addresses_after["data"][0]["id"] == created_address.json()["data"]["id"]
    assert client.get(
        "/api/v1/addresses", headers=auth_headers("user-2")
    ).json() == {"data": []}

    with factory() as session:
        users_after = [
            (user.id, user.username, user.display_name, user.is_active, user.updated_at)
            for user in session.scalars(select(User).order_by(User.id)).all()
        ]
        assert users_after == users_before
        assert len(session.scalars(select(Address)).all()) == 1


def test_workspace_rows_are_removed_when_user_is_deleted(
    client: TestClient,
    database: tuple[Engine, sessionmaker[Session]],
) -> None:
    _engine, factory = database
    assert put_workspace(client, make_snapshot(), user_id="user-1").status_code == 200
    assert put_workspace(client, make_snapshot(), user_id="user-2").status_code == 200

    with factory() as session:
        session.delete(session.get(User, "user-1"))
        session.commit()

    with factory() as session:
        for model in (Goal, Action, Reflection, AppStateRevision):
            remaining = session.scalars(select(model)).all()
            assert remaining, f"{model.__tablename__} rows for user-2 should remain"
            assert {row.user_id for row in remaining} == {"user-2"}


def test_integrity_error_during_commit_rolls_back_everything(
    database: tuple[Engine, sessionmaker[Session]],
) -> None:
    _engine, factory = database
    first_payload = WorkspacePutRequest.model_validate_json(
        json.dumps(make_snapshot())
    )
    with factory() as session:
        first = replace_workspace(session, "user-1", first_payload)
        assert first.revision == 1
        snapshot_before = get_workspace(session, "user-1").model_dump(
            by_alias=True, mode="json"
        )

        second_payload = WorkspacePutRequest.model_validate_json(
            json.dumps(
                {
                    "baseRevision": 1,
                    "goals": [
                        make_goal("goal-replacement", title="替换后的目标"),
                        make_goal(
                            "goal-replacement-2",
                            title="第二个替换目标",
                            createdAt="2026-12-21T08:01:00.000Z",
                        ),
                    ],
                    "actions": [
                        make_action(
                            "action-replacement",
                            goalId="goal-replacement",
                            isDailyFocus=False,
                        )
                    ],
                    "reflections": [
                        make_reflection(date="2026-12-21", win="替换后的复盘")
                    ],
                }
            )
        )
        original_commit = session.commit

        def failing_commit() -> None:
            session.flush()
            raise IntegrityError(
                "INSERT INTO app_state_revisions ...",
                {},
                Exception("duplicate revision primary key"),
            )

        session.commit = failing_commit  # type: ignore[method-assign]
        try:
            with pytest.raises(APIError) as exc_info:
                replace_workspace(session, "user-1", second_payload)
        finally:
            session.commit = original_commit  # type: ignore[method-assign]
            session.rollback()

        assert exc_info.value.status_code == 409
        assert exc_info.value.code == "SYNC_CONFLICT"
        assert exc_info.value.message == SYNC_CONFLICT_MESSAGE

        snapshot_after = get_workspace(session, "user-1").model_dump(
            by_alias=True, mode="json"
        )
        assert snapshot_after == snapshot_before
        assert snapshot_after["revision"] == 1
        assert [goal["id"] for goal in snapshot_after["goals"]] == ["goal-1"]
        assert [action["id"] for action in snapshot_after["actions"]] == ["action-1"]
        assert [item["date"] for item in snapshot_after["reflections"]] == ["2026-12-20"]


def test_openapi_documents_workspace_endpoints(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    path_item = schema["paths"][WORKSPACE_URL]

    assert set(path_item) == {"get", "put"}
    assert path_item["get"]["tags"] == ["workspace"]
    assert path_item["put"]["tags"] == ["workspace"]
    assert {"200", "401"} <= set(path_item["get"]["responses"])
    assert {"200", "400", "401", "409"} <= set(path_item["put"]["responses"])
    assert path_item["put"]["requestBody"]["content"]["application/json"]["schema"]
    for operation in path_item.values():
        for response in operation["responses"].values():
            assert response["description"]
    for any_path_item in schema["paths"].values():
        for operation in any_path_item.values():
            assert "422" not in operation.get("responses", {})

    conflict = path_item["put"]["responses"]["409"]["content"]
    assert "application/json; charset=utf-8" in conflict
    assert conflict["application/json; charset=utf-8"]["example"]["error"]["code"] == (
        "SYNC_CONFLICT"
    )


def test_cors_allows_workspace_get_and_put(client: TestClient) -> None:
    for method in ("GET", "PUT"):
        response = client.options(
            WORKSPACE_URL,
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "Content-Type,Authorization",
            },
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert method in response.headers["access-control-allow-methods"]


def test_workspace_tables_metadata_matches_contract() -> None:
    tables = Base.metadata.tables
    assert {"goals", "actions", "reflections", "app_state_revisions"} <= set(tables)

    assert [column.name for column in Goal.__table__.primary_key.columns] == [
        "user_id",
        "id",
    ]
    assert [column.name for column in Action.__table__.primary_key.columns] == [
        "user_id",
        "id",
    ]
    assert [column.name for column in Reflection.__table__.primary_key.columns] == [
        "user_id",
        "date",
    ]
    assert [column.name for column in AppStateRevision.__table__.primary_key.columns] == [
        "user_id"
    ]

    goal_indexes = {
        index.name: [column.name for column in index.columns]
        for index in Goal.__table__.indexes
    }
    assert goal_indexes == {"ix_goals_user_id": ["user_id"]}
    action_indexes = {
        index.name: [column.name for column in index.columns]
        for index in Action.__table__.indexes
    }
    assert action_indexes == {
        "ix_actions_user_date": ["user_id", "date"],
        "ix_actions_user_goal_id": ["user_id", "goal_id"],
    }
    assert len(Reflection.__table__.indexes) == 0
    assert len(AppStateRevision.__table__.indexes) == 0

    unique_constraints = [
        constraint
        for constraint in Action.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    assert len(unique_constraints) == 1
    unique = unique_constraints[0]
    assert unique.name == "uq_actions_user_daily_focus_date"
    assert [column.name for column in unique.columns] == [
        "user_id",
        "daily_focus_date",
    ]

    expected_fk_names = {
        Goal: "fk_goals_user_id_users",
        Action: "fk_actions_user_id_users",
        Reflection: "fk_reflections_user_id_users",
        AppStateRevision: "fk_app_state_revisions_user_id_users",
    }
    for model, expected_name in expected_fk_names.items():
        foreign_keys = list(model.__table__.foreign_keys)
        assert len(foreign_keys) == 1
        foreign_key = foreign_keys[0]
        assert foreign_key.target_fullname == "users.id"
        assert foreign_key.ondelete == "CASCADE"
        assert foreign_key.name == expected_name
        assert foreign_key.parent.name == "user_id"
        assert foreign_key.column.name == "id"
    assert len(Action.__table__.foreign_keys) == 1

    for model in (Goal, Action, Reflection, AppStateRevision):
        for column in model.__table__.columns:
            assert column.comment, f"{model.__table__.name}.{column.name} 缺少字段注释"

    goal_columns = Goal.__table__.columns
    assert isinstance(goal_columns.id.type, String) and goal_columns.id.type.length == 64
    assert isinstance(goal_columns.title.type, String) and goal_columns.title.type.length == 500
    assert isinstance(goal_columns.why.type, Text)
    assert isinstance(goal_columns.target_date.type, Date) and goal_columns.target_date.nullable
    assert isinstance(goal_columns.progress.type, Integer) and goal_columns.progress.default.arg == 0
    assert isinstance(goal_columns.next_action.type, String) and goal_columns.next_action.type.length == 100
    assert isinstance(goal_columns.created_at.type, DateTime) and not goal_columns.created_at.nullable
    assert isinstance(goal_columns.updated_at.type, DateTime) and not goal_columns.updated_at.nullable

    action_columns = Action.__table__.columns
    assert isinstance(action_columns.date.type, Date) and not action_columns.date.nullable
    assert isinstance(action_columns.goal_id.type, String) and action_columns.goal_id.nullable
    assert isinstance(action_columns.completed.type, Boolean)
    assert isinstance(action_columns.completed_at.type, DateTime) and action_columns.completed_at.nullable
    assert isinstance(action_columns.is_daily_focus.type, Boolean)
    assert isinstance(action_columns.daily_focus_date.type, Date) and action_columns.daily_focus_date.nullable
    assert isinstance(action_columns.from_goal_next_action.type, Boolean)
    assert action_columns.completed.default.arg is False
    assert action_columns.is_daily_focus.default.arg is False
    assert action_columns.from_goal_next_action.default.arg is False

    reflection_columns = Reflection.__table__.columns
    assert isinstance(reflection_columns.win.type, Text)
    assert isinstance(reflection_columns.lesson.type, Text)
    assert isinstance(reflection_columns.next_step.type, Text)
    assert isinstance(reflection_columns.updated_at.type, DateTime)
    assert reflection_columns.win.default.arg == ""
    assert reflection_columns.lesson.default.arg == ""
    assert reflection_columns.next_step.default.arg == ""

    revision_columns = AppStateRevision.__table__.columns
    assert isinstance(revision_columns.revision.type, Integer)
    assert revision_columns.revision.default.arg == 0
    assert isinstance(revision_columns.updated_at.type, DateTime)
    assert revision_columns.revision.nullable is False

    for column in Goal.__table__.columns:
        assert column.name in {
            "user_id",
            "id",
            "title",
            "why",
            "target_date",
            "progress",
            "next_action",
            "created_at",
            "updated_at",
        }
    assert set(Action.__table__.columns.keys()) == {
        "user_id",
        "id",
        "title",
        "date",
        "goal_id",
        "completed",
        "completed_at",
        "is_daily_focus",
        "daily_focus_date",
        "from_goal_next_action",
        "created_at",
        "updated_at",
    }
    assert set(Reflection.__table__.columns.keys()) == {
        "user_id",
        "date",
        "win",
        "lesson",
        "next_step",
        "updated_at",
    }
    assert set(AppStateRevision.__table__.columns.keys()) == {
        "user_id",
        "revision",
        "updated_at",
    }


def test_migration_revision_chain() -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    config = AlembicConfig(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "migrations"))
    script = ScriptDirectory.from_config(config)

    revision = script.get_revision("20261221_0002")
    assert revision is not None
    assert revision.revision == "20261221_0002"
    assert revision.down_revision == "20261221_0001"
    assert script.get_heads() == ["20261221_0002"]
    migration_file = (
        backend_dir
        / "migrations"
        / "versions"
        / "20261221_0002_workspace_sync.py"
    )
    assert migration_file.is_file()
    source = migration_file.read_text(encoding="utf-8")
    for table_name in ("goals", "actions", "reflections", "app_state_revisions"):
        assert f'"{table_name}"' in source
    assert source.count("def upgrade()") == 1
    assert source.count("def downgrade()") == 1
