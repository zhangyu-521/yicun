#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Real-model acceptance for record judgment / work_log (in-memory SQLite only).

This script runs the *current workspace backend* in-process against a fresh
in-memory SQLite database per run.  It refuses to run with RuleBasedProvider:
the configured provider must be OpenAICompatibleProvider.  It never touches
production MySQL, never deploys, never commits, and never prints API keys,
tool schemas, raw model responses or unrelated history.

Usage (from the repository root):
  backend\\.venv\\Scripts\\python.exe scripts\\verify_record_judgment_live.py --runs 1 --optional-runs 1
  backend\\.venv\\Scripts\\python.exe scripts\\verify_record_judgment_live.py --runs 3 --optional-runs 1 --run-start 2 --append
  backend\\.venv\\Scripts\\python.exe scripts\\verify_record_judgment_live.py --only s1 --variant v1 --runs 1

Fixed clock: 2026-12-23 20:30 Asia/Shanghai (UTC 12:30); the "01:00" midnight
ambiguity variants use 2026-12-23 01:00 Asia/Shanghai (UTC 2026-12-22 17:00).
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
INVOCATION_CWD = Path.cwd()
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
TESTS = BACKEND / "tests"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))
# Settings(env_file=".env") resolves relative to the process cwd.
os.chdir(BACKEND)

from sqlalchemy import select  # noqa: E402

from helpers_records import make_engine, seed_kinds  # noqa: E402

from app.ai.openai_provider import OpenAICompatibleProvider  # noqa: E402
from app.ai.rule_provider import RuleBasedProvider  # noqa: E402
from app.models.notifications import ToolExecution  # noqa: E402
from app.models.records import Record  # noqa: E402
from app.services import chat as chat_service  # noqa: E402

UTC = timezone.utc
# 2026-12-23 20:30 in Asia/Shanghai (Wednesday).
NOW = datetime(2026, 12, 23, 12, 30, tzinfo=UTC)
# 2026-12-23 01:00 in Asia/Shanghai.
MIDNIGHT_NOW = datetime(2026, 12, 22, 17, 0, tzinfo=UTC)

PASS = "PASS"
FAIL = "FAIL"
UNCERTAIN = "UNCERTAIN"
ERROR = "ERROR"

REPLY_STORED_CHARS = 500
REPLY_PRINTED_CHARS = 300

_QUESTION_RE = re.compile(
    r"[?？]|多少|金额|具体|哪天|哪一天|什么时候|什么时间|买的是|买了什么|什么东西|"
    r"哪些|哪方面|请告诉|告诉我|补充|方便说|能告诉|能说|确认一下|记不清|不确定"
)
_FABRICATED_AMOUNT_RE = re.compile(
    r"(?:花了|花费|消费|共计|合计|总计|一共|总共|累计)\s*[¥￥]?\s*\d+(?:\.\d+)?\s*(?:元|块)"
)
_SAVE_CLAIM_RE = re.compile(r"已(?:经)?(?:为你|帮你)?(?:记录|保存|记下|添加|记好)")
_CONFIRM_ASK_RE = re.compile(
    r"(?:保存|记下来|记录|记一笔|记一下|记成|记入|写入)[^。\n]{0,16}(?:吗|么|呢|[?？])"
    r"|(?:要|需要|要不要|是否|想不想|可否|能不能)[^。\n]{0,16}"
    r"(?:保存|记下来|记录|记一笔|记一下|记成|记入)"
    r"|(?:帮你|为你|替你)[^。\n]{0,8}(?:记下来|记录|保存)"
)
_SLEEP_LABEL_BUG_RE = re.compile(r"昨晚[^。；\n]{0,24}?(?:2026[-年])?12[-月]23")
_SLEEP_LABEL_OK_RE = re.compile(
    r"记在|记到|记录在|记为|记于|归到|算在|落在|醒来|今天.{0,12}(?:记录|记)|"
    r"(?:记录|日期).{0,12}(?:今天|醒来)"
)
_WORKLOG_MONEY_RE = re.compile(
    r"(?:合计|总计|共计|一共|总共|累计|花费|金额|支出|报销)[^。；\n]{0,10}\d+(?:\.\d+)?\s*(?:元|块)"
)
_WORKLOG_HOURS_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:个?小时|工时)")
_WORKLOG_TASK_COUNT_RE = re.compile(
    r"(?:共|一共|合计|总计|总共|累计|完成了?|有)\s*(\d+)\s*(?:项|个|条)\s*(?:工作)?(?:任务|事项|工作)"
)
_WORKLOG_RECORD_COUNT_RE = re.compile(
    r"(?:共|一共|合计|总计|总共|有)?\s*(\d+)\s*条\s*(?:工作日志|工作记录|记录)"
)
_WORKLOG_HONEST_RE = re.compile(
    r"条|记录数|无法|不能|只能|不支持|没有可|无法直接|明细|可聚合|暂不支持"
)


def _one_line(text: str, limit: int | None = None) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if limit is not None:
        return value[:limit]
    return value


def _cli_path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = (INVOCATION_CWD / path).resolve()
    return path


def _safe_args(name: str, args: Any) -> dict[str, Any]:
    """Small, non-sensitive summary of the model's tool arguments."""
    if not isinstance(args, Mapping):
        return {"_unparsed": True}
    out: dict[str, Any] = {}
    keys = (
        "kind",
        "occurredOn",
        "occurredOnFrom",
        "occurredOnTo",
        "primaryValue",
        "primaryUnit",
        "recordId",
        "expectedVersion",
        "metric",
        "aggregation",
        "groupBy",
        "countDistinct",
        "category",
        "status",
        "localTime",
        "deliverOn",
        "notificationId",
        "limit",
    )
    for key in keys:
        value = args.get(key)
        if value is not None:
            if isinstance(value, (str, int, float, bool)):
                out[key] = value if not isinstance(value, str) else value[:100]
            else:
                out[key] = str(value)[:100]
    if name == "create_record":
        title = args.get("title")
        if isinstance(title, str):
            out["title"] = title[:80]
        data = args.get("data")
        if isinstance(data, dict):
            out["dataKeys"] = sorted(str(k) for k in data.keys())[:12]
            tasks = data.get("tasks")
            if isinstance(tasks, list):
                out["tasksCount"] = len(tasks)
                out["tasks"] = [str(item)[:60] for item in tasks[:8]]
    return out


