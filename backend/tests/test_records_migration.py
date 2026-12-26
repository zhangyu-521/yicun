from __future__ import annotations

import ast
import io
import re
from contextlib import redirect_stdout
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from app.db.session import Base
from app.models import records as _records  # noqa: F401
import app.models  # noqa: F401

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATION_PATH = BACKEND_DIR / "migrations" / "versions" / "20261222_0003_chat_records.py"
TRACE_MIGRATION_PATH = (
    BACKEND_DIR / "migrations" / "versions" / "20261223_0004_chat_message_trace.py"
)

NEW_TABLES = {
    "record_kinds",
    "records",
    "record_metrics",
    "chat_messages",
    "assistant_blocks",
    "notifications",
    "user_settings",
    "user_push_subscriptions",
    "pending_actions",
    "tool_executions",
}


def _migration_ops(func_name: str) -> list[tuple[str, str]]:
    tree = ast.parse(MIGRATION_PATH.read_text(encoding="utf-8"))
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


def test_revision_chain_ends_at_latest_migration() -> None:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    assert heads == ["20261226_0007"]
    revision = script.get_revision("20261226_0007")
    assert revision is not None
    assert revision.down_revision == "20261225_0006"
    lineage = [rev.revision for rev in script.walk_revisions(base="base", head="20261226_0007")]
    assert lineage == [
        "20261226_0007",
        "20261225_0006",
        "20261224_0005", "20261223_0004", "20261222_0003", "20261221_0002", "20261221_0001"
    ]


def test_upgrade_only_creates_new_tables_and_downgrade_only_drops_them() -> None:
    up = _migration_ops("upgrade")
    down = _migration_ops("downgrade")
    tables_created = {name for op, name in up if op == "create_table"}
    tables_dropped = {name for op, name in down if op == "drop_table"}
    assert tables_created == NEW_TABLES
    assert tables_dropped == NEW_TABLES
    assert all(op in {"create_table", "create_index"} for op, _ in up)
    assert all(op == "drop_table" for op, _ in down)
    # Legacy business tables and account tables are never altered or dropped.
    for legacy in ("users", "goals", "actions", "reflections", "addresses", "app_state_revisions"):
        assert legacy not in tables_created and legacy not in tables_dropped
    # Only the new tables exist in metadata alongside the pre-existing models.
    new_metadata_tables = set(Base.metadata.tables) & NEW_TABLES
    assert new_metadata_tables == NEW_TABLES


def test_metadata_contract_and_mysql_ddl() -> None:
    tables = Base.metadata.tables
    records = tables["records"]
    assert records.c.kind.foreign_keys == set()
    assert {fk.target_fullname for fk in records.c.source_message_id.foreign_keys} == {"chat_messages.id"}
    assert records.c.source_message_id.nullable is True
    assert {fk.target_fullname for fk in records.c.user_id.foreign_keys} == {"users.id"}
    assert records.c.user_id.nullable is False
    primary = records.c.primary_value.type
    assert primary.precision == 20 and primary.scale == 6
    assert not isinstance(primary, (mysql.FLOAT, mysql.DOUBLE))
    assert records.c.occurred_at.type.dialect_impl(mysql.dialect()).fsp == 3
    assert records.c.deleted_at.nullable is True

    metrics = tables["record_metrics"]
    assert [c.name for c in metrics.primary_key.columns] == ["record_id", "metric_key"]
    assert {fk.target_fullname for fk in metrics.c.record_id.foreign_keys} == {"records.id"}
    assert metrics.c.numeric_value.type.precision == 20 and metrics.c.numeric_value.type.scale == 6

    chat = tables["chat_messages"]
    unique_names = {c.name for c in chat.constraints}
    assert "uq_chat_messages_user_client_message_id" in unique_names
    assert "trace" in chat.c
    assert chat.c.trace.nullable is True
    assert isinstance(chat.c.trace.type, sa.JSON)
    blocks = tables["assistant_blocks"]
    assert "uq_assistant_blocks_message_position" in {c.name for c in blocks.constraints}
    assert {fk.target_fullname for fk in blocks.c.message_id.foreign_keys} == {"chat_messages.id"}
    assert {fk.target_fullname for fk in blocks.c.user_id.foreign_keys} == {"users.id"}

    notifications = tables["notifications"]
    assert "version" in notifications.c
    assert notifications.c.version.nullable is False
    assert "uq_notifications_user_dedupe_key" in {c.name for c in notifications.constraints}
    assert {fk.target_fullname for fk in notifications.c.user_id.foreign_keys} == {"users.id"}

    for table_name in ("pending_actions", "tool_executions", "user_settings"):
        assert {fk.target_fullname for fk in tables[table_name].c.user_id.foreign_keys} == {"users.id"}
    assert {fk.target_fullname for fk in tables["pending_actions"].c.target_ids.foreign_keys} == set()
    assert "idempotency_key" in tables["tool_executions"].c

    # MySQL DDL for the core tables uses DATETIME(3), DECIMAL(20,6), JSON and no kind FK.
    ddl = "\n".join(
        str(CreateTable(tables[name]).compile(dialect=mysql.dialect()))
        for name in ("records", "record_metrics", "notifications", "assistant_blocks")
    )
    assert "DATETIME(3)" in ddl
    assert re.search(r"primary_value (?:DECIMAL|NUMERIC)\(20, 6\)", ddl)
    assert re.search(r"numeric_value (?:DECIMAL|NUMERIC)\(20, 6\)", ddl)
    records_ddl = str(CreateTable(records).compile(dialect=mysql.dialect()))
    assert "FOREIGN KEY(kind)" not in records_ddl
    assert "JSON" in records_ddl


def test_offline_mysql_upgrade_and_downgrade_compile() -> None:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    buffer_up = io.StringIO()
    with redirect_stdout(buffer_up):
        command.upgrade(config, "20261221_0002:20261222_0003", sql=True)
    sql_up = buffer_up.getvalue()
    assert "CREATE TABLE records" in sql_up
    assert "CREATE TABLE notifications" in sql_up
    assert "DATETIME(3)" in sql_up
    assert re.search(r"(?:DECIMAL|NUMERIC)\(20, 6\)", sql_up)
    assert "DROP TABLE" not in sql_up
    buffer_down = io.StringIO()
    with redirect_stdout(buffer_down):
        command.downgrade(config, "20261222_0003:20261221_0002", sql=True)
    sql_down = buffer_down.getvalue()
    dropped = set(re.findall(r"DROP TABLE (\w+)", sql_down))
    assert dropped == NEW_TABLES
    assert "ALTER TABLE" not in sql_down


def test_trace_migration_only_adds_and_drops_nullable_json_column() -> None:
    config = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    buffer_up = io.StringIO()
    with redirect_stdout(buffer_up):
        command.upgrade(config, "20261222_0003:20261223_0004", sql=True)
    sql_up = buffer_up.getvalue()
    assert "ALTER TABLE chat_messages ADD COLUMN trace JSON" in sql_up
    assert "DROP TABLE" not in sql_up
    buffer_down = io.StringIO()
    with redirect_stdout(buffer_down):
        command.downgrade(config, "20261223_0004:20261222_0003", sql=True)
    sql_down = buffer_down.getvalue()
    assert "ALTER TABLE chat_messages DROP COLUMN trace" in sql_down
    assert "DROP TABLE" not in sql_down
