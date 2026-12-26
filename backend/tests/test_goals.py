"""Goal system v1 backend tests.

Covers the model/migration, REST CRUD + versioning + isolation, live progress
(metric count/sum/average, weekly/monthly/none, gte/lte, Decimal, milestones,
open), weekly-review goals, the three AI tools, the goal_card block and a chat
end-to-end flow.  Databases are SQLite in-memory via ``helpers_records``.
"""

from __future__ import annotations

import ast
import io
import json
import logging
from contextlib import contextmanager, redirect_stdout
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import Date, JSON, String, func, select
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

import app.models as app_models
from app.ai.models import ModelTurn, ToolCall
from app.core.errors import APIError
from app.db.session import Base
from app.main import app
from app.models import Goal
from app.models.notifications import ToolExecution
from app.models.records import RecordKind
from app.schemas.blocks import BLOCK_MODELS, BLOCK_TYPES
from app.schemas.goals import GoalCreate, GoalUpdate
from app.services import blocks as blocks_service
from app.services import chat as chat_service
from app.services import goals as goals_service
from app.services import records as records_service
from app.services import tools as tools_service
from app.services import weekly_reviews as weekly_service
from app.services.time_utils import local_date, utc_now
from helpers_records import (
    add_assistant_message,
    auth_headers,
    client,
    database,
    make_record,
    seed_kinds,
    set_user_timezone,
)

# Friday 2026-12-25 10:00 in Asia/Shanghai. Current week: 12-21..12-27,
# current month: 12-01..12-31.
NOW = datetime(2026, 12, 25, 2, 0, 0)
WEEK_START = date(2026, 12, 21)
WEEK_END = date(2026, 12, 27)