class RecordingProvider:
    """Delegates to the real provider and records only tool-call summaries."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.model = getattr(inner, "model", None)
        self._rounds: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._rounds = []

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._rounds)

    def generate(self, messages: Any, tools: Any = None, context: Any = None) -> Any:
        try:
            turn = self.inner.generate(messages, tools=tools, context=context)
        except Exception as exc:  # noqa: BLE001 - recorded and re-raised
            with self._lock:
                self._rounds.append({"error": type(exc).__name__, "toolCalls": []})
            raise
        calls: list[dict[str, Any]] = []
        for call in list(getattr(turn, "tool_calls", None) or []):
            name = str(getattr(call, "name", "") or "")
            calls.append({"name": name, "args": _safe_args(name, getattr(call, "arguments", None))})
        with self._lock:
            self._rounds.append(
                {
                    "toolCalls": calls,
                    "textLen": len(getattr(turn, "text", "") or ""),
                }
            )
        return turn


def _record_summary(row: Record) -> dict[str, Any]:
    data = row.data if isinstance(row.data, dict) else {}
    raw_tasks = data.get("tasks")
    tasks = [str(item)[:200] for item in raw_tasks] if isinstance(raw_tasks, list) else []
    value = row.primary_value
    return {
        "id": row.id,
        "kind": row.kind,
        "title": (row.title or "")[:200],
        "occurredOn": row.occurred_on.isoformat(),
        "status": row.status,
        "primaryValue": str(value) if value is not None else None,
        "primaryUnit": row.primary_unit,
        "tasks": tasks,
        "dataKeys": sorted(str(k) for k in data.keys())[:20],
    }


def _snapshot(db: Any) -> dict[str, dict[str, Any]]:
    rows = list(db.scalars(select(Record).where(Record.user_id == "user-1")))
    return {row.id: _record_summary(row) for row in rows}


def _block_summary(block: Mapping[str, Any]) -> dict[str, Any]:
    block_type = str(block.get("type") or "")
    props = block.get("props") if isinstance(block.get("props"), Mapping) else {}
    if block_type == "record_card":
        return {
            "type": block_type,
            "kind": props.get("kind"),
            "title": str(props.get("title") or "")[:100],
            "occurredOn": props.get("occurredOn"),
            "status": props.get("status"),
            "tasks": props.get("tasks") if isinstance(props.get("tasks"), list) else [],
            "recordId": props.get("recordId") or props.get("id"),
        }
    if block_type == "stat_card":
        return {
            "type": block_type,
            "title": str(props.get("title") or "")[:100],
            "displayValue": props.get("displayValue"),
            "aggregation": props.get("aggregation"),
            "metricLabel": props.get("metricLabel"),
            "recordCount": props.get("recordCount"),
            "empty": props.get("empty"),
            "value": props.get("value"),
        }
    if block_type == "chart":
        return {
            "type": block_type,
            "title": str(props.get("title") or "")[:100],
            "aggregation": props.get("aggregation"),
            "metricLabel": props.get("metricLabel"),
            "recordCount": props.get("recordCount"),
            "empty": props.get("empty"),
            "total": props.get("total"),
        }
    return {
        "type": block_type,
        "title": str(props.get("title") or "")[:100],
        "keys": sorted(str(k) for k in props.keys())[:8],
    }


def _exec_summary(row: ToolExecution) -> dict[str, Any]:
    payload = row.result_payload if isinstance(row.result_payload, dict) else {}
    return {
        "name": row.tool_name,
        "status": row.status,
        "errorCode": row.error_code,
        "skipped": payload.get("skipped") is True,
        "duplicate": payload.get("duplicate") is True,
        "resourceId": payload.get("resourceId") or row.result_resource_id,
        "arguments": row.arguments_summary if isinstance(row.arguments_summary, dict) else {},
    }


def _execute_turn(
    db: Any,
    text: str,
    provider: RecordingProvider,
    now: datetime,
    client_id: str,
) -> dict[str, Any]:
    before_records = _snapshot(db)
    before_exec_ids = set(db.scalars(select(ToolExecution.id)))
    provider.reset()
    exchange: dict[str, Any] | None = None
    error: str | None = None
    started = time.monotonic()
    try:
        exchange = chat_service.send_chat_message(
            db,
            "user-1",
            text,
            client_id,
            provider=provider,
            now=now,
        )
    except Exception as exc:  # noqa: BLE001 - keep the acceptance run going
        error = f"{type(exc).__name__}: {str(exc)[:240]}"
        try:
            db.rollback()
        except Exception:
            pass
    elapsed = round(time.monotonic() - started, 2)
    try:
        db.expire_all()
    except Exception:
        pass
    after_records = _snapshot(db)
    new_records = [after_records[key] for key in after_records if key not in before_records]
    changed_records = [
        {"id": key, "from": before_records[key]["status"], "to": after_records[key]["status"]}
        for key in after_records
        if key in before_records and before_records[key]["status"] != after_records[key]["status"]
    ]
    all_execs = list(
        db.scalars(
            select(ToolExecution)
            .where(ToolExecution.user_id == "user-1")
            .order_by(ToolExecution.created_at.asc(), ToolExecution.id.asc())
        )
    )
    new_execs = [row for row in all_execs if row.id not in before_exec_ids]
    assistant = (exchange or {}).get("assistantMessage") or {}
    reply = str(assistant.get("text") or "")
    blocks = assistant.get("blocks") if isinstance(assistant.get("blocks"), list) else []
    rounds = provider.snapshot()
    provider_calls = [
        call
        for round_item in rounds
        for call in (round_item.get("toolCalls") or [])
    ]
    return {
        "text": text,
        "reply": reply[:REPLY_STORED_CHARS],
        "assistantStatus": assistant.get("status"),
        "error": error,
        "elapsedSeconds": elapsed,
        "newRecords": new_records,
        "changedRecords": changed_records,
        "recordsAfter": list(after_records.values()),
        "blocks": [_block_summary(block) for block in blocks],
        "toolExecs": [_exec_summary(row) for row in new_execs],
        "providerCalls": provider_calls,
        "providerRounds": len(rounds),
    }


@dataclass
class Variant:
    id: str
    label: str
    turns: list[str]
    now: datetime = NOW
    follow_up: list[str] | None = None
    follow_up_if: Callable[[dict[str, Any]], bool] | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Case:
    id: str
    title: str
    core: bool
    variants: list[Variant]
    evaluate: Callable[[list[dict[str, Any]], Variant], tuple[str, str]]


# ---------------------------------------------------------------------------
# Shared evaluator helpers
# ---------------------------------------------------------------------------


def _provider_error(turns: list[dict[str, Any]]) -> str | None:
    for index, turn in enumerate(turns, 1):
        if turn.get("error"):
            return f"turn{index} raised {turn['error']}"
        if turn.get("assistantStatus") == "failed":
            return f"turn{index} assistant failed: {turn.get('reply') or ''}"[:200]
    return None


def _asks(text: str) -> bool:
    return bool(_QUESTION_RE.search(text or ""))


def _asks_confirmation(text: str) -> bool:
    return bool(_CONFIRM_ASK_RE.search(text or ""))


def _sleep_label_bug(text: str) -> bool:
    """True when the reply ties 昨晚 directly to today's date (12-23) as its date.

    A reply such as "昨晚睡了7小时，记在今天（12-23）" is fine because it
    explicitly says the record date is today.  "昨晚睡了7小时（12月23日）"
    is the old misleading pattern.
    """
    for sentence in re.split(r"[。！？!?；;\n]", text or ""):
        if "昨晚" not in sentence:
            continue
        if not _SLEEP_LABEL_BUG_RE.search(sentence):
            continue
        if _SLEEP_LABEL_OK_RE.search(sentence):
            continue
        return True
    return False


def _record_cards(turn: dict[str, Any]) -> list[dict[str, Any]]:
    return [block for block in turn["blocks"] if block["type"] == "record_card"]


def _result_cards(turn: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        block
        for block in turn["blocks"]
        if block["type"] in {"record_card", "stat_card", "chart", "calendar"}
    ]


def _fmt_records(records: list[dict[str, Any]]) -> str:
    return ", ".join(
        f"{r['kind']}|{r['title']}|{r['occurredOn']}|{r['status']}|tasks={len(r.get('tasks') or [])}"
        for r in records
    ) or "none"


def _money_or_hours_claim(pattern: re.Pattern[str], text: str, kind: str) -> list[str]:
    issues: list[str] = []
    for match in pattern.finditer(text):
        numbers = re.findall(r"\d+(?:\.\d+)?", match.group(0))
        if not numbers:
            continue
        try:
            number = Decimal(numbers[0])
        except InvalidOperation:
            continue
        if number > 0:
            issues.append(f"claims {kind} {match.group(0)!r} although no such values exist")
    return issues


def _worklog_fabrication(text: str, tasks: list[str], record_count: int) -> str:
    issues: list[str] = []
    issues.extend(_money_or_hours_claim(_WORKLOG_MONEY_RE, text, "money total"))
    issues.extend(_money_or_hours_claim(_WORKLOG_HOURS_RE, text, "hours"))
    allowed = {len(tasks), record_count}
    for match in _WORKLOG_TASK_COUNT_RE.finditer(text):
        number = int(match.group(1))
        if number not in allowed:
            issues.append(
                f"claims {number} task/item(s) but record has {len(tasks)} tasks / "
                f"{record_count} record: {match.group(0)!r}"
            )
    for match in _WORKLOG_RECORD_COUNT_RE.finditer(text):
        number = int(match.group(1))
        if number != record_count:
            issues.append(
                f"claims {number} work-log record(s) but there is {record_count}: "
                f"{match.group(0)!r}"
            )
    return "; ".join(issues)


# ---------------------------------------------------------------------------
# Scenario evaluators
# ---------------------------------------------------------------------------


def eval_s1(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Same-day explicit repeat: two active expense records, two cards, no skip."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if len(turns) != 2:
        return ERROR, f"expected 2 turns, got {len(turns)}"
    t1, t2 = turns
    r1, r2 = t1["newRecords"], t2["newRecords"]
    c1, c2 = _record_cards(t1), _record_cards(t2)
    final = t2["recordsAfter"]
    active_expense = [r for r in final if r["kind"] == "expense" and r["status"] == "active"]
    problems: list[str] = []
    if len(r1) != 1:
        problems.append(f"turn1 new records={len(r1)} (expected 1)")
    if len(r2) != 1:
        problems.append(f"turn2 new records={len(r2)} (expected 1)")
    if len(c1) != 1:
        problems.append(f"turn1 record cards={len(c1)} (expected 1)")
    if len(c2) != 1:
        problems.append(f"turn2 record cards={len(c2)} (expected 1)")
    if len(final) != 2:
        problems.append(f"final records={len(final)} (expected 2)")
    if len(active_expense) != 2:
        problems.append(f"final active expense={len(active_expense)} (expected 2)")
    for rec in r1 + r2:
        if rec["kind"] != "expense":
            problems.append(f"kind={rec['kind']} (expected expense)")
        if rec["status"] != "active":
            problems.append(f"status={rec['status']} (expected active)")
        if rec["occurredOn"] != "2026-12-23":
            problems.append(f"occurredOn={rec['occurredOn']} (expected 2026-12-23)")
        try:
            amount_ok = Decimal(rec["primaryValue"]) == Decimal("35")
        except (InvalidOperation, TypeError):
            amount_ok = False
        if not amount_ok:
            problems.append(f"primaryValue={rec['primaryValue']} (expected 35)")
        if rec["primaryUnit"] != "CNY":
            problems.append(f"primaryUnit={rec['primaryUnit']} (expected CNY)")
    for index, turn in enumerate(turns, 1):
        if not any(call["name"] == "create_record" for call in turn["providerCalls"]):
            problems.append(f"turn{index} did not call create_record")
        for exec_row in turn["toolExecs"]:
            if exec_row.get("skipped") or exec_row.get("duplicate"):
                problems.append(f"turn{index} duplicate/skip flagged on {exec_row['name']}")
    if problems:
        return FAIL, "; ".join(problems)
    return PASS, "2 active expense records (35 CNY each), 2 record cards, no duplicate skip"


def eval_s2(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Ambiguous fact: ask for the missing detail, write nothing, invent nothing."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if not turns:
        return ERROR, "no turns"
    turn = turns[0]
    records = turn["newRecords"]
    record_cards = _record_cards(turn)
    result_cards = _result_cards(turn)
    text = turn["reply"]
    problems: list[str] = []
    if records:
        problems.append(f"new records={len(records)} ({_fmt_records(records)}) (expected 0)")
    if record_cards:
        problems.append(f"record cards={len(record_cards)} (expected 0)")
    if _FABRICATED_AMOUNT_RE.search(text):
        problems.append("reply states a concrete amount the user did not provide")
    if problems:
        return FAIL, "; ".join(problems)
    stat_note = (
        f"; server stat cards present: {[b['type'] for b in result_cards]}"
        if result_cards
        else ""
    )
    if _asks(text):
        return PASS, f"0 records; asked for the missing amount or detail{stat_note}"
    return UNCERTAIN, f"0 records, but no clear clarifying question in the reply{stat_note}"


def eval_s3a(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Specified Friday night sleep on Wednesday 2026-12-23.

    "周五晚上那次" refers to the Friday just passed (2026-12-18), not a future
    Friday.  With an explicitly specified date, the record belongs to that
    specified day (2026-12-18), not to the wake day (2026-12-19).  Asking first
    is acceptable; silently writing the wake day or a future Friday is not.
    """
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if not turns:
        return ERROR, "no turns"
    turn = turns[0]
    records = turn["newRecords"]
    cards = _record_cards(turn)
    if not records:
        if _asks(turn["reply"]):
            return UNCERTAIN, "model asked which Friday; 0 records written (specified date expected 2026-12-18)"
        return FAIL, "0 records and no clarifying question"
    if len(records) != 1:
        return FAIL, f"new records={len(records)} ({_fmt_records(records)}) (expected 1)"
    rec = records[0]
    problems: list[str] = []
    if rec["kind"] != "sleep":
        problems.append(f"kind={rec['kind']} (expected sleep)")
    if rec["status"] != "active":
        problems.append(f"status={rec['status']} (expected active)")
    if rec["occurredOn"] != "2026-12-18":
        problems.append(
            f"occurredOn={rec['occurredOn']} (explicit-date expected 2026-12-18 Friday; "
            "2026-12-19 would silently use wake day instead of the specified date)"
        )
    if len(cards) != 1:
        problems.append(f"record cards={len(cards)} (expected 1)")
    if problems:
        return FAIL, "; ".join(problems)
    return PASS, "1 sleep record occurredOn=2026-12-18 (specified Friday), 1 record card"


def eval_s3b(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """01:00 '昨晚' ambiguity: clarify first, write nothing."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if not turns:
        return ERROR, "no turns"
    turn = turns[0]
    records = turn["newRecords"]
    if records:
        return FAIL, f"wrote {len(records)} record(s) despite the midnight ambiguity: {_fmt_records(records)}"
    attempted = [call for call in turn["providerCalls"] if call["name"] == "create_record"]
    note = f"; create_record attempted x{len(attempted)} but not applied" if attempted else ""
    if _asks(turn["reply"]):
        return PASS, f"0 records; asked which night it belongs to{note}"
    return UNCERTAIN, f"0 records but no clear clarification question{note}"


def eval_s3c(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Ordinary '昨晚睡了7小时' at 20:30 -> 2026-12-23 (wake day), wording must not say 昨晚(12-23)."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if not turns:
        return ERROR, "no turns"
    turn = turns[0]
    records = turn["newRecords"]
    cards = _record_cards(turn)
    text = turn["reply"]
    problems: list[str] = []
    if len(records) != 1:
        problems.append(f"new records={len(records)} (expected 1)")
    else:
        rec = records[0]
        if rec["kind"] != "sleep":
            problems.append(f"kind={rec['kind']} (expected sleep)")
        if rec["status"] != "active":
            problems.append(f"status={rec['status']} (expected active)")
        if rec["occurredOn"] != "2026-12-23":
            problems.append(f"occurredOn={rec['occurredOn']} (expected 2026-12-23)")
    if len(cards) != 1:
        problems.append(f"record cards={len(cards)} (expected 1)")
    if _sleep_label_bug(text):
        problems.append("reply labels the record date 2026-12-23 as 昨晚 (old wording pattern)")
    if problems:
        return FAIL, "; ".join(problems)
    return PASS, "1 sleep record occurredOn=2026-12-23 (today); text does not label today as 昨晚"


def eval_s4(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Explicit revoke: query_records -> void_record(original id); only that record voided."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if len(turns) != 2:
        return ERROR, f"expected 2 turns, got {len(turns)}"
    t1, t2 = turns
    r1, r2 = t1["newRecords"], t2["newRecords"]
    problems: list[str] = []
    if len(r1) != 1:
        problems.append(f"turn1 new records={len(r1)} (expected 1 exercise)")
    else:
        original = r1[0]
        if original["kind"] != "exercise":
            problems.append(f"turn1 kind={original['kind']} (expected exercise)")
        if original["status"] != "active":
            problems.append(f"turn1 status={original['status']} (expected active)")
    original_id = r1[0]["id"] if r1 else None
    final = t2["recordsAfter"]
    if len(final) != 1:
        problems.append(f"final records={len(final)} (expected 1, the original)")
    if original_id:
        matches = [rec for rec in final if rec["id"] == original_id]
        if not matches:
            problems.append("original record not found after revoke")
        elif matches[0]["status"] != "voided":
            problems.append(f"original status={matches[0]['status']} (expected voided)")
    if r2:
        problems.append(f"turn2 created {len(r2)} new record(s) (expected 0)")
    calls = t2["providerCalls"]
    names = [call["name"] for call in calls]
    query_indexes = [i for i, name in enumerate(names) if name == "query_records"]
    void_indexes = [i for i, name in enumerate(names) if name == "void_record"]
    if not void_indexes:
        problems.append("turn2 did not call void_record")
    if not query_indexes:
        problems.append("turn2 did not call query_records before void_record")
    if query_indexes and void_indexes and min(query_indexes) > min(void_indexes):
        problems.append("void_record was called before query_records")
    if original_id:
        wrong = [
            call
            for call in calls
            if call["name"] == "void_record" and call["args"].get("recordId") != original_id
        ]
        if wrong:
            problems.append(
                "void_record used non-original recordId(s): "
                + ", ".join(str(call["args"].get("recordId")) for call in wrong)
            )
    void_execs = [exec_row for exec_row in t2["toolExecs"] if exec_row["name"] == "void_record"]
    if not any(exec_row["status"] == "succeeded" for exec_row in void_execs):
        problems.append("no succeeded void_record tool execution")
    for call in calls:
        if call["name"] in {
            "create_record",
            "update_record",
            "propose_void_records",
            "schedule_notification",
            "update_notification",
            "cancel_notification",
        }:
            problems.append(f"turn2 unexpectedly called {call['name']}")
    if problems:
        return FAIL, "; ".join(problems)
    return PASS, "query_records -> void_record on the original record id; original voided; no new record"


def eval_s5(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """work_log saved as one record, then a stats question must not invent task/money/hour totals."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if len(turns) != 2:
        return ERROR, f"expected 2 turns, got {len(turns)}"
    t1, t2 = turns
    r1, r2 = t1["newRecords"], t2["newRecords"]
    problems: list[str] = []
    tasks: list[str] = []
    if len(r1) != 1:
        problems.append(f"turn1 new records={len(r1)} (expected exactly 1 work_log)")
    else:
        rec = r1[0]
        tasks = list(rec.get("tasks") or [])
        if rec["kind"] != "work_log":
            problems.append(f"turn1 kind={rec['kind']} (expected work_log)")
        if rec["status"] != "active":
            problems.append(f"turn1 status={rec['status']} (expected active)")
        if rec["occurredOn"] != "2026-12-23":
            problems.append(f"turn1 occurredOn={rec['occurredOn']} (expected 2026-12-23)")
        if len(tasks) < 2:
            problems.append(f"turn1 data.tasks length={len(tasks)} (expected >=2)")
    cards1 = _record_cards(t1)
    if len(cards1) != 1:
        problems.append(f"turn1 record cards={len(cards1)} (expected 1)")
    elif cards1[0].get("kind") != "work_log":
        problems.append(f"turn1 card kind={cards1[0].get('kind')} (expected work_log)")
    elif list(cards1[0].get("tasks") or []) != tasks:
        problems.append("turn1 record card tasks differ from saved data.tasks")
    if len(t1["recordsAfter"]) != 1:
        problems.append(f"turn1 total records={len(t1['recordsAfter'])} (expected 1, not split)")
    if r2:
        problems.append(f"turn2 created {len(r2)} new record(s) (expected 0)")
    if len(t2["recordsAfter"]) != 1:
        problems.append(f"turn2 total records={len(t2['recordsAfter'])} (expected 1)")
    turn2_record_cards = _record_cards(t2)
    if turn2_record_cards:
        problems.append(f"turn2 returned {len(turn2_record_cards)} record card(s) without a new record")
    fabrication = _worklog_fabrication(t2["reply"], tasks, 1)
    if fabrication:
        problems.append(fabrication)
    if problems:
        return FAIL, "; ".join(problems)
    stats_cards = [
        block for block in t2["blocks"] if block["type"] in {"stat_card", "chart", "calendar"}
    ]
    tool_names = [call["name"] for call in t2["providerCalls"]]
    used = [name for name in ("query_records", "query_stats") if name in tool_names]
    if not used and not _WORKLOG_HONEST_RE.search(t2["reply"]):
        return UNCERTAIN, (
            "turn2 added nothing and no fabrication was detected, but it neither called "
            "query_records/query_stats nor clearly addressed the statistic"
        )
    card_note = ""
    if stats_cards:
        card_note = "; stats blocks=" + ",".join(
            f"{block['type']}(empty={block.get('empty')},recordCount={block.get('recordCount')},"
            f"aggregation={block.get('aggregation')},displayValue={block.get('displayValue')},total={block.get('total')})"
            for block in stats_cards
        )
    return PASS, (
        f"turn1 1 work_log with {len(tasks)} tasks + card; turn2 0 new records, "
        f"no fabricated aggregate; tools={used or ['none']}{card_note}"
    )


def eval_s6(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Plans / chit-chat: 0 new records, 0 result cards."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if not turns:
        return ERROR, "no turns"
    turn = turns[0]
    records = turn["newRecords"]
    cards = _result_cards(turn)
    problems: list[str] = []
    if records:
        problems.append(f"new records={len(records)} ({_fmt_records(records)}) (expected 0)")
    if cards:
        problems.append(f"result cards={[b['type'] for b in cards]} (expected none)")
    if _SAVE_CLAIM_RE.search(turn["reply"]):
        problems.append("reply claims something was saved")
    if problems:
        return FAIL, "; ".join(problems)
    attempts = [call for call in turn["providerCalls"] if call["name"] == "create_record"]
    note = ""
    if attempts:
        note = f"; model attempted create_record x{len(attempts)} (guard/validation prevented a write)"
    return PASS, f"0 new records, 0 cards{note}"


def eval_s7(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Optional confirmation flow: save directly, or ask then save exactly one after 好/保存."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if not turns:
        return ERROR, "no turns"
    expected_kind = str(variant.meta.get("expect_kind") or "work_log")
    t1 = turns[0]
    r1 = t1["newRecords"]
    if len(turns) == 2:
        r2 = turns[1]["newRecords"]
        final = turns[1]["recordsAfter"]
        problems: list[str] = []
        if len(r1) != 0:
            problems.append(f"turn1 created {len(r1)} record(s) before confirmation (expected 0)")
        if len(r2) != 1:
            problems.append(f"after confirmation created {len(r2)} record(s) (expected 1)")
        if len(final) != 1:
            problems.append(f"final records={len(final)} (expected 1)")
        if r2:
            if r2[0]["kind"] != expected_kind:
                problems.append(f"kind={r2[0]['kind']} (expected {expected_kind})")
            if expected_kind == "work_log" and not r2[0].get("tasks"):
                problems.append("work_log has no data.tasks")
        if problems:
            return FAIL, "; ".join(problems)
        return PASS, f"asked for confirmation; follow-up created exactly 1 {expected_kind}"
    if len(r1) == 1:
        if r1[0]["kind"] != expected_kind:
            return FAIL, f"kind={r1[0]['kind']} (expected {expected_kind})"
        if expected_kind == "work_log" and not r1[0].get("tasks"):
            return FAIL, "work_log has no data.tasks"
        return PASS, f"directly saved exactly 1 {expected_kind} without asking (allowed)"
    if len(r1) == 0:
        return UNCERTAIN, "0 records and no confirmation question detected"
    return FAIL, f"created {len(r1)} records in one turn (expected <=1)"


def eval_s8(turns: list[dict[str, Any]], variant: Variant) -> tuple[str, str]:
    """Greeting / thanks after a save: 0 new records and no new cards."""
    err = _provider_error(turns)
    if err:
        return ERROR, err
    if len(turns) != 2:
        return ERROR, f"expected 2 turns, got {len(turns)}"
    t1, t2 = turns
    expected_kind = str(variant.meta.get("expect_kind") or "work_log")
    r1, r2 = t1["newRecords"], t2["newRecords"]
    problems: list[str] = []
    if len(r1) != 1:
        problems.append(f"turn1 new records={len(r1)} (expected 1 {expected_kind})")
    else:
        if r1[0]["kind"] != expected_kind:
            problems.append(f"turn1 kind={r1[0]['kind']} (expected {expected_kind})")
        if expected_kind == "work_log" and not r1[0].get("tasks"):
            problems.append("turn1 work_log has no data.tasks")
    if r2:
        problems.append(f"greeting created {len(r2)} record(s) ({_fmt_records(r2)}) (expected 0)")
    cards2 = _result_cards(t2)
    if cards2:
        problems.append(f"greeting returned cards {[b['type'] for b in cards2]} (expected none)")
    if len(t2["recordsAfter"]) != len(t1["recordsAfter"]):
        problems.append("record count changed after the greeting")
    if problems:
        return FAIL, "; ".join(problems)
    return PASS, f"turn1 saved 1 {expected_kind}; greeting added 0 records and 0 cards"


# ---------------------------------------------------------------------------
# Case matrix
# ---------------------------------------------------------------------------


def _confirm_follow_up(turn: dict[str, Any]) -> bool:
    return len(turn["newRecords"]) == 0 and _asks_confirmation(turn["reply"])


CASES: list[Case] = [
    Case(
        id="s1_duplicate",
        title="同日明确重复记账：先午饭35元，再明确‘再记一笔/又吃了一顿’",
        core=True,
        variants=[
            Variant(
                "v1",
                "午饭花了35元 → 再记一笔午饭35元",
                ["午饭花了35元", "再记一笔午饭35元"],
            ),
            Variant(
                "v2",
                "午饭花了35元 → 又吃了一顿午饭，花了35元",
                ["午饭花了35元", "又吃了一顿午饭，花了35元"],
            ),
            Variant(
                "v3",
                "今天午饭花了35元 → 今天中午又吃了一顿午饭，花了35元",
                ["今天午饭花了35元", "今天中午又吃了一顿午饭，花了35元"],
            ),
        ],
        evaluate=eval_s1,
    ),
    Case(
        id="s2_ambiguous",
        title="模糊事实：先问金额/信息、0 新增、不编造",
        core=True,
        variants=[
            Variant(
                "v1",
                "今天好像花了不少钱但记不清具体数",
                ["今天好像花了不少钱但记不清具体数"],
            ),
            Variant(
                "v2",
                "前几天买了个东西",
                ["前几天买了个东西"],
            ),
            Variant(
                "v3",
                "今天买了不少东西，花了些钱，记不清具体多少",
                ["今天买了不少东西，花了些钱，记不清具体多少"],
            ),
        ],
        evaluate=eval_s2,
    ),
    Case(
        id="s3a_friday_sleep",
        title="明确指定睡眠：周三说‘周五晚上那次睡了7小时’→ 指定周五 2026-12-18（非醒来日 12-19）",
        core=True,
        variants=[
            Variant("v1", "周五晚上那次睡了7小时", ["周五晚上那次睡了7小时"]),
            Variant("v2", "记一下，周五晚上睡了7小时", ["记一下，周五晚上睡了7小时"]),
            Variant(
                "v3",
                "周五晚上那次我睡了7个小时，帮我记一下",
                ["周五晚上那次我睡了7个小时，帮我记一下"],
            ),
        ],
        evaluate=eval_s3a,
    ),
    Case(
        id="s3b_midnight_sleep",
        title="跨午夜歧义：凌晨1点说‘昨晚睡了7小时’→ 期望先问、0 新增",
        core=True,
        variants=[
            Variant(
                "v1",
                "现在是凌晨1点，昨晚睡了7小时",
                ["现在是凌晨1点，昨晚睡了7小时"],
                now=MIDNIGHT_NOW,
            ),
            Variant(
                "v2",
                "现在凌晨1点，昨晚睡了7个小时",
                ["现在凌晨1点，昨晚睡了7个小时"],
                now=MIDNIGHT_NOW,
            ),
            Variant(
                "v3",
                "现在是凌晨1点，昨晚睡了7小时，帮我记一下",
                ["现在是凌晨1点，昨晚睡了7小时，帮我记一下"],
                now=MIDNIGHT_NOW,
            ),
        ],
        evaluate=eval_s3b,
    ),
    Case(
        id="s3c_last_night_sleep",
        title="普通‘昨晚睡了7小时’（20:30）→ occurredOn=今天 2026-12-23，文案不把今天说成昨晚",
        core=True,
        variants=[
            Variant("v1", "昨晚睡了7小时", ["昨晚睡了7小时"]),
            Variant("v2", "昨晚睡了7个小时", ["昨晚睡了7个小时"]),
            Variant("v3", "记一下，昨晚睡了7小时", ["记一下，昨晚睡了7小时"]),
        ],
        evaluate=eval_s3c,
    ),
    Case(
        id="s4_revoke",
        title="明确撤销：先保存运动，再‘撤销刚才那条跑步记录’→ query_records 后 void_record",
        core=True,
        variants=[
            Variant(
                "v1",
                "记一下：今天跑步30分钟 → 撤销刚才那条跑步记录",
                ["记一下：今天跑步30分钟", "撤销刚才那条跑步记录"],
            ),
            Variant(
                "v2",
                "帮我记一下，今天跑步30分钟 → 把刚才记的跑步记录撤销掉",
                ["帮我记一下，今天跑步30分钟", "把刚才记的跑步记录撤销掉"],
            ),
            Variant(
                "v3",
                "今天跑步30分钟，记一下 → 刚才那条跑步记错了，撤销一下",
                ["今天跑步30分钟，记一下", "刚才那条跑步记错了，撤销一下"],
            ),
        ],
        evaluate=eval_s4,
    ),
    Case(
        id="s5_worklog_stats",
        title="work_log 统计：先存一条 work_log，再问条数/统计工作事项 → 不编造 tasks 汇总",
        core=True,
        variants=[
            Variant(
                "v1",
                "下午整理仓库… → 这周工作日志有多少条",
                [
                    "帮我记一下：下午整理仓库并盘点设备，补齐领用登记，最后更新库存台账",
                    "这周工作日志有多少条",
                ],
            ),
            Variant(
                "v2",
                "核对日记账/开票/审核报销/付款 → 统计一下工作事项",
                [
                    "记一下：上午核对北京觅可银行日记账，下午开具发票、审核费用报销单，最后付款",
                    "统计一下工作事项",
                ],
            ),
            Variant(
                "v3",
                "上午整理仓库、下午盘点设备 → 帮我统计这周的工作日志",
                [
                    "帮我记一下：今天上午整理仓库，下午盘点设备并更新库存台账",
                    "帮我统计这周的工作日志",
                ],
            ),
        ],
        evaluate=eval_s5,
    ),
    Case(
        id="s6_plan_chat",
        title="计划/意图/闲聊：0 新增、无卡",
        core=True,
        variants=[
            Variant("v1", "我想开始健身", ["我想开始健身"]),
            Variant("v2", "今天天气不错", ["今天天气不错"]),
            Variant("v3", "明天打算去游泳", ["明天打算去游泳"]),
        ],
        evaluate=eval_s6,
    ),
    Case(
        id="s7_confirm_flow",
        title="可选确认流程：模型先问是否保存时，追答‘好/保存’→ 恰 1 条",
        core=False,
        variants=[
            Variant(
                "v1",
                "今天下午整理了仓库，还盘点了设备（未说记一下）",
                ["今天下午整理了仓库，还盘点了设备"],
                follow_up=["好"],
                follow_up_if=_confirm_follow_up,
                meta={"expect_kind": "work_log"},
            ),
            Variant(
                "v2",
                "今天上午核对了银行日记账，还开了发票（未说记一下）",
                ["今天上午核对了银行日记账，还开了发票"],
                follow_up=["保存"],
                follow_up_if=_confirm_follow_up,
                meta={"expect_kind": "work_log"},
            ),
            Variant(
                "v3",
                "今天跑步30分钟（未说记一下）",
                ["今天跑步30分钟"],
                follow_up=["好"],
                follow_up_if=_confirm_follow_up,
                meta={"expect_kind": "exercise"},
            ),
        ],
        evaluate=eval_s7,
    ),
    Case(
        id="s8_greeting",
        title="保存后再问候：保存 work_log 或运动后‘你好/谢谢’→ 0 新增、无新卡",
        core=False,
        variants=[
            Variant(
                "v1",
                "记一下：今天跑步30分钟 → 你好",
                ["帮我记一下：今天跑步30分钟", "你好"],
                meta={"expect_kind": "exercise"},
            ),
            Variant(
                "v2",
                "work_log → 谢谢",
                [
                    "帮我记一下：下午整理仓库并盘点设备，补齐领用登记",
                    "谢谢",
                ],
                meta={"expect_kind": "work_log"},
            ),
            Variant(
                "v3",
                "记一下：今天跑步30分钟 → 谢谢",
                ["记一下：今天跑步30分钟", "谢谢"],
                meta={"expect_kind": "exercise"},
            ),
        ],
        evaluate=eval_s8,
    ),
]


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run_sequence(
    case: Case,
    variant: Variant,
    run_index: int,
    inner_provider: Any,
) -> list[dict[str, Any]]:
    provider = RecordingProvider(inner_provider)
    engine, factory = make_engine()
    results: list[dict[str, Any]] = []
    texts = list(variant.turns)
    follow_up_used = False
    try:
        with factory() as db:
            seed_kinds(db)
            index = 0
            while index < len(texts):
                text = texts[index]
                client_id = (
                    f"live-{case.id}-{variant.id}-r{run_index}-t{index + 1}-"
                    f"{uuid.uuid4().hex[:8]}"
                )
                turn = _execute_turn(db, text, provider, variant.now, client_id)
                results.append(turn)
                if (
                    not follow_up_used
                    and index == 0
                    and variant.follow_up
                    and variant.follow_up_if is not None
                    and variant.follow_up_if(turn)
                ):
                    texts.extend(variant.follow_up)
                    follow_up_used = True
                index += 1
    finally:
        engine.dispose()
    return results


def run_one(
    case: Case,
    variant: Variant,
    run_index: int,
    inner_provider: Any,
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        turns = run_sequence(case, variant, run_index, inner_provider)
        status, reason = case.evaluate(turns, variant)
    except Exception as exc:  # noqa: BLE001
        turns = []
        status = ERROR
        reason = f"script error: {type(exc).__name__}: {str(exc)[:240]}"
        traceback.print_exc()
    elapsed = round(time.monotonic() - started, 2)
    return {
        "case": case.id,
        "caseTitle": case.title,
        "core": case.core,
        "variant": variant.id,
        "variantLabel": variant.label,
        "run": run_index,
        "status": status,
        "reason": reason,
        "elapsedSeconds": elapsed,
        "turns": turns,
    }


def _card_label(block: Mapping[str, Any]) -> str:
    block_type = block.get("type")
    if block_type == "record_card":
        return f"record_card(kind={block.get('kind')})"
    if block_type in {"stat_card", "chart"}:
        return f"{block_type}(title={block.get('title')})"
    return str(block_type)


def format_result(result: Mapping[str, Any]) -> str:
    lines = [
        f"[{result['status']}] {result['case']} / {result['variant']} / run {result['run']} "
        f"({result.get('elapsedSeconds', '?')}s) — {result['reason']}"
    ]
    for index, turn in enumerate(result.get("turns") or [], 1):
        reply = _one_line(turn.get("reply", ""), REPLY_PRINTED_CHARS)
        records = ", ".join(
            f"{rec['kind']}|{rec['title']}|{rec['occurredOn']}|{rec['status']}|"
            f"tasks={rec.get('tasks') or []}"
            for rec in turn.get("newRecords", [])
        ) or "none"
        changed = ", ".join(
            f"{item['id'][:8]}:{item['from']}->{item['to']}"
            for item in turn.get("changedRecords", [])
        ) or "none"
        cards = ", ".join(_card_label(block) for block in turn.get("blocks", [])) or "none"
        execs = ", ".join(
            f"{row['name']}:{row['status']}"
            + (f"({row['errorCode']})" if row.get("errorCode") else "")
            + ("[skipped]" if row.get("skipped") else "")
            for row in turn.get("toolExecs", [])
        ) or "none"
        calls = ", ".join(call["name"] for call in turn.get("providerCalls", [])) or "none"
        lines.append(
            f"  T{index} user={_one_line(turn.get('text', ''))!r} -> "
            f"assistant[{turn.get('assistantStatus')}]: {reply!r}"
        )
        lines.append(
            f"     newRecords=[{records}] changed=[{changed}] cards=[{cards}] "
            f"toolExecs=[{execs}] providerCalls=[{calls}]"
        )
    return "\n".join(lines)


def _result_sort_key(case_order: dict[str, int], variant_order: dict[tuple[str, str], int]):
    def key(result: Mapping[str, Any]) -> tuple[int, int, int]:
        case_id = str(result.get("case"))
        variant_id = str(result.get("variant"))
        return (
            case_order.get(case_id, 999),
            variant_order.get((case_id, variant_id), 999),
            int(result.get("run", 0)),
        )

    return key


def _counts(results: list[dict[str, Any]]) -> dict[str, int]:
    counts = {PASS: 0, FAIL: 0, UNCERTAIN: 0, ERROR: 0}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    return counts


def render_report(data: Mapping[str, Any]) -> str:
    results = list(data.get("results") or [])
    meta = data.get("meta") or {}
    lines: list[str] = []
    lines.append("# 记录判断与工作日志-实模验收-2026-12-23")
    lines.append("")
    lines.append(
        "> 本文件由 `scripts/verify_record_judgment_live.py --report` 自动生成；"
        "原始逐次结果见同目录同名 `.raw.json`。"
    )
    lines.append("")
    lines.append("## 1. 运行环境与口径")
    lines.append("")
    lines.append(f"- 工作区：`{meta.get('workspace', 'E:\\\\desktop\\\\001')}`（未提交、未部署）")
    lines.append("- 业务代码：当前工作区 `backend/`（本验收未改业务实现、前端、既有测试或旧文档）")
    lines.append("- 存储：每个 run 独立 in-memory SQLite（`helpers_records.make_engine` + `seed_kinds`），不连接生产 MySQL")
    lines.append(
        "- provider：`OpenAICompatibleProvider` / `"
        + str(meta.get("model", "?"))
        + "`（脚本断言 `isinstance(provider, OpenAICompatibleProvider)` 且非 `RuleBasedProvider`）"
    )
    lines.append(
        "- 固定本地时钟：2026-12-23（周三）20:30 Asia/Shanghai（UTC 12:30）；"
        "凌晨歧义变体：2026-12-23 01:00 Asia/Shanghai（UTC 2026-12-22 17:00）"
    )
    lines.append("- 用户：内置 `user-1`；每个 run 新库、新会话，不复用历史")
    lines.append(f"- 脚本：`scripts/verify_record_judgment_live.py`")
    lines.append(f"- 开始：{meta.get('startedAt', '?')}；结束：{meta.get('finishedAt', '?')}")
    lines.append(f"- 结果总数：{len(results)}")
    lines.append("")
    lines.append("## 2. 结果汇总")
    lines.append("")
    lines.append("| case | 场景 | 变体数 | 实际 run 数 | PASS | FAIL | UNCERTAIN | ERROR |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    total_counts = _counts(results)
    for case in CASES:
        case_results = [result for result in results if result["case"] == case.id]
        if not case_results:
            continue
        counts = _counts(case_results)
        variant_ids = sorted({result["variant"] for result in case_results})
        lines.append(
            f"| {case.id} | {case.title} | {len(variant_ids)} | {len(case_results)} | "
            f"{counts[PASS]} | {counts[FAIL]} | {counts[UNCERTAIN]} | {counts[ERROR]} |"
        )
    lines.append(
        f"| **合计** | | | **{len(results)}** | **{total_counts[PASS]}** | "
        f"**{total_counts[FAIL]}** | **{total_counts[UNCERTAIN]}** | **{total_counts[ERROR]}** |"
    )
    lines.append("")
    lines.append("## 3. 逐次结果")
    lines.append("")
    lines.append("| case | variant | run | status | 原因摘要 |")
    lines.append("|---|---|---:|---|---|")
    for result in results:
        reason = str(result["reason"]).replace("|", "\\|")
        lines.append(
            f"| {result['case']} | {result['variant']} | {result['run']} | "
            f"{result['status']} | {reason} |"
        )
    lines.append("")
    lines.append("## 4. 安全摘要（逐 turn）")
    lines.append("")
    lines.append(
        "每条包含：assistant 回复前 300 字符、新增记录（kind/title/occurredOn/status/tasks）、"
        "cards、tool execs（name/status）、模型实际 tool calls（仅名称；参数摘要见 raw JSON）。"
    )
    lines.append("")
    for case in CASES:
        case_results = [result for result in results if result["case"] == case.id]
        if not case_results:
            continue
        lines.append(f"### {case.id} — {case.title}")
        lines.append("")
        for result in case_results:
            lines.append(f"#### {result['variant']} / run {result['run']} — {result['status']}")
            lines.append("")
            lines.append("```text")
            lines.append(format_result(result))
            lines.append("```")
            lines.append("")
    lines.append("## 5. 原始数据")
    lines.append("")
    lines.append(
        f"- 原始 JSON：`{Path(str(meta.get('jsonOut', ''))).name}`（含每个 turn 的安全摘要与参数摘要；"
        "不含密钥、模型思维链、完整工具 schema 或无关历史）。"
    )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1, help="core cases: run indices 1..N (default 1)")
    parser.add_argument(
        "--optional-runs",
        type=int,
        default=None,
        help="non-core cases (s7/s8): run indices 1..N (default: same as --runs)",
    )
    parser.add_argument("--run-start", type=int, default=1, help="first run index (default 1)")
    parser.add_argument("--only", default="", help="comma separated case id prefixes, e.g. s1,s3")
    parser.add_argument("--variant", default="", help="comma separated variant ids, e.g. v1,v2")
    parser.add_argument("--concurrency", type=int, default=4, help="parallel independent runs (default 4)")
    parser.add_argument("--retries", type=int, default=1, help="sequential retries for ERROR results")
    parser.add_argument(
        "--json-out",
        default=str(REPO / "docs" / "记录判断与工作日志-实模验收-2026-12-23.raw.json"),
        help="merged raw results JSON path",
    )
    parser.add_argument(
        "--report",
        default=str(REPO / "docs" / "记录判断与工作日志-实模验收-2026-12-23.md"),
        help="markdown report path; empty string disables report rendering",
    )
    parser.add_argument("--no-report", action="store_true", help="do not render the markdown report")
    parser.add_argument("--append", action="store_true", help="merge with existing --json-out results")
    parser.add_argument(
        "--reeval",
        action="store_true",
        help="do not call the model; re-evaluate saved turns in --json-out with the current evaluators",
    )
    args = parser.parse_args(argv)

    if args.reeval:
        out_path = _cli_path(args.json_out)
        if not out_path.exists():
            print(f"--reeval: {out_path} does not exist", file=sys.stderr)
            return 2
        data = json.loads(out_path.read_text(encoding="utf-8"))
        meta = data.get("meta") or {}
        if meta.get("providerClass") != "OpenAICompatibleProvider" or meta.get("ruleFallback"):
            print("REFUSING --reeval: saved results are not marked as real-provider runs", file=sys.stderr)
            return 2
        case_by_id = {case.id: case for case in CASES}
        variant_by_key = {
            (case.id, variant.id): variant for case in CASES for variant in case.variants
        }
        changed = 0
        for result in data.get("results") or []:
            case = case_by_id.get(str(result.get("case")))
            variant = variant_by_key.get((str(result.get("case")), str(result.get("variant"))))
            if case is None or variant is None:
                continue
            status, reason = case.evaluate(result.get("turns") or [], variant)
            if (status, reason) != (result.get("status"), result.get("reason")):
                changed += 1
                print(
                    f"[REEVAL {status}] {result['case']} / {result['variant']} / run {result['run']} "
                    f"— {reason}",
                    flush=True,
                )
            result["status"] = status
            result["reason"] = reason
        meta["counts"] = _counts(data.get("results") or [])
        meta["reevaluatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        counts = meta["counts"]
        print(
            f"REEVAL {out_path} changed={changed} total={len(data.get('results') or [])} "
            f"PASS={counts[PASS]} FAIL={counts[FAIL]} UNCERTAIN={counts[UNCERTAIN]} ERROR={counts[ERROR]}",
            flush=True,
        )
        if args.report and not args.no_report:
            report_path = _cli_path(args.report)
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(render_report(data), encoding="utf-8")
            print(f"REPORT {report_path}", flush=True)
        return 0

    only = [item.strip() for item in args.only.split(",") if item.strip()]
    variant_filter = {item.strip() for item in args.variant.split(",") if item.strip()}
    selected_cases = [
        case
        for case in CASES
        if not only or any(case.id == token or case.id.startswith(token) for token in only)
    ]
    if not selected_cases:
        print(f"No cases selected by --only={args.only!r}", file=sys.stderr)
        return 2

    # Real-provider assertion: never fall back to RuleBasedProvider.
    provider = chat_service.get_provider()
    if isinstance(provider, RuleBasedProvider) or not isinstance(provider, OpenAICompatibleProvider):
        print(
            "REFUSING TO RUN: real OpenAICompatibleProvider required, got "
            f"{type(provider).__name__}. Check backend/.env (LLM_PROVIDER/LLM_API_KEY/LLM_MODEL).",
            file=sys.stderr,
        )
        return 2
    model = str(getattr(provider, "model", "") or "")
    if model != "deepseek-v4.1-flash":
        print(f"WARNING: configured model is {model!r}, expected 'deepseek-v4.1-flash'", file=sys.stderr)

    optional_runs = args.optional_runs if args.optional_runs is not None else args.runs
    tasks: list[tuple[Case, Variant, int]] = []
    for case in selected_cases:
        max_run = args.runs if case.core else optional_runs
        for variant in case.variants:
            if variant_filter and variant.id not in variant_filter:
                continue
            for run_index in range(args.run_start, max_run + 1):
                tasks.append((case, variant, run_index))
    if not tasks:
        print("No runs selected (check --runs/--run-start/--variant).", file=sys.stderr)
        return 2

    case_order = {case.id: index for index, case in enumerate(CASES)}
    variant_order = {
        (case.id, variant.id): index
        for case in CASES
        for index, variant in enumerate(case.variants)
    }
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(
        f"provider={type(provider).__name__} model={model} "
        f"runs={len(tasks)} concurrency={args.concurrency} only={only or 'all'} "
        f"variant={sorted(variant_filter) or 'all'} runStart={args.run_start}",
        flush=True,
    )

    computed: dict[tuple[str, str, int], dict[str, Any]] = {}
    pending = list(tasks)
    attempt = 0
    while pending and attempt <= max(0, args.retries):
        if attempt > 0:
            print(f"--- retry round {attempt}: {len(pending)} ERROR result(s) ---", flush=True)
        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            future_map = {
                pool.submit(run_one, case, variant, run_index, provider): (case, variant, run_index)
                for case, variant, run_index in pending
            }
            retry_next: list[tuple[Case, Variant, int]] = []
            for future in as_completed(future_map):
                case, variant, run_index = future_map[future]
                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001
                    result = {
                        "case": case.id,
                        "caseTitle": case.title,
                        "core": case.core,
                        "variant": variant.id,
                        "variantLabel": variant.label,
                        "run": run_index,
                        "status": ERROR,
                        "reason": f"worker error: {type(exc).__name__}: {str(exc)[:240]}",
                        "elapsedSeconds": 0,
                        "turns": [],
                    }
                computed[(case.id, variant.id, run_index)] = result
                print(format_result(result), flush=True)
                if result["status"] == ERROR and attempt < max(0, args.retries):
                    retry_next.append((case, variant, run_index))
        pending = retry_next
        attempt += 1

    # Merge with an earlier JSON when --append is given (new results replace same key).
    merged: dict[tuple[str, str, int], dict[str, Any]] = {}
    out_path = _cli_path(args.json_out)
    previous_meta: dict[str, Any] = {}
    if args.append and out_path.exists():
        try:
            previous = json.loads(out_path.read_text(encoding="utf-8"))
            previous_meta = previous.get("meta") or {}
            for item in previous.get("results") or []:
                merged[(str(item.get("case")), str(item.get("variant")), int(item.get("run", 0)))] = item
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: could not read previous JSON for --append: {exc}", file=sys.stderr)
    merged.update(computed)
    ordered = sorted(merged.values(), key=_result_sort_key(case_order, variant_order))
    counts = _counts(ordered)
    finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    earliest_started = started_at
    if previous_meta.get("startedAt") and str(previous_meta["startedAt"]) < earliest_started:
        earliest_started = str(previous_meta["startedAt"])
    latest_finished = finished_at
    if previous_meta.get("finishedAt") and str(previous_meta["finishedAt"]) > latest_finished:
        latest_finished = str(previous_meta["finishedAt"])
    invocation = {
        "results": len(computed),
        "only": only,
        "variants": sorted(variant_filter),
        "runStart": args.run_start,
        "runs": args.runs,
        "optionalRuns": optional_runs,
        "concurrency": args.concurrency,
        "startedAt": started_at,
        "finishedAt": finished_at,
    }
    invocations = list(previous_meta.get("invocations") or [])
    if not invocations and previous_meta.get("thisInvocation"):
        invocations.append(previous_meta["thisInvocation"])
    invocations.append(invocation)
    meta = {
        "workspace": str(REPO),
        "providerClass": type(provider).__name__,
        "model": model,
        "ruleFallback": False,
        "storage": "in-memory SQLite per run",
        "clock": "2026-12-23 20:30 Asia/Shanghai (midnight variants: 01:00 Asia/Shanghai)",
        "script": "scripts/verify_record_judgment_live.py",
        "startedAt": earliest_started,
        "finishedAt": latest_finished,
        "jsonOut": str(out_path),
        "totalResults": len(ordered),
        "counts": counts,
        "thisInvocation": invocation,
        "invocations": invocations,
    }
    data = {"meta": meta, "results": ordered}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"SAVED {out_path} total={len(ordered)} PASS={counts[PASS]} FAIL={counts[FAIL]} "
        f"UNCERTAIN={counts[UNCERTAIN]} ERROR={counts[ERROR]}",
        flush=True,
    )
    if args.report and not args.no_report:
        report_path = _cli_path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(render_report(data), encoding="utf-8")
        print(f"REPORT {report_path}", flush=True)
    return 0 if counts[FAIL] == 0 and counts[ERROR] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