BACKEND_DIR = Path(__file__).resolve().parents[1]
GOALS_MIGRATION_PATH = (
    BACKEND_DIR / "migrations" / "versions" / "20261225_0006_goals.py"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _metric_config(**overrides):
    config = {
        "kind": "exercise",
        "aggregation": "count",
        "unit": "次",
        "comparator": "gte",
        "target": "3",
    }
    config.update(overrides)
    return config


def _create(db, *, user_id: str = "user-1", now=NOW, **overrides):
    payload = {
        "title": "每周运动 3 次",
        "type": "metric",
        "startOn": "2026-12-01",
        "recurrence": "none",
        "metric": _metric_config(),
    }
    if overrides.get("type", "metric") != "metric":
        payload.pop("metric", None)
    payload.update(overrides)
    return goals_service.create_goal(
        db, user_id, GoalCreate.model_validate(payload), now=now
    )


def _add_record(
    db,
    day,
    *,
    kind: str = "exercise",
    value: str | None = "30",
    unit: str | None = "minute",
    user_id: str = "user-1",
    title: str | None = None,
):
    day_text = day if isinstance(day, str) else day.isoformat()
    return make_record(
        db,
        user_id=user_id,
        kind=kind,
        occurredOn=day_text,
        title=title or f"{kind} {day_text}",
        primaryValue=value,
        primaryUnit=unit,
    )


def _patch(db, goal, *, user_id: str = "user-1", now=NOW, **fields):
    payload = GoalUpdate.model_validate(fields)
    return goals_service.update_goal(db, user_id, goal.id, payload, now=now)


def _view(db, goal, *, now=NOW):
    return goals_service.goal_view(db, goal, now=now)


def _count(db, model) -> int:
    return int(db.scalar(select(func.count()).select_from(model)) or 0)


@contextmanager
def _preserve_logger_state():
    """Undo alembic's fileConfig(disable_existing_loggers=True) side effects.

    Offline ``command.upgrade(sql=True)`` reconfigures logging and disables all
    loggers created at import time (e.g. ``app.core.config``).  Later tests use
    caplog and would silently lose records, so snapshot and restore the flags.
    """
    manager = logging.Logger.manager
    saved = {
        name: (logger.disabled, logger.level)
        for name, logger in list(manager.loggerDict.items())
        if isinstance(logger, logging.Logger)
    }
    root = logging.getLogger()
    saved_root = (root.disabled, root.level)
    try:
        yield
    finally:
        for name, (disabled, level) in saved.items():
            logger = manager.loggerDict.get(name)
            if isinstance(logger, logging.Logger):
                logger.disabled = disabled
                logger.level = level
        root.disabled, root.level = saved_root


def _migration_ops(path: Path, func_name: str) -> list[tuple[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    result: list[tuple[str, str]] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and isinstance(child.func.value, ast.Name)
                    and child.func.value.id == "op"
                    and child.args
                    and isinstance(child.args[0], ast.Constant)
                    and isinstance(child.args[0].value, str)
                ):
                    result.append((child.func.attr, child.args[0].value))
    return result


def _tool(db, name, args=None, *, key="goal-key-1", user="user-1", now=NOW):
    return tools_service.execute_tool(
        db,
        user,
        name,
        args if args is not None else {},
        source_message_id="msg-goal-1",
        assistant_message_id=None,
        idempotency_key=key,
        now=now,
    )


def _create_goal_args(**overrides):
    args = {
        "title": "每周运动 3 次",
        "type": "metric",
        "description": "为了健康",
        "startOn": "2026-12-01",
        "targetOn": "2026-12-31",
        "recurrence": "weekly",
        "metric": _metric_config(),
    }
    args.update(overrides)
    return args


# ---------------------------------------------------------------------------
# 1. Model + migration
# ---------------------------------------------------------------------------


def test_goal_model_metadata_contract() -> None:
    table = Base.metadata.tables["user_goals"]
    assert Goal.__tablename__ == "user_goals"
    assert [column.name for column in table.columns] == [
        "id",
        "user_id",
        "title",
        "description",
        "goal_type",
        "status",
        "start_on",
        "target_on",
        "recurrence",
        "metric_config",
        "milestones",
        "version",
        "created_at",
        "updated_at",
    ]
    assert [column.name for column in table.primary_key.columns] == ["id"]
    assert isinstance(table.c.id.type, String) and table.c.id.type.length == 36
    assert isinstance(table.c.title.type, String) and table.c.title.type.length == 200
    assert table.c.title.nullable is False
    assert table.c.description.nullable is True
    assert table.c.goal_type.type.length == 16 and table.c.goal_type.nullable is False
    assert table.c.status.type.length == 16 and table.c.status.nullable is False
    assert table.c.status.default.arg == "active"
    assert isinstance(table.c.start_on.type, Date) and table.c.start_on.nullable is False
    assert isinstance(table.c.target_on.type, Date) and table.c.target_on.nullable is True
    assert table.c.recurrence.type.length == 16 and table.c.recurrence.default.arg == "none"
    assert isinstance(table.c.metric_config.type, JSON) and table.c.metric_config.nullable is True
    assert isinstance(table.c.milestones.type, JSON) and table.c.milestones.nullable is True
    assert table.c.version.nullable is False and table.c.version.default.arg == 1
    assert table.c.created_at.nullable is False and table.c.updated_at.nullable is False
    assert table.c.created_at.type.dialect_impl(mysql.dialect()).fsp == 3
    assert table.c.updated_at.type.dialect_impl(mysql.dialect()).fsp == 3

    assert {fk.target_fullname for fk in table.c.user_id.foreign_keys} == {"users.id"}
    assert next(iter(table.c.user_id.foreign_keys)).ondelete == "CASCADE"
    assert table.c.user_id.nullable is False
    assert table.c.user_id.type.length == 64

    constraint_names = {constraint.name for constraint in table.constraints}
    assert {
        "ck_user_goals_goal_type",
        "ck_user_goals_status",
        "ck_user_goals_recurrence",
        "ck_user_goals_version_positive",
    } <= constraint_names
    index_names = {index.name for index in table.indexes}
    assert "ix_user_goals_user_status" in index_names
    index = next(index for index in table.indexes if index.name == "ix_user_goals_user_status")
    assert [column.name for column in index.columns] == ["user_id", "status"]

    ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
    assert "DATETIME(3)" in ddl
    assert "JSON" in ddl
    assert "ON DELETE CASCADE" in ddl
    assert "goal_type VARCHAR(16) NOT NULL" in ddl
    assert "metric_config JSON" in ddl and "milestones JSON" in ddl

    # Imported and exported from app.models so Alembic metadata sees it.
    assert app_models.Goal is Goal
    assert "Goal" in app_models.__all__


def test_goal_migration_chain_ops_and_offline_sql() -> None:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["20261226_0007"]
    revision = script.get_revision("20261225_0006")
    assert revision is not None
    assert revision.down_revision == "20261224_0005"
    lineage = [
        rev.revision for rev in script.walk_revisions(base="base", head="20261226_0007")
    ]
    assert lineage[:4] == [
        "20261226_0007",
        "20261225_0006",
        "20261224_0005",
        "20261223_0004",
    ]

    # Only the new goals table (and its index) is created/dropped.
    assert _migration_ops(GOALS_MIGRATION_PATH, "upgrade") == [
        ("create_table", "user_goals"),
        ("create_index", "ix_user_goals_user_status"),
    ]
    assert _migration_ops(GOALS_MIGRATION_PATH, "downgrade") == [
        ("drop_index", "ix_user_goals_user_status"),
        ("drop_table", "user_goals"),
    ]

    buffer_up = io.StringIO()
    with _preserve_logger_state(), redirect_stdout(buffer_up):
        command.upgrade(config, "20261224_0005:20261225_0006", sql=True)
    sql_up = buffer_up.getvalue()
    assert "CREATE TABLE user_goals" in sql_up
    assert "ON DELETE CASCADE" in sql_up
    assert "DATETIME(3)" in sql_up
    assert "goal_type VARCHAR(16) NOT NULL" in sql_up
    assert "CREATE INDEX ix_user_goals_user_status ON user_goals" in sql_up
    assert "DROP TABLE" not in sql_up
    assert "ALTER TABLE" not in sql_up

    buffer_down = io.StringIO()
    with _preserve_logger_state(), redirect_stdout(buffer_down):
        command.downgrade(config, "20261225_0006:20261224_0005", sql=True)
    sql_down = buffer_down.getvalue()
    assert "DROP TABLE user_goals" in sql_down
    assert "ix_user_goals_user_status" in sql_down
    assert "CREATE TABLE" not in sql_down
    assert "ALTER TABLE" not in sql_down


# ---------------------------------------------------------------------------
# 2. Create / view contract / validation
# ---------------------------------------------------------------------------


def test_create_goal_defaults_and_view_shape(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            title="  每周运动 3 次  ",
            startOn=None,
            targetOn=None,
            description="  为了健康  ",
        )
        assert goal.user_id == "user-1"
        assert goal.status == "active"
        assert goal.version == 1
        assert goal.title == "每周运动 3 次"
        assert goal.description == "为了健康"
        # startOn defaults to the user's local today (2026-12-25 in Shanghai).
        assert goal.start_on == date(2026, 12, 25)
        assert goal.target_on is None
        assert goal.recurrence == "none"
        assert goal.metric_config == {
            "kind": "exercise",
            "aggregation": "count",
            "unit": "次",
            "comparator": "gte",
            "target": "3",
        }
        assert goal.milestones is None

        view = _view(db, goal)
        assert set(view) == {
            "id",
            "title",
            "description",
            "type",
            "status",
            "startOn",
            "targetOn",
            "recurrence",
            "metric",
            "milestones",
            "progress",
            "createdAt",
            "updatedAt",
            "version",
        }
        assert view["id"] == goal.id and len(view["id"]) == 36
        assert view["type"] == "metric" and "goalType" not in view
        assert view["startOn"] == "2026-12-25" and view["targetOn"] is None
        assert view["recurrence"] == "none" and view["status"] == "active"
        assert view["version"] == 1
        assert view["metric"] == {
            "kind": "exercise",
            "aggregation": "count",
            "unit": "次",
            "comparator": "gte",
            "target": "3",
        }
        assert view["milestones"] is None
        assert set(view["progress"]) == {
            "current",
            "target",
            "unit",
            "comparator",
            "achieved",
            "percent",
            "periodStart",
            "periodEnd",
        }
        # No records yet: count is "0"; the period runs from start_on to today.
        assert view["progress"] == {
            "current": "0",
            "target": "3",
            "unit": "次",
            "comparator": "gte",
            "achieved": False,
            "percent": 0,
            "periodStart": "2026-12-25",
            "periodEnd": "2026-12-25",
        }
        assert view["createdAt"].endswith("Z") and view["updatedAt"].endswith("Z")
        assert view["createdAt"] == view["updatedAt"]


def test_create_goal_validation_through_service_and_schema(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        base = {
            "title": "目标",
            "type": "metric",
            "metric": _metric_config(),
        }
        bad_payloads = [
            {**base, "title": "   "},
            {**base, "title": "x" * 201},
            {**base, "description": "x" * 2001},
            {**base, "type": "unknown"},
            {**base, "metric": None},
            {**base, "metric": {**_metric_config(), "aggregation": "max"}},
            {**base, "metric": {**_metric_config(), "comparator": "eq"}},
            {**base, "metric": {**_metric_config(), "target": "-1"}},
            {**base, "metric": {**_metric_config(), "target": 3}},
            {**base, "metric": {**_metric_config(), "target": "1.1234567"}},
            {**base, "metric": {**_metric_config(), "kind": "Bad Kind"}},
            {**base, "metric": {**_metric_config(), "unit": ""}},
            {**base, "metric": {**_metric_config(), "unit": "x" * 33}},
            {**base, "type": "milestones", "metric": None},
            {**base, "type": "milestones", "metric": None, "milestones": []},
            {**base, "type": "milestones", "metric": None, "milestones": [{"title": "  "}]},
            {
                **base,
                "type": "milestones",
                "metric": None,
                "milestones": [{"title": "x" * 201}],
            },
            {
                **base,
                "type": "milestones",
                "metric": None,
                "milestones": [{"title": f"m{i}"} for i in range(51)],
            },
            {
                **base,
                "type": "milestones",
                "metric": None,
                "milestones": [{"title": "a"}, {"title": "b"}],
                "recurrence": "weekly",
            },
            {**base, "type": "open", "metric": None, "recurrence": "monthly"},
            {**base, "type": "open", "metric": _metric_config()},
            {**base, "type": "open", "metric": None, "milestones": [{"title": "a"}]},
            {**base, "startOn": "2026-12-10", "targetOn": "2026-12-09"},
            {**base, "startOn": "not-a-date"},
            {**base, "startOn": "2026-12-10T00:00:00"},
            {**base, "metric": {**_metric_config(), "kind": "exercise"}, "milestones": [{"title": "a"}]},
            {**base, "extra": 1},
        ]
        for payload in bad_payloads:
            with pytest.raises(ValidationError):
                GoalCreate.model_validate(payload)
        assert _count(db, Goal) == 0

        # Same rules through the service for the kind-existence check.
        with pytest.raises(APIError) as exc_info:
            _create(
                db,
                metric=_metric_config(
                    kind="reading", aggregation="sum", unit="页", target="10"
                ),
            )
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "VALIDATION_ERROR"
        assert "metric.kind" in exc_info.value.fields
        assert _count(db, Goal) == 0


def test_metric_kind_validation_count_any_kind_but_sum_average_need_primary(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # count works for any legal kind, even unknown ones or reflection.
        for kind in ("reading", "reflection", "exercise"):
            goal = _create(
                db,
                title=f"count {kind}",
                metric=_metric_config(kind=kind, aggregation="count", unit="条"),
            )
            assert _view(db, goal)["progress"]["current"] == "0"
        # sum/average need a catalog entry with a primary value config.
        for aggregation in ("sum", "average"):
            for kind in ("reading", "reflection"):
                with pytest.raises(APIError) as exc_info:
                    _create(
                        db,
                        metric=_metric_config(
                            kind=kind, aggregation=aggregation, unit="x", target="1"
                        ),
                    )
                assert exc_info.value.status_code == 400
                assert exc_info.value.code == "VALIDATION_ERROR"
                assert "metric.kind" in exc_info.value.fields
        # exercise/expense/sleep all have primary configs.
        for kind, unit in (("exercise", "分钟"), ("expense", "元"), ("sleep", "小时")):
            goal = _create(
                db,
                title=f"{kind} sum",
                metric=_metric_config(
                    kind=kind, aggregation="sum", unit=unit, target="1"
                ),
            )
            assert _view(db, goal)["progress"]["current"] == "0"
        assert _count(db, Goal) == 6


# ---------------------------------------------------------------------------
# 3. Progress: periods, aggregations, comparators
# ---------------------------------------------------------------------------


def test_metric_count_weekly_uses_current_natural_week_active_records_only(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            recurrence="weekly",
            metric=_metric_config(aggregation="count", target="3"),
        )
        _add_record(db, "2026-12-20")  # previous Sunday: outside
        _add_record(db, "2026-12-21")  # Monday: inside
        _add_record(db, "2026-12-22")  # inside
        _add_record(db, "2026-12-27")  # Sunday: inside
        _add_record(db, "2026-12-28")  # next Monday: outside
        _add_record(db, "2026-12-22", kind="expense", value="10", unit="CNY")
        _add_record(db, "2026-12-22", user_id="user-2")
        voided = _add_record(db, "2026-12-23")
        records_service.void_record(db, "user-1", voided.id)

        progress = _view(db, goal)["progress"]
        assert progress == {
            "current": "3",
            "target": "3",
            "unit": "次",
            "comparator": "gte",
            "achieved": True,
            "percent": 100,
            "periodStart": "2026-12-21",
            "periodEnd": "2026-12-27",
        }

        # One fewer active record -> not achieved, 2/3 = 66.67 -> 67.
        records_service.void_record(db, "user-1", _add_record(db, "2026-12-27").id)
        progress = _view(db, goal)["progress"]
        assert progress["current"] == "3"  # the newly voided one was never counted
        _add_record(db, "2026-12-27")  # re-add a fourth in-week record
        assert _view(db, goal)["progress"]["current"] == "4"
        assert _view(db, goal)["progress"]["percent"] == 100


def test_metric_count_monthly_period(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        monthly = _create(
            db,
            title="本月运动 2 次",
            recurrence="monthly",
            metric=_metric_config(aggregation="count", target="2"),
        )
        _add_record(db, "2026-11-30")
        _add_record(db, "2026-12-01")
        _add_record(db, "2026-12-31")
        _add_record(db, "2027-01-01")
        progress = _view(db, monthly)["progress"]
        assert progress["current"] == "2"
        assert progress["achieved"] is True and progress["percent"] == 100
        assert progress["periodStart"] == "2026-12-01"
        assert progress["periodEnd"] == "2026-12-31"


def test_metric_count_none_period_with_target_on(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        bounded = _create(
            db,
            title="活动期间 2 次",
            recurrence="none",
            startOn="2026-12-10",
            targetOn="2026-12-20",
            metric=_metric_config(aggregation="count", target="2"),
        )
        _add_record(db, "2026-12-09")
        _add_record(db, "2026-12-10")
        _add_record(db, "2026-12-20")
        _add_record(db, "2026-12-21")
        progress = _view(db, bounded)["progress"]
        assert progress["current"] == "2"
        assert progress["periodStart"] == "2026-12-10"
        assert progress["periodEnd"] == "2026-12-20"
        assert progress["achieved"] is True


def test_metric_count_none_period_without_target_runs_to_today(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # No targetOn: the window runs from start_on through today (12-25).
        open_ended = _create(
            db,
            title="从 12-10 起 5 次",
            recurrence="none",
            startOn="2026-12-10",
            targetOn=None,
            metric=_metric_config(aggregation="count", target="5"),
        )
        _add_record(db, "2026-12-09")
        _add_record(db, "2026-12-10")
        _add_record(db, "2026-12-25")
        _add_record(db, "2026-12-26")  # future day: outside [start, today]
        progress = _view(db, open_ended)["progress"]
        assert progress["current"] == "2"
        assert progress["periodStart"] == "2026-12-10"
        assert progress["periodEnd"] == "2026-12-25"
        assert progress["achieved"] is False
        assert progress["percent"] == 40


def test_metric_periods_cross_month_and_year_boundaries(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # 2027-01-01 10:00 Asia/Shanghai: Friday of the week 2026-12-28..2027-01-03.
        new_year = datetime(2027, 1, 1, 2, 0, 0)
        weekly = _create(
            db,
            title="跨年周",
            recurrence="weekly",
            metric=_metric_config(target="2"),
            now=new_year,
        )
        _add_record(db, "2026-12-27")  # previous Sunday: outside
        _add_record(db, "2026-12-28")  # Monday: inside
        _add_record(db, "2027-01-03")  # Sunday: inside
        _add_record(db, "2027-01-04")  # next Monday: outside
        progress = _view(db, weekly, now=new_year)["progress"]
        assert (progress["periodStart"], progress["periodEnd"]) == (
            "2026-12-28",
            "2027-01-03",
        )
        assert progress["current"] == "2" and progress["achieved"] is True

        monthly = _create(
            db,
            title="一月",
            recurrence="monthly",
            metric=_metric_config(target="2"),
            now=new_year,
        )
        progress = _view(db, monthly, now=new_year)["progress"]
        assert (progress["periodStart"], progress["periodEnd"]) == (
            "2027-01-01",
            "2027-01-31",
        )
        # The two January records are the ones counted above.
        assert progress["current"] == "2"


def test_progress_uses_user_timezone_local_today(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # 2026-12-25 12:00 UTC: Kiritimati (UTC+14) is already 12-26, Honolulu
        # (UTC-10) is still 12-25 02:00.
        now = datetime(2026, 12, 25, 12, 0, 0)
        goal = _create(
            db,
            title="按本地日期",
            recurrence="none",
            startOn="2026-12-20",
            targetOn=None,
            metric=_metric_config(aggregation="count", target="5"),
            now=now,
        )
        _add_record(db, "2026-12-25")
        _add_record(db, "2026-12-26")

        set_user_timezone(db, "user-1", "Pacific/Kiritimati")
        progress = _view(db, goal, now=now)["progress"]
        assert progress["periodEnd"] == "2026-12-26"
        assert progress["current"] == "2"

        set_user_timezone(db, "user-1", "Pacific/Honolulu")
        progress = _view(db, goal, now=now)["progress"]
        assert progress["periodEnd"] == "2026-12-25"
        assert progress["current"] == "1"

        # The weekly window follows the local Monday..Sunday too.
        weekly = _create(
            db,
            title="本周",
            recurrence="weekly",
            metric=_metric_config(aggregation="count", target="5"),
            now=now,
        )
        # Both 12-25 and 12-26 fall in the current Monday..Sunday week, so the
        # weekly window itself is identical in both zones.
        progress = _view(db, weekly, now=now)["progress"]
        assert (progress["periodStart"], progress["periodEnd"]) == (
            "2026-12-21",
            "2026-12-27",
        )
        assert progress["current"] == "2"


def test_metric_sum_uses_decimal_primary_values_only(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            title="本月支出不超过 20 元",
            recurrence="none",
            startOn="2026-12-01",
            targetOn="2026-12-31",
            metric=_metric_config(
                kind="expense",
                aggregation="sum",
                unit="元",
                comparator="gte",
                target="10.40",
            ),
        )
        _add_record(db, "2026-12-01", kind="expense", value="0.1", unit="CNY")
        _add_record(db, "2026-12-02", kind="expense", value="0.2", unit="CNY")
        _add_record(db, "2026-12-03", kind="expense", value="10.1", unit="CNY")
        # Another kind and another user never contribute.
        _add_record(db, "2026-12-03", kind="sleep", value="8", unit="hour")
        _add_record(db, "2026-12-03", kind="expense", value="100", unit="CNY", user_id="user-2")
        progress = _view(db, goal)["progress"]
        # Decimal exact: 0.1 + 0.2 + 10.1 == 10.4 (no float artifacts).
        assert progress["current"] == "10.4"
        assert progress["target"] == "10.4"  # canonical string, no trailing zero
        assert progress["unit"] == "元"
        assert progress["achieved"] is True
        assert progress["percent"] == 100

        # A record without primary value is ignored for sum.
        _add_record(db, "2026-12-04", kind="expense", value=None, unit=None)
        assert _view(db, goal)["progress"]["current"] == "10.4"


def test_metric_average_counts_only_records_with_primary_value(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            title="平均运动 37.5 分钟",
            recurrence="none",
            startOn="2026-12-01",
            targetOn="2026-12-31",
            metric=_metric_config(
                kind="exercise",
                aggregation="average",
                unit="分钟",
                target="37.5",
            ),
        )
        _add_record(db, "2026-12-01", value="30", unit="minute")
        _add_record(db, "2026-12-02", value="45", unit="minute")
        _add_record(db, "2026-12-03", value=None, unit=None)
        _add_record(db, "2026-12-04", value="60", unit="minute", user_id="user-2")
        progress = _view(db, goal)["progress"]
        assert progress["current"] == "37.5"
        assert progress["target"] == "37.5"
        assert progress["achieved"] is True
        assert progress["percent"] == 100

        # 10, 10, 11 -> 10.333333... rounded half-up to 6 decimals.
        other = _create(
            db,
            title="平均",
            recurrence="none",
            startOn="2026-12-05",
            targetOn="2026-12-31",
            metric=_metric_config(
                kind="exercise", aggregation="average", unit="分钟", target="100"
            ),
        )
        _add_record(db, "2026-12-05", value="10", unit="minute")
        _add_record(db, "2026-12-06", value="10", unit="minute")
        _add_record(db, "2026-12-07", value="11", unit="minute")
        progress = _view(db, other)["progress"]
        assert progress["current"] == "10.333333"
        assert progress["percent"] == 10


def test_metric_no_data_and_zero_targets(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # gte target 0 with no data: achieved, 100%.
        gte_zero = _create(
            db, title="至少 0", metric=_metric_config(target="0")
        )
        progress = _view(db, gte_zero)["progress"]
        assert progress["current"] == "0" and progress["target"] == "0"
        assert progress["achieved"] is True and progress["percent"] == 100

        # lte target 0 with no data: achieved, 100%.
        lte_zero = _create(
            db,
            title="不超过 0",
            metric=_metric_config(comparator="lte", target="0"),
        )
        progress = _view(db, lte_zero)["progress"]
        assert progress["achieved"] is True and progress["percent"] == 100

        # lte target 0 with data > 0: not achieved, percent 0.
        _add_record(db, "2026-12-22")
        progress = _view(db, lte_zero)["progress"]
        assert progress["current"] == "1"
        assert progress["achieved"] is False and progress["percent"] == 0

        # gte target 0 with data: still achieved, 100%.
        progress = _view(db, gte_zero)["progress"]
        assert progress["current"] == "1"
        assert progress["achieved"] is True and progress["percent"] == 100

        # sum/average without any data stay "0" (never an error).
        sum_goal = _create(
            db,
            title="sum no data",
            metric=_metric_config(
                kind="expense", aggregation="sum", unit="元", target="100"
            ),
        )
        assert _view(db, sum_goal)["progress"]["current"] == "0"
        avg_goal = _create(
            db,
            title="avg no data",
            metric=_metric_config(
                kind="sleep", aggregation="average", unit="小时", target="8"
            ),
        )
        assert _view(db, avg_goal)["progress"]["current"] == "0"
        assert _view(db, avg_goal)["progress"]["achieved"] is False
        assert _view(db, avg_goal)["progress"]["percent"] == 0


def test_metric_percent_rounding_caps_and_comparators(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # 2 of 3 -> 66.67% -> 67; gte not yet achieved.
        two_of_three = _create(db, title="3 次", metric=_metric_config(target="3"))
        _add_record(db, "2026-12-22")
        _add_record(db, "2026-12-23")
        progress = _view(db, two_of_three)["progress"]
        assert progress["current"] == "2" and progress["achieved"] is False
        assert progress["percent"] == 67

        # 1 of 8 -> 12.5% -> 13 (ROUND_HALF_UP).
        one_of_eight = _create(db, title="8 次", metric=_metric_config(target="8"))
        assert _view(db, one_of_eight)["progress"]["percent"] == 25
        _add_record(db, "2026-12-24")  # now 3 records for both goals
        # 3/8 = 37.5 -> 38; 3/3 = 100.
        assert _view(db, one_of_eight)["progress"]["percent"] == 38
        assert _view(db, two_of_three)["progress"]["percent"] == 100
        assert _view(db, two_of_three)["progress"]["achieved"] is True

        # lte: 3 of target 3 achieved; one more record (4) -> still 100% capped
        # but no longer achieved.
        lte_three = _create(
            db,
            title="不超过 3 次",
            metric=_metric_config(comparator="lte", target="3"),
        )
        progress = _view(db, lte_three)["progress"]
        assert progress["current"] == "3" and progress["achieved"] is True
        assert progress["percent"] == 100
        _add_record(db, "2026-12-25")  # 4 records
        progress = _view(db, lte_three)["progress"]
        assert progress["current"] == "4"
        assert progress["achieved"] is False and progress["percent"] == 100

        # Negative current clamps percent at 0 for gte.  Use sleep so the earlier
        # exercise records in this test do not contribute to the sum.
        negative = _create(
            db,
            title="负数",
            metric=_metric_config(
                kind="sleep",
                aggregation="sum",
                unit="小时",
                comparator="gte",
                target="10",
            ),
        )
        _add_record(db, "2026-12-01", kind="sleep", value="-20", unit="hour")
        progress = _view(db, negative)["progress"]
        assert progress["current"] == "-20"
        assert progress["achieved"] is False and progress["percent"] == 0


def test_metric_percent_rounds_half_up_for_small_ratios(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(db, title="200 次", metric=_metric_config(target="200"))
        _add_record(db, "2026-12-22")  # 1/200 = 0.5% -> 1
        progress = _view(db, goal)["progress"]
        assert progress["current"] == "1"
        assert progress["percent"] == 1

        eight = _create(db, title="8 次", metric=_metric_config(target="8"))
        assert _view(db, eight)["progress"]["percent"] == 13  # 12.5 -> 13


# ---------------------------------------------------------------------------
# 3b. v1.1 unit conversion (sum/average) + compatibility validation
# ---------------------------------------------------------------------------


def test_metric_sum_and_average_convert_mixed_record_units(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-01", kind="exercise", value="1", unit="hour")
        _add_record(db, "2026-12-02", kind="exercise", value="30", unit="minute")
        _add_record(db, "2026-12-03", kind="exercise", value="45", unit="minute")
        _add_record(db, "2026-12-04", kind="exercise", value="0.5", unit="hour")
        # A value-less record is skipped for sum/average (but still counted).
        _add_record(db, "2026-12-06", kind="exercise", value=None, unit=None)

        def make(aggregation: str, unit: str, target: str = "100"):
            return _create(
                db,
                title=f"{aggregation} {unit}",
                startOn="2026-12-01",
                targetOn="2026-12-31",
                metric=_metric_config(
                    kind="exercise", aggregation=aggregation, unit=unit, target=target
                ),
            )

        # hour -> minute forward conversion from stats_config.unitConversions.
        sum_minutes = _view(db, make("sum", "minute"))["progress"]
        assert sum_minutes["current"] == "165"  # 60 + 30 + 45 + 30
        assert sum_minutes["unit"] == "minute"
        avg_minutes = _view(db, make("average", "minute"))["progress"]
        assert avg_minutes["current"] == "41.25"  # 165 / 4 converted records

        # minute -> hour uses the reverse of the same conversion (divide 60).
        sum_hours = _view(db, make("sum", "hour"))["progress"]
        assert sum_hours["current"] == "2.75"  # 1 + 0.5 + 0.75 + 0.5
        assert sum_hours["unit"] == "hour"
        avg_hours = _view(db, make("average", "hour"))["progress"]
        assert avg_hours["current"] == "0.6875"  # 2.75 / 4

        # Chinese display labels are accepted as unit aliases and kept verbatim
        # in progress.unit; the same forward conversion applies.
        label_goal = _create(
            db,
            title="中文单位",
            startOn="2026-12-01",
            targetOn="2026-12-31",
            metric=_metric_config(
                kind="exercise", aggregation="sum", unit="分钟", target="200"
            ),
        )
        progress = _view(db, label_goal)["progress"]
        assert progress["current"] == "165"
        assert progress["unit"] == "分钟"  # display keeps metric.unit as submitted

        # Custom kind: km->meter configured forward, meter->km reverse; a record
        # in an unrelated unit (kg) cannot be converted and is skipped in both
        # sum and average instead of being added at face value.
        db.add(
            RecordKind(
                code="distance",
                name="距离",
                schema_config={
                    "primary": {
                        "key": "length",
                        "label": "距离",
                        "unit": "km",
                        "unitOptions": ["km", "meter", "kg"],
                    },
                    "metrics": [],
                },
                stats_config={
                    "defaultMetric": "primary",
                    "defaultAggregation": "sum",
                    "unitConversions": {"km": {"to": "meter", "factor": 1000}},
                },
                is_builtin=False,
                version=1,
            )
        )
        db.commit()
        _add_record(db, "2026-12-07", kind="distance", value="5", unit="km")
        _add_record(db, "2026-12-08", kind="distance", value="3000", unit="meter")
        _add_record(db, "2026-12-09", kind="distance", value="7", unit="kg")

        def distance_goal(aggregation: str, start: str, end: str):
            return _create(
                db,
                title=f"distance {aggregation}",
                startOn=start,
                targetOn=end,
                metric=_metric_config(
                    kind="distance", aggregation=aggregation, unit="km", target="10"
                ),
            )

        sum_km = _view(db, distance_goal("sum", "2026-12-07", "2026-12-09"))["progress"]
        assert sum_km["current"] == "8"  # 5 km + 3000m/1000; kg record skipped
        assert sum_km["unit"] == "km"
        avg_km = _view(db, distance_goal("average", "2026-12-07", "2026-12-09"))[
            "progress"
        ]
        assert avg_km["current"] == "4"  # 8 / 2 converted records (not / 3)

        # A goal window containing only the unconvertible record gives "0".
        only_bad = distance_goal("sum", "2026-12-09", "2026-12-09")
        progress = _view(db, only_bad)["progress"]
        assert progress["current"] == "0"
        assert progress["achieved"] is False and progress["percent"] == 0


def test_metric_unit_conversion_decimal_precision_and_sleep_fallback(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # The builtin sleep kind offers hour/minute in unitOptions but ships an
        # empty unitConversions map: the service-level hour/minute fallback
        # still converts both directions.
        _add_record(db, "2026-12-01", kind="sleep", value="0.07", unit="hour")
        _add_record(db, "2026-12-02", kind="sleep", value="0.14", unit="hour")
        _add_record(db, "2026-12-03", kind="sleep", value="30", unit="minute")

        def sleep_goal(aggregation: str, unit: str, target: str = "10"):
            return _create(
                db,
                title=f"sleep {aggregation} {unit}",
                startOn="2026-12-01",
                targetOn="2026-12-31",
                metric=_metric_config(
                    kind="sleep", aggregation=aggregation, unit=unit, target=target
                ),
            )

        # 0.07h=4.2min, 0.14h=8.4min, 30min -> 42.6 exactly (no float drift).
        sum_minutes = _view(db, sleep_goal("sum", "minute", "100"))["progress"]
        assert sum_minutes["current"] == "42.6"
        # Reverse: 30min -> 0.5h; 0.07 + 0.14 + 0.5 = 0.71.
        sum_hours = _view(db, sleep_goal("sum", "hour"))["progress"]
        assert sum_hours["current"] == "0.71"
        # 0.71 / 3 = 0.236666... -> 6dp ROUND_HALF_UP -> 0.236667.
        avg_hours = _view(db, sleep_goal("average", "hour"))["progress"]
        assert avg_hours["current"] == "0.236667"
        # Chinese alias + fallback together.
        label_minutes = _view(db, sleep_goal("sum", "分钟", "100"))["progress"]
        assert label_minutes["current"] == "42.6"
        assert label_minutes["unit"] == "分钟"

        # A fractional factor stays Decimal too: 0.1*1.5 + 0.2*1.5 = 0.45.
        kind = db.get(RecordKind, "exercise")
        assert kind is not None
        kind.stats_config = {
            **(kind.stats_config or {}),
            "unitConversions": {"hour": {"to": "minute", "factor": "1.5"}},
        }
        db.commit()
        _add_record(db, "2026-12-01", kind="exercise", value="0.1", unit="hour")
        _add_record(db, "2026-12-02", kind="exercise", value="0.2", unit="hour")
        fractional = _create(
            db,
            title="小数换算因子",
            startOn="2026-12-01",
            targetOn="2026-12-31",
            metric=_metric_config(
                kind="exercise", aggregation="sum", unit="minute", target="10"
            ),
        )
        assert _view(db, fractional)["progress"]["current"] == "0.45"


def test_metric_unit_validation_accepts_compatible_units_and_rejects_others(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # Compatible units (code or Chinese label) and any count unit are accepted.
        accepted = [
            ("exercise", "sum", "minute"),
            ("exercise", "average", "小时"),
            ("exercise", "sum", "hour"),
            ("expense", "sum", "CNY"),
            ("expense", "sum", "元"),
            ("sleep", "sum", "minute"),
            ("sleep", "average", "hour"),
            ("sleep", "sum", "分钟"),
            ("exercise", "count", "kg"),  # count ignores units entirely
            ("exercise", "count", "次"),
        ]
        for index, (kind, aggregation, unit) in enumerate(accepted):
            goal = _create(
                db,
                title=f"ok {index}",
                metric=_metric_config(
                    kind=kind, aggregation=aggregation, unit=unit, target="10"
                ),
            )
            assert _view(db, goal)["metric"]["unit"] == unit

        before = _count(db, Goal)
        for kind, aggregation, unit in (
            ("exercise", "sum", "kg"),
            ("exercise", "average", "次"),
            ("exercise", "sum", "CNY"),
            ("expense", "sum", "minute"),
            ("sleep", "average", "kg"),
            ("sleep", "sum", "小时半"),
        ):
            with pytest.raises(APIError) as exc_info:
                _create(
                    db,
                    title=f"bad {kind} {unit}",
                    metric=_metric_config(
                        kind=kind, aggregation=aggregation, unit=unit, target="10"
                    ),
                )
            assert exc_info.value.status_code == 400
            assert exc_info.value.code == "VALIDATION_ERROR"
            assert "metric.unit" in exc_info.value.fields
            assert "metric.kind" not in exc_info.value.fields
        assert _count(db, Goal) == before

        # PATCH validates the replacement metric the same way and leaves the
        # stored goal untouched when it fails.
        base = _create(
            db,
            title="可更新",
            metric=_metric_config(
                kind="exercise", aggregation="sum", unit="minute", target="100"
            ),
        )
        with pytest.raises(APIError) as exc_info:
            _patch(
                db,
                base,
                expectedVersion=1,
                metric=_metric_config(
                    kind="exercise", aggregation="sum", unit="kg", target="100"
                ),
            )
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "VALIDATION_ERROR"
        assert "metric.unit" in exc_info.value.fields
        db.refresh(base)
        assert base.version == 1
        assert base.metric_config["unit"] == "minute"
        updated = _patch(
            db,
            base,
            expectedVersion=1,
            metric=_metric_config(
                kind="exercise", aggregation="average", unit="hour", target="2"
            ),
        )
        assert updated.version == 2
        assert _view(db, updated)["metric"]["unit"] == "hour"


def test_metric_count_ignores_primary_units_and_conversion(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        _add_record(db, "2026-12-01", kind="exercise", value="1", unit="hour")
        _add_record(db, "2026-12-02", kind="exercise", value="30", unit="minute")
        _add_record(db, "2026-12-03", kind="exercise", value=None, unit=None)
        goal = _create(
            db,
            title="混合单位计数",
            startOn="2026-12-01",
            targetOn="2026-12-31",
            metric=_metric_config(
                kind="exercise", aggregation="count", unit="次", target="3"
            ),
        )
        progress = _view(db, goal)["progress"]
        assert progress["current"] == "3"
        assert progress["unit"] == "次"
        assert progress["achieved"] is True and progress["percent"] == 100
        # count works even when metric.unit is not a kind primary unit.
        odd = _create(
            db,
            title="任意计数单位",
            startOn="2026-12-01",
            targetOn="2026-12-31",
            metric=_metric_config(
                kind="exercise", aggregation="count", unit="kg", target="3"
            ),
        )
        assert _view(db, odd)["progress"]["current"] == "3"


# ---------------------------------------------------------------------------
# 4. Milestones / open
# ---------------------------------------------------------------------------


def test_milestones_progress_and_patch_preserves_ids(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        fixed_id = str(uuid4())
        goal = _create(
            db,
            title="跑步习惯",
            type="milestones",
            milestones=[
                {"id": fixed_id, "title": "每周运动 3 次", "done": False},
                {"title": "连续 4 周", "done": True},
                {"title": "跑 10 公里"},
            ],
        )
        assert goal.goal_type == "milestones"
        assert goal.recurrence == "none"
        assert goal.metric_config is None
        view = _view(db, goal)
        assert view["type"] == "milestones" and view["metric"] is None
        items = view["milestones"]
        assert len(items) == 3
        assert items[0]["id"] == fixed_id
        for item in items[1:]:
            assert str(UUID(item["id"])) == item["id"]
        assert [item["done"] for item in items] == [False, True, False]
        assert [item["title"] for item in items] == ["每周运动 3 次", "连续 4 周", "跑 10 公里"]
        progress = view["progress"]
        assert progress == {
            "current": "1",
            "target": "3",
            "unit": "项",
            "comparator": "gte",
            "achieved": False,
            "percent": 33,
            "periodStart": None,
            "periodEnd": None,
        }

        # PATCH replaces the whole array and preserves provided ids.
        all_done = [
            {**item, "done": True} for item in items
        ]
        updated = _patch(db, goal, expectedVersion=1, milestones=all_done)
        assert updated.version == 2
        view = _view(db, updated)
        assert [item["id"] for item in view["milestones"]] == [item["id"] for item in items]
        assert view["progress"]["current"] == "3"
        assert view["progress"]["target"] == "3"
        assert view["progress"]["achieved"] is True
        assert view["progress"]["percent"] == 100

        # Replace with two items: one existing id kept, one new id generated.
        replacement = [
            {"id": fixed_id, "title": "每周运动 3 次", "done": True},
            {"title": "跑一场半马"},
        ]
        updated = _patch(db, goal, expectedVersion=2, milestones=replacement)
        view = _view(db, updated)
        assert len(view["milestones"]) == 2
        assert view["milestones"][0]["id"] == fixed_id
        new_id = view["milestones"][1]["id"]
        assert new_id not in {item["id"] for item in items}
        assert str(UUID(new_id)) == new_id
        assert view["progress"]["current"] == "1" and view["progress"]["target"] == "2"
        assert view["progress"]["percent"] == 50 and view["progress"]["achieved"] is False


def test_milestones_validation_and_non_milestone_goals(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            title="习惯",
            type="milestones",
            milestones=[{"title": "a"}, {"title": "b"}],
        )
        # Duplicate ids and empty arrays are rejected at the schema layer.
        duplicate_id = str(uuid4())
        for bad in (
            {
                "milestones": [
                    {"title": "a", "id": duplicate_id},
                    {"title": "b", "id": duplicate_id},
                ]
            },
            {"milestones": []},
        ):
            with pytest.raises(ValidationError):
                GoalUpdate.model_validate(bad)
        # An explicit null array is rejected by the service for a milestones goal.
        with pytest.raises(APIError) as exc_info:
            _patch(db, goal, milestones=None)
        assert exc_info.value.code == "VALIDATION_ERROR"
        with pytest.raises(ValidationError):
            GoalCreate.model_validate(
                {
                    "title": "x",
                    "type": "milestones",
                    "milestones": [{"title": "a", "id": "not-a-uuid"}],
                }
            )
        with pytest.raises(ValidationError):
            GoalCreate.model_validate(
                {
                    "title": "x",
                    "type": "milestones",
                    "milestones": [{"title": "a", "done": "yes"}],
                }
            )

        # metric/open goals cannot receive milestones; milestones goal can't get metric.
        metric_goal = _create(db)
        with pytest.raises(APIError) as exc_info:
            _patch(db, metric_goal, milestones=[{"title": "a"}])
        assert exc_info.value.code == "VALIDATION_ERROR"
        with pytest.raises(APIError):
            _patch(db, metric_goal, recurrence="weekly", metric=None)
        with pytest.raises(APIError) as exc_info:
            _patch(db, goal, metric=_metric_config())
        assert exc_info.value.code == "VALIDATION_ERROR"
        with pytest.raises(APIError):
            _patch(db, goal, recurrence="weekly")


def test_open_goal_has_no_fake_progress(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            title="保持好心情",
            type="open",
            description="多休息，多陪伴家人",
            startOn="2026-12-01",
            targetOn=None,
        )
        assert goal.goal_type == "open"
        assert goal.metric_config is None and goal.milestones is None
        view = _view(db, goal)
        assert view["type"] == "open"
        assert view["metric"] is None and view["milestones"] is None
        assert view["progress"] == {
            "current": None,
            "target": None,
            "unit": None,
            "comparator": None,
            "achieved": None,
            "percent": None,
            "periodStart": None,
            "periodEnd": None,
        }
        # Progress stays null even when records exist.
        _add_record(db, "2026-12-22")
        assert _view(db, goal)["progress"]["current"] is None

        updated = _patch(db, goal, status="achieved", description=None)
        assert updated.status == "achieved" and updated.description is None
        assert _view(db, updated)["progress"]["current"] is None
        with pytest.raises(APIError) as exc_info:
            _patch(db, goal, metric=_metric_config())
        assert exc_info.value.code == "VALIDATION_ERROR"
        with pytest.raises(APIError) as exc_info:
            _patch(db, goal, milestones=[{"title": "a"}])
        assert exc_info.value.code == "VALIDATION_ERROR"
        with pytest.raises(APIError):
            _patch(db, goal, recurrence="monthly")


# ---------------------------------------------------------------------------
# 5. REST API: auth, CRUD, versioning, isolation, ordering
# ---------------------------------------------------------------------------


def _api_create(client, *, user="user-1", **overrides):
    payload = {
        "title": "每周运动 3 次",
        "type": "metric",
        "startOn": "2026-12-01",
        "targetOn": "2026-12-31",
        "metric": _metric_config(),
    }
    payload.update(overrides)
    return client.post("/api/v1/goals", json=payload, headers=auth_headers(user))


def test_goals_api_requires_auth(client) -> None:
    for method, path, kwargs in (
        ("get", "/api/v1/goals", {}),
        ("get", "/api/v1/goals?status=active", {}),
        ("post", "/api/v1/goals", {"json": _create_goal_args()}),
        ("patch", "/api/v1/goals/some-goal", {"json": {"title": "x"}}),
    ):
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 401, (method, path)
        error = response.json()["error"]
        assert error["code"] == "UNAUTHORIZED"
        assert set(error) == {"code", "message", "fields"}
    invalid = client.get(
        "/api/v1/goals", headers={"Authorization": "Bearer not-a-valid-token"}
    )
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "UNAUTHORIZED"


def test_goals_api_create_list_patch_and_user_isolation(client, database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)

    created = _api_create(client)
    assert created.status_code == 201, created.text
    body = created.json()
    assert set(body) == {"data"} and set(body["data"]) == {"goal"}
    goal = body["data"]["goal"]
    assert set(goal) == {
        "id",
        "title",
        "description",
        "type",
        "status",
        "startOn",
        "targetOn",
        "recurrence",
        "metric",
        "milestones",
        "progress",
        "createdAt",
        "updatedAt",
        "version",
    }
    assert goal["title"] == "每周运动 3 次"
    assert goal["type"] == "metric" and goal["status"] == "active"
    assert goal["startOn"] == "2026-12-01" and goal["targetOn"] == "2026-12-31"
    assert goal["recurrence"] == "none" and goal["version"] == 1
    assert goal["progress"]["current"] == "0"
    assert goal["progress"]["periodStart"] == "2026-12-01"
    assert goal["progress"]["periodEnd"] == "2026-12-31"
    goal_id = goal["id"]

    # Another user's goal is invisible.
    other = _api_create(client, user="user-2", title="别人的目标")
    assert other.status_code == 201
    other_id = other.json()["data"]["goal"]["id"]

    listed = client.get("/api/v1/goals", headers=auth_headers())
    assert listed.status_code == 200
    assert set(listed.json()) == {"data"} and set(listed.json()["data"]) == {"goals"}
    assert [item["id"] for item in listed.json()["data"]["goals"]] == [goal_id]

    other_list = client.get("/api/v1/goals", headers=auth_headers("user-2"))
    assert [item["id"] for item in other_list.json()["data"]["goals"]] == [other_id]

    # PATCH own goal: version increments, view reflects changes.
    patched = client.patch(
        f"/api/v1/goals/{goal_id}",
        json={
            "expectedVersion": 1,
            "title": "每周运动 4 次",
            "description": "循序渐进",
            "status": "paused",
            "targetOn": "2027-01-31",
            "metric": _metric_config(target="4"),
        },
        headers=auth_headers(),
    )
    assert patched.status_code == 200, patched.text
    updated = patched.json()["data"]["goal"]
    assert updated["id"] == goal_id
    assert updated["title"] == "每周运动 4 次"
    assert updated["description"] == "循序渐进"
    assert updated["status"] == "paused"
    assert updated["targetOn"] == "2027-01-31"
    assert updated["metric"]["target"] == "4"
    assert updated["version"] == 2
    assert updated["progress"]["target"] == "4"

    # Without expectedVersion the patch still applies and bumps the version.
    patched_again = client.patch(
        f"/api/v1/goals/{goal_id}",
        json={"description": None},
        headers=auth_headers(),
    )
    assert patched_again.status_code == 200
    assert patched_again.json()["data"]["goal"]["description"] is None
    assert patched_again.json()["data"]["goal"]["version"] == 3

    # Foreign / missing goals are uniformly 404 GOAL_NOT_FOUND.
    for uid, target in (("user-1", other_id), ("user-1", "missing-goal"), ("user-2", goal_id)):
        response = client.patch(
            f"/api/v1/goals/{target}",
            json={"title": "越权"},
            headers=auth_headers(uid),
        )
        assert response.status_code == 404, (uid, target)
        error = response.json()["error"]
        assert error["code"] == "GOAL_NOT_FOUND"
        assert set(error) == {"code", "message", "fields"}
        assert "title" not in error["fields"]

    with factory() as db:
        stored = db.get(Goal, goal_id)
        assert stored is not None and stored.user_id == "user-1"
        assert stored.title == "每周运动 4 次" and stored.version == 3
        assert stored.status == "paused"
        assert db.get(Goal, other_id).title == "别人的目标"


def test_goals_api_version_conflict_and_validation_errors(client, database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
    goal = _api_create(client).json()["data"]["goal"]
    goal_id = goal["id"]

    conflict = client.patch(
        f"/api/v1/goals/{goal_id}",
        json={"expectedVersion": 99, "title": "冲突"},
        headers=auth_headers(),
    )
    assert conflict.status_code == 409
    error = conflict.json()["error"]
    assert error["code"] == "GOAL_VERSION_CONFLICT"
    assert set(error) == {"code", "message", "fields"}
    assert "expectedVersion" in error["fields"]
    with factory() as db:
        assert db.get(Goal, goal_id).version == 1
        assert db.get(Goal, goal_id).title == "每周运动 3 次"

    # 400 VALIDATION_ERROR for malformed bodies / invalid fields.
    bad_bodies = [
        {},
        {"expectedVersion": 1},
        {"expectedVersion": 0, "title": "x"},
        {"expectedVersion": "1", "title": "x"},
        {"title": "   "},
        {"title": "x" * 201},
        {"description": "x" * 2001},
        {"status": "doing"},
        {"type": "open"},
        {"startOn": None},
        {"startOn": "not-a-date"},
        {"startOn": "2027-01-01"},  # later than existing targetOn 2026-12-31
        {"targetOn": "2026-11-01"},  # earlier than existing startOn 2026-12-01
        {"recurrence": "yearly"},
        {"metric": None},
        {"metric": {**_metric_config(), "target": "-1"}},
        {"metric": _metric_config(aggregation="sum", kind="unknown")},
        {"metric": _metric_config(aggregation="sum", unit="kg")},  # incompatible unit
        {"milestones": [{"title": "a"}]},
        {"expectedVersion": 1, "title": "ok", "unknown": True},
    ]
    for body in bad_bodies:
        response = client.patch(
            f"/api/v1/goals/{goal_id}", json=body, headers=auth_headers()
        )
        assert response.status_code == 400, (body, response.text)
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR", (body, error)
        assert set(error) == {"code", "message", "fields"}
    with factory() as db:
        stored = db.get(Goal, goal_id)
        assert stored.version == 1 and stored.title == "每周运动 3 次"

    # The incompatible-unit 400 carries the field-level metric.unit error too.
    unit_patch = client.patch(
        f"/api/v1/goals/{goal_id}",
        json={
            "expectedVersion": 1,
            "metric": _metric_config(aggregation="sum", unit="kg"),
        },
        headers=auth_headers(),
    )
    assert unit_patch.status_code == 400
    unit_patch_error = unit_patch.json()["error"]
    assert unit_patch_error["code"] == "VALIDATION_ERROR"
    assert "metric.unit" in unit_patch_error["fields"]

    # POST validation errors use the same envelope.
    bad_creates = [
        {},
        {"title": "x"},
        {"title": "x", "type": "metric"},
        {"title": "x", "type": "open", "metric": _metric_config()},
        {"title": "x", "type": "milestones", "milestones": []},
        {"title": "x", "type": "metric", "metric": _metric_config(), "startOn": "2026-12-10", "targetOn": "2026-12-09"},
        {"title": "x", "type": "metric", "metric": _metric_config(aggregation="average", kind="reflection")},
        {"title": "x", "type": "metric", "metric": _metric_config(aggregation="sum", unit="kg")},
        {"title": "x", "type": "metric", "metric": _metric_config(), "recurrence": "daily"},
        {"title": "x", "type": "metric", "metric": _metric_config(), "userId": "user-2"},
    ]
    for body in bad_creates:
        response = client.post("/api/v1/goals", json=body, headers=auth_headers())
        assert response.status_code == 400, (body, response.text)
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    unit_create = client.post(
        "/api/v1/goals",
        json={
            "title": "x",
            "type": "metric",
            "metric": _metric_config(aggregation="sum", unit="kg"),
        },
        headers=auth_headers(),
    )
    assert unit_create.status_code == 400
    unit_create_error = unit_create.json()["error"]
    assert unit_create_error["code"] == "VALIDATION_ERROR"
    assert "metric.unit" in unit_create_error["fields"]
    with factory() as db:
        assert _count(db, Goal) == 1


def test_goals_api_status_filter_and_order(client, database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        base = NOW - timedelta(hours=6)
        g_active_old = _create(db, title="active old", now=base + timedelta(minutes=1))
        g_paused = _create(db, title="paused", now=base + timedelta(minutes=2))
        g_achieved = _create(db, title="achieved", now=base + timedelta(minutes=3))
        g_abandoned = _create(db, title="abandoned", now=base + timedelta(minutes=4))
        g_active_new = _create(db, title="active new", now=base + timedelta(minutes=5))
        g_active_mid = _create(db, title="active mid", now=base + timedelta(minutes=6))
        for goal, status in (
            (g_paused, "paused"),
            (g_achieved, "achieved"),
            (g_abandoned, "abandoned"),
        ):
            _patch(db, goal, status=status, now=NOW)

    expected_all = [
        g_active_mid.id,
        g_active_new.id,
        g_active_old.id,
        g_paused.id,
        g_achieved.id,
        g_abandoned.id,
    ]
    all_response = client.get("/api/v1/goals", headers=auth_headers())
    assert all_response.status_code == 200
    assert [g["id"] for g in all_response.json()["data"]["goals"]] == expected_all
    assert [g["status"] for g in all_response.json()["data"]["goals"]] == [
        "active",
        "active",
        "active",
        "paused",
        "achieved",
        "abandoned",
    ]
    for status, expected in (
        ("active", [g_active_mid.id, g_active_new.id, g_active_old.id]),
        ("paused", [g_paused.id]),
        ("achieved", [g_achieved.id]),
        ("abandoned", [g_abandoned.id]),
        ("all", expected_all),
    ):
        response = client.get(
            f"/api/v1/goals?status={status}", headers=auth_headers()
        )
        assert response.status_code == 200, status
        assert [g["id"] for g in response.json()["data"]["goals"]] == expected
    invalid = client.get("/api/v1/goals?status=doing", headers=auth_headers())
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
    with factory() as db:
        with pytest.raises(APIError) as exc_info:
            goals_service.list_goals(db, "user-1", status="doing")
        assert exc_info.value.status_code == 400
        assert exc_info.value.code == "VALIDATION_ERROR"


def test_goals_openapi_declares_routes_and_error_responses() -> None:
    schema = app.openapi()
    paths = schema["paths"]
    assert "/api/v1/goals" in paths
    assert "/api/v1/goals/{goal_id}" in paths
    list_op = paths["/api/v1/goals"]["get"]
    create_op = paths["/api/v1/goals"]["post"]
    patch_op = paths["/api/v1/goals/{goal_id}"]["patch"]
    assert "goals" in list_op["tags"] and "goals" in create_op["tags"]
    assert {"400", "401"}.issubset(list_op["responses"])
    assert {"201", "400", "401"}.issubset(create_op["responses"])
    assert {"400", "401", "404", "409"}.issubset(patch_op["responses"])
    assert "422" not in create_op["responses"]
    assert "422" not in patch_op["responses"]
    assert (
        patch_op["responses"]["404"]["content"]["application/json; charset=utf-8"][
            "example"
        ]["error"]["code"]
        == "GOAL_NOT_FOUND"
    )
    assert (
        patch_op["responses"]["409"]["content"]["application/json; charset=utf-8"][
            "example"
        ]["error"]["code"]
        == "GOAL_VERSION_CONFLICT"
    )


# ---------------------------------------------------------------------------
# 6. Weekly review goals
# ---------------------------------------------------------------------------


def test_weekly_review_includes_only_active_goals_with_reviewed_week_progress(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # The reviewed week is 2026-12-14..20 (Sunday = weekEnd); make it non-empty.
        _add_record(db, "2026-12-16", kind="expense", value="5", unit="CNY")

        # v1.1: weekly-review goals now use the reviewed week, while GoalView /
        # list APIs stay live on the current date.  startOn is before weekEnd so
        # every active goal below belongs to the reviewed week.
        metric_goal = _create(
            db,
            title="每周运动 3 次",
            startOn="2026-12-10",
            recurrence="weekly",
            now=NOW - timedelta(days=3),
        )
        # Reviewed week records count; the next week's records do not.
        _add_record(db, "2026-12-15")
        _add_record(db, "2026-12-16")
        _add_record(db, "2026-12-22")
        _add_record(db, "2026-12-23")
        _add_record(db, "2026-12-24")
        milestone_goal = _create(
            db,
            title="读完两本书",
            type="milestones",
            startOn="2026-12-10",
            milestones=[{"title": "第一本", "done": True}, {"title": "第二本"}],
            now=NOW - timedelta(days=2),
        )
        open_goal = _create(
            db,
            title="多陪伴家人",
            type="open",
            startOn="2026-12-10",
            targetOn="2026-12-31",
            now=NOW - timedelta(days=1),
        )
        paused = _create(
            db, title="暂停的", startOn="2026-12-10", now=NOW - timedelta(hours=3)
        )
        _patch(db, paused, status="paused")
        achieved = _create(
            db, title="已达成的", startOn="2026-12-10", now=NOW - timedelta(hours=2)
        )
        _patch(db, achieved, status="achieved")
        abandoned = _create(
            db, title="已放弃的", startOn="2026-12-10", now=NOW - timedelta(hours=1)
        )
        _patch(db, abandoned, status="abandoned")
        other_user_goal = _create(
            db, title="别人的", startOn="2026-12-10", user_id="user-2"
        )
        _add_record(db, "2026-12-17", kind="expense", value="6", unit="CNY", user_id="user-2")

        review = weekly_service.get_current_review(db, "user-1", now=NOW)
        assert review is not None
        assert review["weekStart"] == "2026-12-14"
        goals = review["goals"]
        assert [item["id"] for item in goals] == [
            metric_goal.id,
            milestone_goal.id,
            open_goal.id,
        ]
        assert all(set(item) == {"id", "title", "type", "status", "progress", "targetOn"} for item in goals)
        assert all(item["status"] == "active" for item in goals)
        assert goals[0]["title"] == "每周运动 3 次" and goals[0]["type"] == "metric"
        assert goals[0]["targetOn"] is None
        assert goals[0]["progress"]["current"] == "2"
        assert goals[0]["progress"]["target"] == "3"
        assert goals[0]["progress"]["achieved"] is False
        assert goals[0]["progress"]["percent"] == 67
        assert goals[0]["progress"]["periodStart"] == "2026-12-14"
        assert goals[0]["progress"]["periodEnd"] == "2026-12-20"
        assert goals[1]["type"] == "milestones"
        assert goals[1]["progress"]["current"] == "1"
        assert goals[1]["progress"]["target"] == "2"
        assert goals[1]["progress"]["unit"] == "项"
        assert goals[2]["type"] == "open"
        assert goals[2]["targetOn"] == "2026-12-31"
        assert goals[2]["progress"]["current"] is None
        assert goals[2]["progress"]["achieved"] is None
        # Never leak descriptions or milestone text into the review item.
        assert "description" not in goals[0] and "milestones" not in goals[1]

        # History list and seen-marking carry the same goals array.
        listed = weekly_service.list_reviews(db, "user-1", now=NOW)
        assert listed and listed[0]["weekStart"] == "2026-12-14"
        assert [item["id"] for item in listed[0]["goals"]] == [g["id"] for g in goals]
        seen = weekly_service.mark_seen(db, "user-1", date(2026, 12, 14), now=NOW)
        assert [item["id"] for item in seen["goals"]] == [g["id"] for g in goals]

        # user-2 only sees their own active goal.
        other_review = weekly_service.get_current_review(db, "user-2", now=NOW)
        assert other_review is not None
        assert [item["id"] for item in other_review["goals"]] == [other_user_goal.id]
        assert all(item["id"] != other_user_goal.id for item in goals)

        # Live GoalView / list APIs are still anchored on the current date
        # (2026-12-25 -> current natural week 12-21..27, where 3 records exist).
        live = _view(db, metric_goal, now=NOW)["progress"]
        assert (live["periodStart"], live["periodEnd"]) == ("2026-12-21", "2026-12-27")
        assert live["current"] == "3" and live["achieved"] is True
        listed_views = goals_service.list_goal_views(db, "user-1", now=NOW)
        listed_metric = next(v for v in listed_views if v["id"] == metric_goal.id)
        assert listed_metric["progress"]["current"] == "3"
        assert listed_metric["progress"]["periodStart"] == "2026-12-21"


def test_weekly_review_goals_empty_and_absent_without_records(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # A goal without any records in the reviewed week still yields no review
        # (existing weekly-review rule) and therefore no goals array.
        _create(db, title="只有目标没有记录")
        assert weekly_service.get_current_review(db, "user-1", now=NOW) is None
        assert weekly_service.list_reviews(db, "user-1", now=NOW) == []

        # With a record but no goals, the review carries an empty goals array.
        _add_record(db, "2026-12-16", kind="expense", value="5", unit="CNY", user_id="user-2")
        review = weekly_service.get_current_review(db, "user-2", now=NOW)
        assert review is not None and review["goals"] == []


def test_weekly_review_goal_progress_uses_reviewed_week_not_current_week(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # Reviewed week 2026-12-14..20 is non-empty.
        _add_record(db, "2026-12-16", kind="expense", value="5", unit="CNY")
        goal = _create(
            db,
            title="每周运动 5 次",
            startOn="2026-12-01",
            recurrence="weekly",
            metric=_metric_config(aggregation="count", target="5"),
            now=NOW - timedelta(days=10),
        )
        _add_record(db, "2026-12-13")  # previous week: outside
        _add_record(db, "2026-12-15")  # reviewed week: counts
        _add_record(db, "2026-12-16")  # reviewed week: counts
        _add_record(db, "2026-12-22")  # next/current week: must not leak in
        _add_record(db, "2026-12-23")
        _add_record(db, "2026-12-24")
        _add_record(db, "2026-12-27")  # still current week, after "today"

        review = weekly_service.get_current_review(db, "user-1", now=NOW)
        assert review is not None and review["weekStart"] == "2026-12-14"
        goals = review["goals"]
        assert [g["id"] for g in goals] == [goal.id]
        progress = goals[0]["progress"]
        assert progress["current"] == "2"
        assert progress["periodStart"] == "2026-12-14"
        assert progress["periodEnd"] == "2026-12-20"
        assert progress["percent"] == 40 and progress["achieved"] is False

        # History list and seen-marking derive the exact same reviewed-week goals.
        listed = weekly_service.list_reviews(db, "user-1", now=NOW)
        listed_review = next(r for r in listed if r["weekStart"] == "2026-12-14")
        assert listed_review["goals"] == goals
        seen = weekly_service.mark_seen(db, "user-1", date(2026, 12, 14), now=NOW)
        assert seen["goals"] == goals

        # GoalView / list APIs still show the live current week (12-21..27).
        live = _view(db, goal, now=NOW)["progress"]
        assert (live["periodStart"], live["periodEnd"]) == ("2026-12-21", "2026-12-27")
        assert live["current"] == "4"  # 12-22, 12-23, 12-24, 12-27
        live_list = goals_service.list_goal_views(db, "user-1", now=NOW)
        assert live_list[0]["progress"]["current"] == "4"
        assert live_list[0]["progress"]["periodStart"] == "2026-12-21"


def test_weekly_review_goal_progress_historical_monthly_none_and_unit_conversion(
    database,
) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        # Reviewed week: 2026-11-09..15. Make it non-empty with an expense.
        _add_record(db, "2026-11-12", kind="expense", value="5", unit="CNY")
        for day, value, unit in (
            ("2026-10-31", "10", "minute"),  # October: outside every window
            ("2026-11-05", "10", "minute"),  # earlier in November
            ("2026-11-12", "30", "minute"),  # reviewed week
            ("2026-11-15", "1", "hour"),  # reviewed week (Sunday)
            ("2026-11-16", "30", "minute"),  # next week (still November)
            ("2026-11-20", "30", "minute"),  # later in November
            ("2026-12-01", "10", "minute"),  # December: outside November
        ):
            _add_record(db, day, kind="exercise", value=value, unit=unit)

        old_now = datetime(2026, 11, 1, 2, 0, 0)

        def make(index: int, **overrides):
            payload = {
                "title": overrides.pop("title"),
                "startOn": "2026-11-01",
                "now": old_now + timedelta(seconds=index),
            }
            payload.update(overrides)
            return _create(db, **payload)

        weekly = make(
            0,
            title="每周次数",
            recurrence="weekly",
            metric=_metric_config(aggregation="count", target="10"),
        )
        monthly = make(
            1,
            title="每月次数",
            recurrence="monthly",
            metric=_metric_config(aggregation="count", target="10"),
        )
        none_bounded = make(
            2,
            title="阶段目标",
            recurrence="none",
            targetOn="2026-11-20",
            metric=_metric_config(aggregation="count", target="10"),
        )
        none_target = make(
            3,
            title="目标日截止",
            recurrence="none",
            targetOn="2026-11-13",
            metric=_metric_config(aggregation="count", target="10"),
        )
        none_open = make(
            4,
            title="无截止",
            recurrence="none",
            metric=_metric_config(aggregation="count", target="10"),
        )
        none_boundary = make(
            5,
            title="当周开始",
            recurrence="none",
            startOn="2026-11-15",
            targetOn="2026-11-30",
            metric=_metric_config(aggregation="count", target="10"),
        )
        weekly_hours = make(
            6,
            title="每周分钟转小时",
            recurrence="weekly",
            metric=_metric_config(
                kind="exercise", aggregation="sum", unit="hour", target="10"
            ),
        )
        paused = make(
            7,
            title="暂停的月目标",
            recurrence="monthly",
            metric=_metric_config(aggregation="count", target="10"),
        )
        empty_none = make(
            8,
            title="历史空区间",
            recurrence="none",
            startOn="2026-10-01",
            targetOn="2026-10-15",
            metric=_metric_config(aggregation="count", target="10"),
        )
        _patch(db, paused, status="paused", now=old_now + timedelta(seconds=20))
        # Created after the reviewed week with the default startOn (= creation
        # date 11-20): it must not appear in the 11-09..15 review.
        later = _create(
            db,
            title="后来创建",
            startOn=None,
            now=datetime(2026, 11, 20, 2, 0, 0),
            metric=_metric_config(aggregation="count", target="10"),
        )
        assert later.start_on == date(2026, 11, 20)

        review = weekly_service.build_weekly_review(
            db, "user-1", date(2026, 11, 9), tz_name="Asia/Shanghai", now=NOW
        )
        assert review is not None
        assert review["weekStart"] == "2026-11-09"
        assert review["weekEnd"] == "2026-11-15"
        by_id = {item["id"]: item for item in review["goals"]}
        included = {
            weekly.id,
            monthly.id,
            none_bounded.id,
            none_target.id,
            none_open.id,
            none_boundary.id,
            weekly_hours.id,
            empty_none.id,
        }
        assert set(by_id) == included
        assert paused.id not in by_id  # only status='active'
        assert later.id not in by_id  # start_on after the reviewed weekEnd
        assert all(item["status"] == "active" for item in review["goals"])

        def current(goal) -> str:
            return by_id[goal.id]["progress"]["current"]

        # weekly: only the reviewed week's records count.
        assert current(weekly) == "2"
        assert (
            by_id[weekly.id]["progress"]["periodStart"],
            by_id[weekly.id]["progress"]["periodEnd"],
        ) == ("2026-11-09", "2026-11-15")
        # monthly: the whole natural month containing weekEnd (Nov 1..30),
        # including later-November records after the reviewed week.
        assert current(monthly) == "5"
        assert (
            by_id[monthly.id]["progress"]["periodStart"],
            by_id[monthly.id]["progress"]["periodEnd"],
        ) == ("2026-11-01", "2026-11-30")
        # none: start_on..min(target_on or weekEnd, weekEnd).
        assert current(none_bounded) == "3"
        assert (
            by_id[none_bounded.id]["progress"]["periodStart"],
            by_id[none_bounded.id]["progress"]["periodEnd"],
        ) == ("2026-11-01", "2026-11-15")
        assert current(none_target) == "2"
        assert by_id[none_target.id]["progress"]["periodEnd"] == "2026-11-13"
        assert current(none_open) == "3"
        assert by_id[none_open.id]["progress"]["periodEnd"] == "2026-11-15"
        # start_on == weekEnd is still included; the window is just that Sunday.
        assert current(none_boundary) == "1"
        assert (
            by_id[none_boundary.id]["progress"]["periodStart"],
            by_id[none_boundary.id]["progress"]["periodEnd"],
        ) == ("2026-11-15", "2026-11-15")
        # Historical goal progress converts units like live progress:
        # 30min -> 0.5h and 1h -> 1h, total 1.5h.
        assert current(weekly_hours) == "1.5"
        assert by_id[weekly_hours.id]["progress"]["unit"] == "hour"
        # An active goal that already existed is still listed with 0 progress
        # when its historical window has no records.
        assert current(empty_none) == "0"
        assert (
            by_id[empty_none.id]["progress"]["periodStart"],
            by_id[empty_none.id]["progress"]["periodEnd"],
        ) == ("2026-10-01", "2026-10-15")

        # History list and seen-marking return the same goals for that week.
        listed = weekly_service.list_reviews(db, "user-1", now=NOW)
        listed_review = next(r for r in listed if r["weekStart"] == "2026-11-09")
        assert listed_review["goals"] == review["goals"]
        seen = weekly_service.mark_seen(db, "user-1", date(2026, 11, 9), now=NOW)
        assert seen["goals"] == review["goals"]

        # Each week recomputes its own period: the following week counts its
        # own records, and now includes the goal created on 11-20.
        following = next(r for r in listed if r["weekStart"] == "2026-11-16")
        following_by_id = {item["id"]: item for item in following["goals"]}
        assert set(following_by_id) == included | {later.id}
        following_weekly = following_by_id[weekly.id]["progress"]
        assert (
            following_weekly["periodStart"],
            following_weekly["periodEnd"],
        ) == ("2026-11-16", "2026-11-22")
        assert following_weekly["current"] == "2"  # 11-16 + 11-20 only
        assert following_by_id[monthly.id]["progress"]["current"] == "5"
        assert following_by_id[weekly_hours.id]["progress"]["current"] == "1"

        # GoalView stays live on the current date: December for a monthly goal.
        live = _view(db, monthly, now=NOW)["progress"]
        assert (live["periodStart"], live["periodEnd"]) == ("2026-12-01", "2026-12-31")
        assert live["current"] == "1"  # only the 12-01 record
        live_list = goals_service.list_goal_views(db, "user-1", now=NOW)
        live_monthly = next(v for v in live_list if v["id"] == monthly.id)
        assert live_monthly["progress"]["periodStart"] == "2026-12-01"
        assert live_monthly["progress"]["current"] == "1"


def test_weekly_review_api_carries_goals_for_current_list_and_seen(client, database) -> None:
    _engine, factory = database
    today = local_date(utc_now(), "Asia/Shanghai")
    week = weekly_service.last_completed_week_start(today)
    with factory() as db:
        seed_kinds(db)
        _add_record(db, week + timedelta(days=1), kind="expense", value="5", unit="CNY")
        base = utc_now() - timedelta(minutes=10)
        metric_goal = _create(
            db,
            title="活动期间 3 次",
            recurrence="none",
            startOn="2020-01-01",
            targetOn="2099-12-31",
            now=base + timedelta(seconds=1),
        )
        _add_record(db, week + timedelta(days=2))
        _add_record(db, week + timedelta(days=3))
        milestone_goal = _create(
            db,
            title="读完两本书",
            type="milestones",
            startOn="2020-01-01",
            targetOn="2099-12-31",
            milestones=[{"title": "A", "done": True}, {"title": "B"}],
            now=base + timedelta(seconds=2),
        )
        open_goal = _create(
            db,
            title="多陪伴家人",
            type="open",
            startOn="2020-01-01",
            now=base + timedelta(seconds=3),
        )
        paused = _create(db, title="暂停的", now=base + timedelta(seconds=4))
        _patch(db, paused, status="paused", now=base + timedelta(seconds=5))

    current = client.get("/api/v1/weekly-reviews/current", headers=auth_headers())
    assert current.status_code == 200
    review = current.json()["data"]["review"]
    assert review["weekStart"] == week.isoformat()
    goals = review["goals"]
    assert [g["id"] for g in goals] == [
        metric_goal.id,
        milestone_goal.id,
        open_goal.id,
    ]
    assert goals[0]["progress"]["current"] == "2"
    assert goals[0]["progress"]["target"] == "3"
    assert goals[0]["progress"]["percent"] == 67
    assert goals[0]["targetOn"] == "2099-12-31"
    assert goals[1]["progress"]["current"] == "1"
    assert goals[1]["progress"]["target"] == "2"
    assert goals[1]["progress"]["unit"] == "项"
    assert goals[2]["progress"]["current"] is None
    assert goals[2]["targetOn"] is None

    listed = client.get("/api/v1/weekly-reviews", headers=auth_headers())
    assert listed.status_code == 200
    listed_review = listed.json()["data"]["reviews"][0]
    assert [g["id"] for g in listed_review["goals"]] == [g["id"] for g in goals]

    seen = client.post(
        f"/api/v1/weekly-reviews/{week.isoformat()}/seen", headers=auth_headers()
    )
    assert seen.status_code == 200
    assert [g["id"] for g in seen.json()["data"]["review"]["goals"]] == [
        g["id"] for g in goals
    ]


# ---------------------------------------------------------------------------
# 7. AI tools
# ---------------------------------------------------------------------------


def test_goal_tool_catalog_schemas_and_write_registry() -> None:
    names = [spec.name for spec in tools_service.TOOL_SPECS]
    assert {"create_goal", "list_goals", "update_goal"}.issubset(names)
    assert len(names) == len(set(names)) == 14
    assert {"create_goal", "update_goal"}.issubset(tools_service.WRITE_TOOLS)
    assert "list_goals" not in tools_service.WRITE_TOOLS

    create_spec = tools_service.TOOL_SPEC_BY_NAME["create_goal"]
    create_props = create_spec.parameters["properties"]
    assert {
        "title",
        "type",
        "description",
        "startOn",
        "targetOn",
        "recurrence",
        "metric",
        "milestones",
    } <= set(create_props)
    assert "userId" not in create_props
    assert create_spec.parameters.get("additionalProperties") is False
    assert "不要自动建目标" in create_spec.description
    assert "明确要求" in create_spec.description
    assert "sum/average" in create_spec.description

    list_props = tools_service.TOOL_SPEC_BY_NAME["list_goals"].parameters["properties"]
    assert list(list_props) == ["status"]
    assert "userId" not in list_props

    update_spec = tools_service.TOOL_SPEC_BY_NAME["update_goal"]
    update_props = update_spec.parameters["properties"]
    assert {"goalId", "expectedVersion", "title", "status", "metric", "milestones"} <= set(update_props)
    assert "userId" not in update_props
    assert update_spec.parameters.get("additionalProperties") is False
    assert "goalId" in update_spec.description and "list_goals" in update_spec.description

    # The goal tool descriptions/rules are part of the system prompt too.
    prompt = chat_service.SYSTEM_PROMPT
    for phrase in (
        "create_goal",
        "list_goals",
        "goalId",
        "不要自动创建",
        "sum/average",
        "目标卡",
    ):
        assert phrase in prompt, phrase


def test_tool_create_goal_returns_goal_card_and_safe_audit(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        args = _create_goal_args()
        first = _tool(db, "create_goal", args, key="goal-create-1")
        assert first["ok"] is True, first
        assert first["resourceType"] == "goal"
        assert first["applied"] is True
        goal_id = first["resourceId"]
        assert goal_id and len(goal_id) == 36
        view = first["goal"]
        assert view["id"] == goal_id
        assert view["title"] == "每周运动 3 次"
        assert view["type"] == "metric" and view["status"] == "active"
        assert view["version"] == 1
        assert view["targetOn"] == "2026-12-31"
        assert view["progress"]["current"] == "0"
        assert view["progress"]["target"] == "3"
        assert view["progress"]["periodStart"] == "2026-12-21"
        assert view["progress"]["periodEnd"] == "2026-12-27"
        assert first["result"] == view

        assert len(first["blocks"]) == 1
        block = first["blocks"][0]
        assert block["type"] == "goal_card" and block["schemaVersion"] == 1
        assert set(block["props"]) == {"goal"}
        card_goal = block["props"]["goal"]
        assert card_goal["id"] == goal_id
        assert card_goal["title"] == "每周运动 3 次"
        assert card_goal["type"] == "metric" and card_goal["status"] == "active"
        assert card_goal["targetOn"] == "2026-12-31"
        assert card_goal["progress"] == view["progress"]
        # The card carries a compact GoalView subset: no description/milestones.
        assert "description" not in card_goal and "milestones" not in card_goal
        assert set(card_goal) == set(blocks_service.GOAL_CARD_GOAL_KEYS)

        executions = list(db.scalars(select(ToolExecution)))
        assert len(executions) == 1
        row = executions[0]
        assert row.tool_name == "create_goal" and row.status == "succeeded"
        assert row.idempotency_key == "goal-create-1"
        assert row.result_resource_type == "goal" and row.result_resource_id == goal_id
        assert row.result_payload == first
        assert row.arguments_summary["tool"] == "create_goal"
        assert row.arguments_summary["type"] == "metric"
        assert row.arguments_summary["recurrence"] == "weekly"
        assert row.arguments_summary["startOn"] == "2026-12-01"
        assert row.arguments_summary["targetOn"] == "2026-12-31"
        # No goal title/description/milestone text in the audit summary.
        assert "title" not in row.arguments_summary
        assert "description" not in row.arguments_summary
        assert "每周运动" not in str(row.arguments_summary)
        assert "为了健康" not in str(row.arguments_summary)
        assert "metric" not in row.arguments_summary

        # Idempotent replay returns the same payload without a second row.
        replay = _tool(db, "create_goal", args, key="goal-create-1")
        assert replay == first
        assert _count(db, Goal) == 1 and _count(db, ToolExecution) == 1

        # Same key, different arguments -> conflict, no new side effects.
        conflict = _tool(
            db,
            "create_goal",
            _create_goal_args(title="另一个目标"),
            key="goal-create-1",
        )
        assert conflict["ok"] is False
        assert conflict["error"]["code"] == "TOOL_IDEMPOTENCY_CONFLICT"
        assert conflict["error"]["statusCode"] == 409
        assert _count(db, Goal) == 1 and _count(db, ToolExecution) == 1


def test_tool_create_goal_validation_errors_and_missing_idempotency_key(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        bad_args = [
            {"title": "x", "type": "metric"},
            {"title": "x", "type": "open", "metric": _metric_config()},
            {"title": "x", "type": "milestones", "milestones": []},
            {"title": "x", "type": "open", "userId": "user-2"},
            {"title": "x", "type": "metric", "metric": _metric_config(aggregation="sum", kind="unknown")},
            {"title": "x", "type": "metric", "metric": _metric_config(), "extra": 1},
            {"title": "x", "type": "metric", "metric": {**_metric_config(), "target": 3}},
        ]
        for index, args in enumerate(bad_args):
            result = _tool(db, "create_goal", args, key=f"bad-{index}")
            assert result["ok"] is False, args
            assert result["error"]["code"] in {"INVALID_ARGUMENTS", "VALIDATION_ERROR"}, (args, result)
        assert _count(db, Goal) == 0 and _count(db, ToolExecution) == 0

        missing_key = tools_service.execute_tool(
            db,
            "user-1",
            "create_goal",
            _create_goal_args(),
            source_message_id="msg-goal-1",
            idempotency_key=None,
            now=NOW,
        )
        assert missing_key["ok"] is False
        assert missing_key["error"]["code"] == "INVALID_IDEMPOTENCY_KEY"
        assert _count(db, Goal) == 0 and _count(db, ToolExecution) == 0


def test_tool_list_goals_status_filter_isolation_and_read_only(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        first = _tool(db, "create_goal", _create_goal_args(), key="g-1")
        second = _tool(
            db,
            "create_goal",
            _create_goal_args(
                title="读完两本书",
                type="milestones",
                metric=None,
                milestones=[{"title": "第一本", "done": True}, {"title": "第二本"}],
                recurrence="none",
            ),
            key="g-2",
            now=NOW + timedelta(seconds=1),
        )
        third = _tool(
            db,
            "create_goal",
            _create_goal_args(
                title="方向性目标",
                type="open",
                metric=None,
                recurrence="none",
            ),
            key="g-3",
            now=NOW + timedelta(seconds=2),
        )
        _tool(
            db,
            "update_goal",
            {"goalId": first["resourceId"], "status": "paused"},
            key="g-pause",
            now=NOW + timedelta(seconds=3),
        )
        # user-2's goal must never appear for user-1.
        other = _tool(db, "create_goal", _create_goal_args(title="别人的"), key="g-other", user="user-2")
        assert other["ok"] is True

        audit_before = _count(db, ToolExecution)
        listed = _tool(db, "list_goals", {}, key="list-1", now=NOW + timedelta(seconds=4))
        assert listed["ok"] is True
        assert listed["resourceType"] == "goals"
        assert listed["count"] == 3
        assert listed["result"]["count"] == 3
        # Active first (newest first), paused after.
        assert [g["id"] for g in listed["goals"]] == [
            third["resourceId"],
            second["resourceId"],
            first["resourceId"],
        ]
        assert [g["status"] for g in listed["goals"]] == ["active", "active", "paused"]
        assert listed["goals"][0]["type"] == "open"
        assert listed["goals"][1]["progress"]["current"] == "1"
        assert listed["goals"][2]["progress"]["target"] == "3"
        assert "blocks" not in listed
        assert _count(db, ToolExecution) == audit_before  # read tool writes no audit row

        active = _tool(db, "list_goals", {"status": "active"}, key="list-2")
        assert [g["id"] for g in active["goals"]] == [third["resourceId"], second["resourceId"]]
        paused = _tool(db, "list_goals", {"status": "paused"}, key="list-3")
        assert [g["id"] for g in paused["goals"]] == [first["resourceId"]]
        empty = _tool(db, "list_goals", {"status": "abandoned"}, key="list-4")
        assert empty["ok"] is True and empty["goals"] == [] and empty["count"] == 0

        other_list = _tool(db, "list_goals", {}, key="list-other", user="user-2")
        assert [g["id"] for g in other_list["goals"]] == [other["resourceId"]]

        invalid = _tool(db, "list_goals", {"status": "doing"}, key="list-bad")
        assert invalid["ok"] is False
        assert invalid["error"]["code"] == "INVALID_ARGUMENTS"


def test_tool_update_goal_version_conflict_audit_and_milestones(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        created = _tool(db, "create_goal", _create_goal_args(), key="g-1")
        goal_id = created["resourceId"]
        assert created["goal"]["version"] == 1

        updated = _tool(
            db,
            "update_goal",
            {
                "goalId": goal_id,
                "expectedVersion": 1,
                "title": "每周运动 4 次",
                "metric": _metric_config(target="4"),
                "status": "paused",
            },
            key="g-update-1",
            now=NOW + timedelta(seconds=1),
        )
        assert updated["ok"] is True, updated
        assert updated["resourceType"] == "goal"
        assert updated["resourceId"] == goal_id
        assert updated["applied"] is True
        view = updated["goal"]
        assert view["version"] == 2
        assert view["title"] == "每周运动 4 次"
        assert view["status"] == "paused"
        assert view["metric"]["target"] == "4"
        assert view["progress"]["target"] == "4"
        # Progress is still computed for a paused goal.
        assert view["progress"]["current"] == "0"
        assert updated["blocks"][0]["type"] == "goal_card"
        assert updated["blocks"][0]["props"]["goal"]["version"] == 2
        assert updated["blocks"][0]["props"]["goal"]["title"] == "每周运动 4 次"
        assert updated["result"] == view

        executions = list(db.scalars(select(ToolExecution).order_by(ToolExecution.created_at)))
        update_row = executions[-1]
        assert update_row.tool_name == "update_goal"
        assert update_row.arguments_summary["goalId"] == goal_id
        assert update_row.arguments_summary["expectedVersion"] == 1
        assert update_row.arguments_summary["changedFields"] == ["metric", "status", "title"]
        assert "title" not in update_row.arguments_summary
        assert "每周运动" not in str(update_row.arguments_summary)

        # Stale version -> structured 409, no audit row, no mutation.
        audit_before = _count(db, ToolExecution)
        stale = _tool(
            db,
            "update_goal",
            {"goalId": goal_id, "expectedVersion": 1, "title": "旧版本覆盖"},
            key="g-update-stale",
        )
        assert stale["ok"] is False
        assert stale["error"]["code"] == "GOAL_VERSION_CONFLICT"
        assert stale["error"]["statusCode"] == 409
        assert _count(db, ToolExecution) == audit_before
        assert _view(db, db.get(Goal, goal_id))["version"] == 2

        # Unknown / foreign goal -> 404, no audit row.
        for uid, target in (("user-1", "missing-goal"), ("user-2", goal_id)):
            missing = _tool(
                db,
                "update_goal",
                {"goalId": target, "title": "越权"},
                key=f"g-update-{uid}-{target}",
                user=uid,
            )
            assert missing["ok"] is False
            assert missing["error"]["code"] == "GOAL_NOT_FOUND"
            assert missing["error"]["statusCode"] == 404
        assert _count(db, ToolExecution) == audit_before

        # Omitted expectedVersion uses the current version read first.
        renamed = _tool(
            db,
            "update_goal",
            {"goalId": goal_id, "title": "每周运动 5 次"},
            key="g-update-2",
        )
        assert renamed["ok"] is True
        assert renamed["goal"]["version"] == 3
        assert renamed["goal"]["title"] == "每周运动 5 次"

        # Milestone array is replaced as a whole through the tool too.
        milestone_goal = _tool(
            db,
            "create_goal",
            _create_goal_args(
                title="读完两本书",
                type="milestones",
                metric=None,
                milestones=[{"title": "第一本"}, {"title": "第二本"}],
                recurrence="none",
            ),
            key="g-ms",
        )
        milestone_id = milestone_goal["resourceId"]
        items = milestone_goal["goal"]["milestones"]
        result = _tool(
            db,
            "update_goal",
            {
                "goalId": milestone_id,
                "expectedVersion": 1,
                "milestones": [{**items[0], "done": True}, items[1]],
            },
            key="g-ms-update",
        )
        assert result["ok"] is True
        assert [item["id"] for item in result["goal"]["milestones"]] == [
            item["id"] for item in items
        ]
        assert result["goal"]["progress"]["current"] == "1"
        assert result["goal"]["progress"]["target"] == "2"
        assert result["goal"]["progress"]["percent"] == 50

        # Empty update / only goalId is rejected as invalid arguments.
        no_changes = _tool(
            db, "update_goal", {"goalId": goal_id}, key="g-update-empty"
        )
        assert no_changes["ok"] is False
        assert no_changes["error"]["code"] == "INVALID_ARGUMENTS"


# ---------------------------------------------------------------------------
# 8. goal_card block
# ---------------------------------------------------------------------------


def test_goal_card_block_schema_builder_and_reference_rebuild(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            title="每周运动 3 次",
            description="为了健康",
            recurrence="weekly",
            metric=_metric_config(target="3"),
        )
        _add_record(db, "2026-12-22")
        view = _view(db, goal)

        assert "goal_card" in BLOCK_TYPES and "goal_card" in BLOCK_MODELS
        assert blocks_service.ALLOWED_BLOCK_TYPES == BLOCK_TYPES
        assert "goal_card" in blocks_service.REFERENCE_BLOCK_TYPES

        block = blocks_service.build_goal_card_block(view)
        assert block["type"] == "goal_card" and block["schemaVersion"] == 1
        assert set(block["props"]) == {"goal"}
        assert block["props"]["goal"]["id"] == goal.id
        assert block["props"]["goal"]["progress"]["current"] == "1"
        assert block["props"]["goal"]["targetOn"] is None
        assert "description" not in block["props"]["goal"]
        assert "milestones" not in block["props"]["goal"]
        # Builder output validates as-is.
        assert (
            blocks_service.validate_or_build_block("goal_card", block["props"]) == block["props"]
        )

        # Model-proposed goal_card is rebuilt from the owned DB row: forged
        # title/status/progress are ignored.
        forged = {
            "goal": {
                **block["props"]["goal"],
                "title": "伪造标题",
                "status": "achieved",
                "progress": {**block["props"]["goal"]["progress"], "current": "999"},
            }
        }
        rebuilt = blocks_service.validate_or_build_block(
            "goal_card", forged, db=db, user_id="user-1", now=NOW
        )
        assert rebuilt["goal"]["title"] == "每周运动 3 次"
        assert rebuilt["goal"]["status"] == "active"
        assert rebuilt["goal"]["progress"]["current"] == "1"
        assert "description" not in rebuilt["goal"]

        # Also accepts a bare goalId reference.
        by_id = blocks_service.validate_or_build_block(
            "goal_card", {"goalId": goal.id}, db=db, user_id="user-1", now=NOW
        )
        assert by_id["goal"]["id"] == goal.id

        for props, reason in (
            ({"goal": {"id": goal.id}}, "reference_not_found"),
            ({"goal": {}}, "missing_reference"),
            ({}, "missing_reference"),
        ):
            uid = "user-2" if props.get("goal", {}).get("id") == goal.id else "user-1"
            with pytest.raises(blocks_service.BlockValidationError) as excinfo:
                blocks_service.validate_or_build_block(
                    "goal_card", props, db=db, user_id=uid, now=NOW
                )
            assert excinfo.value.reason == reason

        sanitized = blocks_service.sanitize_model_blocks(
            [
                {"type": "goal_card", "props": {"goal": {"id": goal.id, "title": "伪造"}}},
                {"type": "goal_card", "props": {"goal": {"id": "missing"}}},
                {"type": "goal_card", "props": {"goal": {}}},
            ],
            db=db,
            user_id="user-1",
            now=NOW,
        )
        assert [b["type"] for b in sanitized] == ["goal_card"]
        assert sanitized[0]["props"]["goal"]["title"] == "每周运动 3 次"

        # Invalid progress shape is rejected when validating without a DB row.
        bad = {"goal": {**block["props"]["goal"], "progress": {"percent": 101}}}
        with pytest.raises(blocks_service.BlockValidationError) as excinfo:
            blocks_service.validate_or_build_block("goal_card", bad)
        assert excinfo.value.reason == "invalid_props"

        # Persist the card on an owned assistant message and read it back.
        assistant = add_assistant_message(db, "user-1", content="目标已创建")
        rows = blocks_service.persist_blocks(
            db, "user-1", assistant.id, [block], now=NOW
        )
        assert len(rows) == 1 and rows[0].type == "goal_card"
        stored = blocks_service.list_blocks_for_message(db, "user-1", assistant.id)
        assert len(stored) == 1
        wire = blocks_service.block_to_dict(stored[0])
        assert wire["type"] == "goal_card"
        assert wire["props"]["goal"]["id"] == goal.id
        assert wire["props"]["goal"]["progress"]["current"] == "1"


def test_goal_card_stays_small_for_maximal_goal(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(
            db,
            title="长" * 200,
            description="描" * 2000,
            type="milestones",
            milestones=[
                {"title": "里" * 200, "done": index % 2 == 0} for index in range(50)
            ],
        )
        view = _view(db, goal)
        # The full GoalView itself may exceed 16KB; the card subset must not.
        block = blocks_service.build_goal_card_block(view)
        encoded = json.dumps(
            block["props"], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        assert len(encoded) < 16 * 1024
        assert "description" not in block["props"]["goal"]
        assert "milestones" not in block["props"]["goal"]
        assert block["props"]["goal"]["title"] == "长" * 200
        assert block["props"]["goal"]["progress"]["current"] == "25"
        assert block["props"]["goal"]["progress"]["target"] == "50"
        assert block["props"]["goal"]["progress"]["percent"] == 50
        # And it survives the real persistence path.
        assistant = add_assistant_message(db, "user-1", content="目标已创建")
        rows = blocks_service.persist_blocks(db, "user-1", assistant.id, [block], now=NOW)
        assert len(rows) == 1 and rows[0].type == "goal_card"


# ---------------------------------------------------------------------------
# 9. Chat end-to-end: create_goal tool -> goal_card block
# ---------------------------------------------------------------------------


class _ScriptedProvider:
    def __init__(self, turns):
        self.turns = list(turns)
        self.requests: list[dict] = []

    def generate(self, messages, tools=None, context=None):
        self.requests.append(
            {
                "messages": list(messages),
                "tools": list(tools or []),
                "context": dict(context or {}),
            }
        )
        if not self.turns:
            return ModelTurn(text="没有更多脚本")
        item = self.turns.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_chat_create_goal_tool_persists_goal_and_goal_card(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        provider = _ScriptedProvider(
            [
                ModelTurn(
                    tool_calls=[
                        ToolCall(
                            id="call-goal-1",
                            name="create_goal",
                            arguments=_create_goal_args(),
                        )
                    ]
                ),
                ModelTurn(text="已帮你定下每周运动 3 次的目标。"),
            ]
        )
        data = chat_service.send_chat_message(
            db,
            "user-1",
            "帮我定个目标：每周运动 3 次",
            "client-goal-1",
            provider=provider,
            now=NOW,
        )
        assistant = data["assistantMessage"]
        assert assistant["status"] == "completed"
        assert assistant["text"] == "已帮你定下每周运动 3 次的目标。"
        assert len(assistant["blocks"]) == 1
        block = assistant["blocks"][0]
        assert block["type"] == "goal_card" and block["schemaVersion"] == 1
        assert block["id"]  # persisted block id
        card_goal = block["props"]["goal"]
        assert card_goal["title"] == "每周运动 3 次"
        assert card_goal["status"] == "active"
        assert card_goal["progress"]["target"] == "3"
        assert card_goal["progress"]["periodStart"] == "2026-12-21"
        assert "description" not in card_goal

        goals = list(db.scalars(select(Goal)))
        assert len(goals) == 1
        assert goals[0].user_id == "user-1"
        assert goals[0].id == card_goal["id"]
        executions = list(db.scalars(select(ToolExecution)))
        assert len(executions) == 1
        row = executions[0]
        assert row.tool_name == "create_goal"
        assert row.assistant_message_id == assistant["id"]
        assert row.result_resource_type == "goal"
        assert row.result_resource_id == goals[0].id
        assert "每周运动" not in str(row.arguments_summary)
        assert "为了健康" not in str(row.arguments_summary)

        # The model saw the goal tools and the goal rules in the system prompt.
        first_request = provider.requests[0]
        assert len(first_request["tools"]) == 14
        tool_names = {spec.name for spec in first_request["tools"]}
        assert {"create_goal", "list_goals", "update_goal"} <= tool_names
        system = first_request["messages"][0]
        assert "create_goal" in system.content
        assert "不要自动创建" in system.content
        # The second request carries the real tool result (goal + card).
        tool_message = provider.requests[1]["messages"][-1]
        assert tool_message.role == "tool" and tool_message.name == "create_goal"
        payload = json.loads(tool_message.content)
        assert payload["ok"] is True
        assert payload["goal"]["id"] == goals[0].id
        assert payload["blocks"][0]["type"] == "goal_card"

        # Same clientMessageId is idempotent: no second goal/card/audit row.
        replay = chat_service.send_chat_message(
            db,
            "user-1",
            "帮我定个目标：每周运动 3 次",
            "client-goal-1",
            provider=_ScriptedProvider([]),
            now=NOW,
        )
        assert replay["assistantMessage"]["id"] == assistant["id"]
        assert _count(db, Goal) == 1 and _count(db, ToolExecution) == 1

        # History refresh must recompute goal_card progress from live records,
        # not keep the snapshot from the create_goal reply (0/3 -> 1/3).
        _add_record(db, "2026-12-22")
        history = chat_service.list_chat_messages(db, "user-1", limit=30, now=NOW)
        history_blocks = [
            block
            for message in history["messages"]
            for block in (message.get("blocks") or [])
            if block.get("type") == "goal_card"
        ]
        assert len(history_blocks) == 1
        refreshed = history_blocks[0]["props"]["goal"]
        assert refreshed["progress"]["current"] == "1"
        assert refreshed["progress"]["target"] == "3"


def test_chat_list_goals_tool_returns_live_goals_without_blocks(database) -> None:
    _engine, factory = database
    with factory() as db:
        seed_kinds(db)
        goal = _create(db, title="每周运动 3 次")
        _add_record(db, "2026-12-22")
        provider = _ScriptedProvider(
            [
                ModelTurn(
                    tool_calls=[
                        ToolCall(id="call-list-1", name="list_goals", arguments={"status": "active"})
                    ]
                ),
                ModelTurn(text="你有一个目标：每周运动 3 次，本周已完成 1 次。"),
            ]
        )
        data = chat_service.send_chat_message(
            db,
            "user-1",
            "我现在有什么目标？",
            "client-goal-list-1",
            provider=provider,
            now=NOW,
        )
        assistant = data["assistantMessage"]
        assert assistant["status"] == "completed"
        assert assistant["blocks"] == []
        tool_message = provider.requests[1]["messages"][-1]
        payload = json.loads(tool_message.content)
        assert payload["ok"] is True
        assert [g["id"] for g in payload["goals"]] == [goal.id]
        assert payload["goals"][0]["progress"]["current"] == "1"
        assert payload["goals"][0]["progress"]["target"] == "3"
        assert _count(db, ToolExecution) == 0  # list_goals is a read tool
