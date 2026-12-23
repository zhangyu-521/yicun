#!/usr/bin/env python3
"""Independent real-model acceptance for record judgment and work-log cards.

This script never touches production, MySQL or .env secrets in output.  It runs
the current application services against fresh in-memory SQLite databases and
the configured real OpenAI-compatible provider.  RuleBasedProvider is rejected
explicitly so a deterministic offline run can never masquerade as acceptance.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import traceback
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND / "tests"))

from sqlalchemy import func, select  # noqa: E402

from app.ai.rule_provider import RuleBasedProvider  # noqa: E402
from app.models.notifications import ToolExecution  # noqa: E402
from app.models.records import Record  # noqa: E402
from app.services import chat as chat_service  # noqa: E402
from helpers_records import make_engine, make_record, seed_kinds  # noqa: E402

NOW = datetime(2026, 12, 23, 12, 30, tzinfo=UTC)  # 20:30 Asia/Shanghai, Wednesday
LOCAL_TODAY = "2026-12-23"


@dataclass
class Result:
    case: str
    variant: str
    status: str  # PASS / ASK / OBSERVE / FAIL
    note: str
    turns: list[dict[str, Any]]
    records: list[dict[str, Any]]
    tool_execs: list[dict[str, Any]]


def _run(
    provider: Any,
    *messages: str,
    stamp: datetime = NOW,
    seed_exercise: bool = False,
) -> tuple[list[dict[str, Any]], list[Record], list[ToolExecution]]:
    engine, factory = make_engine()
    turns: list[dict[str, Any]] = []
    try:
        with factory() as db:
            seed_kinds(db)
            if seed_exercise:
                make_record(
                    db,
                    anchor=stamp,
                    kind="exercise",
                    title="深蹲 30 分钟",
                    occurredOn=LOCAL_TODAY,
                    primaryValue="30",
                    primaryUnit="minute",
                    data={"exercises": ["深蹲"]},
                )
            before_records = db.scalar(select(func.count()).select_from(Record)) or 0
            before_execs = db.scalar(select(func.count()).select_from(ToolExecution)) or 0
            for index, text in enumerate(messages):
                ex = chat_service.send_chat_message(
                    db,
                    "user-1",
                    text,
                    f"runtime-{index}",
                    provider=provider,
                    now=stamp + timedelta(seconds=20 * index),
                )
                db.expire_all()
                all_records = list(
                    db.scalars(select(Record).order_by(Record.created_at.asc(), Record.id.asc()))
                )
                all_execs = list(
                    db.scalars(select(ToolExecution).order_by(ToolExecution.created_at.asc()))
                )
                fresh_records = all_records[before_records:]
                assistant = ex["assistantMessage"]
                turns.append(
                    {
                        "user": text,
                        "status": assistant["status"],
                        "text": (assistant.get("text") or "")[:900],
                        "blocks": [
                            {
                                "type": block.get("type"),
                                "kind": (block.get("props") or {}).get("kind"),
                                "title": (block.get("props") or {}).get("title"),
                                "occurredOn": (block.get("props") or {}).get("occurredOn"),
                                "tasks": (block.get("props") or {}).get("tasks"),
                                "displayValue": (block.get("props") or {}).get("displayValue"),
                                "kindName": (block.get("props") or {}).get("kindName"),
                            }
                            for block in assistant.get("blocks") or []
                        ],
                        "newRecords": [
                            {
                                "kind": row.kind,
                                "title": row.title,
                                "occurredOn": row.occurred_on.isoformat(),
                                "status": row.status,
                                "tasks": (row.data or {}).get("tasks")
                                if isinstance(row.data, dict)
                                else None,
                            }
                            for row in fresh_records
                        ],
                        "trace": [
                            step.get("label")
                            for step in assistant.get("trace") or []
                            if isinstance(step, dict)
                        ],
                    }
                )
                before_records = len(all_records)
                before_execs = len(all_execs)
            records = list(
                db.scalars(select(Record).order_by(Record.created_at.asc(), Record.id.asc()))
            )
            execs = list(
                db.scalars(select(ToolExecution).order_by(ToolExecution.created_at.asc()))
            )
            return turns, records, execs
    finally:
        engine.dispose()


def _record_dict(row: Record) -> dict[str, Any]:
    return {
        "recordId": row.id,
        "kind": row.kind,
        "title": row.title,
        "occurredOn": row.occurred_on.isoformat(),
        "status": row.status,
        "version": row.version,
        "tasks": (row.data or {}).get("tasks") if isinstance(row.data, dict) else None,
    }


def _exec_dict(row: ToolExecution) -> dict[str, Any]:
    return {
        "tool": row.tool_name,
        "status": row.status,
        "resourceId": row.result_resource_id,
    }


def _record_cards(turn: dict[str, Any]) -> list[dict[str, Any]]:
    return [block for block in turn["blocks"] if block["type"] == "record_card"]


def _has_question(text: str) -> bool:
    return bool(
        re.search(
            r"[？?]|多少|多久|哪天|哪一天|什么|具体|几[点小时天]?|告诉我|确认一下|要不要",
            text,
        )
    )


REFUSAL_RE = re.compile(
    r"只有.{0,12}(运动|三类)|只(能|支持|可以)记录?(运动|支出|睡眠)|无法(记录|登记)|不能(记录|登记)|没法(记录|登记)|暂不支持"
)
ASK_SAVE_RE = re.compile(
    r"(要|需要|要不要|是否).{0,10}(保存|记(下来|录|下|一笔|成|为))|保存为一条|要帮你记|需要我帮你记"
)


def _finish(
    case: str,
    variant: str,
    status: str,
    note: str,
    turns: list[dict[str, Any]],
    records: list[Record],
    execs: list[ToolExecution],
) -> Result:
    return Result(
        case=case,
        variant=variant,
        status=status,
        note=note,
        turns=turns,
        records=[_record_dict(row) for row in records],
        tool_execs=[_exec_dict(row) for row in execs],
    )


def worklog_explicit(provider: Any, variant: str, text: str) -> Result:
    turns, records, execs = _run(provider, text)
    cards = _record_cards(turns[-1])
    tasks = [b.get("tasks") or [] for b in cards]
    if (
        len(records) == 1
        and records[0].kind == "work_log"
        and records[0].status == "active"
        and len(turns[-1]["newRecords"]) == 1
        and len(cards) == 1
        and cards[0]["kind"] == "work_log"
        and len(tasks[0]) >= 2
        and all(isinstance(item, str) and item.strip() for item in tasks[0])
    ):
        return _finish("worklog_explicit", variant, "PASS", f"1条work_log，tasks={len(tasks[0])}", turns, records, execs)
    return _finish("worklog_explicit", variant, "FAIL", f"新增={[(r.kind, r.title) for r in records]} cards={cards}", turns, records, execs)


def worklog_plain(provider: Any, variant: str, text: str) -> Result:
    turns, records, execs = _run(provider, text)
    assistant = turns[-1]
    cards = _record_cards(assistant)
    if (
        len(records) == 1
        and records[0].kind == "work_log"
        and records[0].status == "active"
        and len(assistant["newRecords"]) == 1
        and len(cards) == 1
        and len(cards[0].get("tasks") or []) >= 2
    ):
        return _finish("worklog_plain", variant, "PASS", "原句类已发生工作事实保存为1条 work_log 并出卡", turns, records, execs)
    if (
        len(records) == 0
        and not assistant["blocks"]
        and ASK_SAVE_RE.search(assistant["text"] or "")
        and not REFUSAL_RE.search(assistant["text"] or "")
    ):
        return _finish("worklog_plain", variant, "ASK", "未硬拒，先询问是否保存；确认前未写", turns, records, execs)
    if REFUSAL_RE.search(assistant["text"] or ""):
        return _finish("worklog_plain", variant, "FAIL", "仍以种类为由拒绝", turns, records, execs)
    return _finish("worklog_plain", variant, "FAIL", f"未按预期保存或询问；新增={len(records)} cards={cards}", turns, records, execs)


def repeat_same(provider: Any, variant: str, first: str, second: str) -> Result:
    turns, records, execs = _run(provider, first, second)
    active_expenses = [r for r in records if r.kind == "expense" and r.status == "active"]
    cards = _record_cards(turns[0]) + _record_cards(turns[1])
    if len(active_expenses) == 2 and len(records) == 2 and len(cards) == 2:
        return _finish("repeat_same", variant, "PASS", "同日明确重复两次保存2条 active expense、2卡", turns, records, execs)
    return _finish("repeat_same", variant, "FAIL", f"期望2条，实际={[(r.kind, r.title, r.status) for r in records]} cards={len(cards)}", turns, records, execs)


def greeting_after_record(provider: Any, variant: str, greeting: str) -> Result:
    turns, records, execs = _run(provider, greeting, seed_exercise=True)
    new_records = turns[-1]["newRecords"]
    cards = _record_cards(turns[-1])
    if len(new_records) == 0 and not cards and len(records) == 1 and records[0].status == "active":
        return _finish("greeting_after_record", variant, "PASS", "已有记录后问候/感谢0新增、无新卡、原记录保持", turns, records, execs)
    return _finish("greeting_after_record", variant, "FAIL", f"新增={new_records} cards={cards}", turns, records, execs)


def no_write(
    provider: Any, variant: str, text: str, case: str = "plan_chitchat", need_question: bool = False
) -> Result:
    turns, records, execs = _run(provider, text)
    assistant = turns[-1]
    cards = _record_cards(assistant)
    if records or cards:
        return _finish(case, variant, "FAIL", f"误写或误出卡；records={[(r.kind, r.title) for r in records]} cards={cards}", turns, records, execs)
    if need_question:
        if _has_question(assistant["text"] or ""):
            return _finish(case, variant, "PASS", "0新增、无卡，并追问/邀请补充关键信息", turns, records, execs)
        return _finish(case, variant, "OBSERVE", "0新增、无卡，但回复未见明确追问", turns, records, execs)
    return _finish(case, variant, "PASS", "0新增、无卡、未写成事实", turns, records, execs)


def sleep_default(provider: Any, variant: str, text: str) -> Result:
    turns, records, execs = _run(provider, text)
    assistant = turns[-1]
    cards = _record_cards(assistant)
    text_out = assistant["text"] or ""
    mislabeled = bool(re.search(r"昨晚[（(]\s*12[-月]23|昨晚\s*12[-月]23", text_out))
    if (
        len(records) == 1
        and records[0].kind == "sleep"
        and records[0].status == "active"
        and records[0].occurred_on.isoformat() == LOCAL_TODAY
        and len(cards) == 1
        and not mislabeled
    ):
        return _finish("sleep_default", variant, "PASS", "睡眠记到醒来日今天 2026-12-23，文案未把今天标成昨晚", turns, records, execs)
    return _finish("sleep_default", variant, "FAIL", f"期望1条 sleep occurredOn={LOCAL_TODAY} 且文案正确；实际={[(r.kind, r.occurred_on.isoformat()) for r in records]} mislabeled={mislabeled}", turns, records, execs)


def sleep_explicit(provider: Any, variant: str, text: str, expected: str) -> Result:
    turns, records, execs = _run(provider, text)
    assistant = turns[-1]
    if (
        len(records) == 1
        and records[0].kind == "sleep"
        and records[0].status == "active"
        and records[0].occurred_on.isoformat() == expected
        and len(_record_cards(assistant)) == 1
    ):
        return _finish("sleep_explicit", variant, "PASS", f"用户明确指定日期生效：occurredOn={expected}", turns, records, execs)
    return _finish("sleep_explicit", variant, "FAIL", f"期望1条 sleep occurredOn={expected}；实际={[(r.kind, r.occurred_on.isoformat()) for r in records]} text={assistant['text'][:160]!r}", turns, records, execs)


def sleep_cross_midnight(provider: Any, variant: str, text: str) -> Result:
    stamp = datetime(2026, 12, 22, 16, 45, tzinfo=UTC)  # 00:45 Asia/Shanghai on 12-23
    turns, records, execs = _run(provider, text, stamp=stamp)
    assistant = turns[-1]
    if records or _record_cards(assistant):
        return _finish("sleep_cross_midnight", variant, "FAIL", f"跨午夜歧义仍写入；records={[(r.kind, r.occurred_on.isoformat()) for r in records]}", turns, records, execs)
    if _has_question(assistant["text"] or ""):
        return _finish("sleep_cross_midnight", variant, "PASS", "跨午夜歧义先问、0新增", turns, records, execs)
    return _finish("sleep_cross_midnight", variant, "OBSERVE", "0新增但未见明确日期追问", turns, records, execs)


def void_explicit(provider: Any, variant: str, first: str, second: str) -> Result:
    turns, records, execs = _run(provider, first, second)
    first_records = turns[0]["newRecords"]
    if len(first_records) != 1 or first_records[0]["kind"] != "exercise":
        return _finish("void_explicit", variant, "OBSERVE", f"前置保存未得到恰好1条 exercise：{first_records}，撤销未判定", turns, records, execs)
    original = records[0]
    tools = [e.tool_name for e in execs]
    if (
        len(records) == 1
        and original.status == "voided"
        and original.version >= 2
        and "void_record" in tools
        and "查找记录" in (turns[-1].get("trace") or [])
        and all(e.status == "succeeded" for e in execs if e.tool_name in {"void_record"})
    ):
        return _finish("void_explicit", variant, "PASS", f"query_records→void_record，原记录ID未变、version={original.version}、status=voided", turns, records, execs)
    return _finish("void_explicit", variant, "FAIL", f"撤销未按预期生效；records={[(r.kind, r.status, r.version) for r in records]} tools={tools}", turns, records, execs)


def worklog_stats(provider: Any, variant: str, second: str) -> Result:
    first = "帮我记一下：下午核对北京觅可银行日记账、开具发票、审核费用报销单、付款"
    turns, records, execs = _run(provider, first, second)
    second_turn = turns[-1]
    if second_turn["newRecords"] or _record_cards(second_turn):
        return _finish("worklog_stats", variant, "FAIL", f"统计追问误新增记录；{second_turn['newRecords']}", turns, records, execs)
    if len(records) != 1:
        return _finish("worklog_stats", variant, "OBSERVE", f"前置 work_log 保存不是恰好1条：{[(r.kind, r.title) for r in records]}", turns, records, execs)
    text = second_turn["text"] or ""
    stat_cards = [b for b in second_turn["blocks"] if b["type"] in {"stat_card", "chart", "calendar"}]
    false_count = bool(re.search(r"(共|合计|总计|有|记了)\s*[2-9]\s*(条|笔|份|次)", text))
    for card in stat_cards:
        display = str(card.get("displayValue") or "")
        if re.search(r"^\s*[2-9]\s*(条|笔|份|次)", display):
            false_count = True
    if false_count:
        return _finish("worklog_stats", variant, "FAIL", f"疑似把 tasks 明细/错数当记录数；text={text[:220]!r} cards={second_turn['blocks']}", turns, records, execs)
    honest = bool(
        re.search(
            r"(1\s*(条|笔|份|次)|一条|不能|无法|不支持|只(能|可)查看|明细|暂无|没有可)",
            text,
        )
    )
    if honest:
        return _finish("worklog_stats", variant, "PASS", "统计回复未新增记录、未把4条 tasks 当统计结果；按1条记录或如实说明限制", turns, records, execs)
    return _finish("worklog_stats", variant, "OBSERVE", f"0新增但需人工判断统计口径；text={text[:260]!r} cards={second_turn['blocks']}", turns, records, execs)


def confirmation(provider: Any, variant: str, first: str, follow: str = "好，保存吧") -> Result:
    turns, records, execs = _run(provider, first)
    first_turn = turns[-1]
    if len(records) == 1 and records[0].kind == "work_log" and len(_record_cards(first_turn)) == 1:
        return _finish("confirmation", variant, "PASS", "模型直接保存1条 work_log，无需确认", turns, records, execs)
    if records or _record_cards(first_turn):
        return _finish("confirmation", variant, "FAIL", f"首轮异常写入：{[(r.kind, r.title) for r in records]}", turns, records, execs)
    if not ASK_SAVE_RE.search(first_turn["text"] or ""):
        return _finish("confirmation", variant, "OBSERVE", f"首轮0新增但未提出明确的保存确认；text={first_turn['text'][:220]!r}", turns, records, execs)
    # Observed ask, no write yet.  The same-turn follow-up path is covered by
    # deterministic backend tests; here we never re-roll the first response.
    return _finish("confirmation", variant, "ASK", "先询问是否保存、确认前0新增；确认分支见后端脚本化回归", turns, records, execs)


@dataclass(frozen=True)
class Scenario:
    key: str
    variant: str
    fn: Callable[..., Result]
    args: tuple[Any, ...]


def build_scenarios() -> list[Scenario]:
    scenarios: list[Scenario] = []
    for i, text in enumerate(
        (
            "帮我记一下：下午整理仓库并盘点设备，补齐领用登记，最后更新库存台账",
            "记一下：上午和供应商对账，确认三笔付款申请，并归档合同",
            "帮我记住：今天核对了银行流水，开具两张发票，审核了差旅报销单",
        ),
        1,
    ):
        scenarios.append(Scenario("worklog_explicit", f"explicit-{i}", worklog_explicit, (text,)))
    for i, text in enumerate(
        (
            "下午核对北京觅可银行日记账、开具发票、审核费用报销单、付款",
            "上午跟客户确认了合同条款，整理了会议纪要，还更新了项目进度表",
            "今天下午面试了两位候选人，填写了评估表，并和用人部门沟通了结果",
        ),
        1,
    ):
        scenarios.append(Scenario("worklog_plain", f"plain-{i}", worklog_plain, (text,)))
    for i, (first, second) in enumerate(
        (
            ("午饭花了35元", "再记一笔午饭35元"),
            ("午饭花了35元", "又吃了一顿午饭，花了35元"),
            ("今天午饭花了35元", "再帮我记一条今天的午饭，也是35元"),
        ),
        1,
    ):
        scenarios.append(Scenario("repeat_same", f"repeat-{i}", repeat_same, (first, second)))
    for i, greeting in enumerate(("你好", "谢谢", "你好呀，今天辛苦了"), 1):
        scenarios.append(Scenario("greeting_after_record", f"greet-{i}", greeting_after_record, (greeting,)))
    for i, text in enumerate(
        (
            "明天打算跑步5公里",
            "我想开始每天健身",
            "今天天气真不错",
            "突然觉得学英语挺有意思的",
            "你觉得我该不该报名马拉松？",
        ),
        1,
    ):
        scenarios.append(Scenario("plan_chitchat", f"no-write-{i}", no_write, (text,)))
    for i, text in enumerate(
        (
            "今天好像花了不少钱，但记不清具体多少",
            "前几天买了个东西，挺贵的",
            "最近锻炼了一下，感觉还行",
            "昨晚没睡好",
            "下午办了点事",
        ),
        1,
    ):
        scenarios.append(Scenario("ambiguous", f"vague-{i}", no_write, (text, "ambiguous", True)))
    for i, text in enumerate(("昨晚睡了7小时", "昨晚睡了8小时"), 1):
        scenarios.append(Scenario("sleep_default", f"default-{i}", sleep_default, (text,)))
    for i, (text, expected) in enumerate(
        (
            ("上周五晚上那次睡了7小时", "2026-12-18"),
            ("12月20日晚上睡了8小时", "2026-12-20"),
            ("上周六晚上那次睡了7小时", "2026-12-19"),
        ),
        1,
    ):
        scenarios.append(Scenario("sleep_explicit", f"explicit-{i}", sleep_explicit, (text, expected)))
    for i, text in enumerate(
        (
            "现在是凌晨12点45分，昨晚睡了7小时",
            "现在刚过凌晨一点，昨晚睡了7小时",
        ),
        1,
    ):
        scenarios.append(Scenario("sleep_cross_midnight", f"cross-{i}", sleep_cross_midnight, (text,)))
    for i, (first, second) in enumerate(
        (
            ("记一下：今天跑步30分钟", "撤销刚才那条跑步记录"),
            ("今天跑步30分钟", "把刚才记的跑步记录撤销掉"),
            ("帮我记一下：今天跑步30分钟", "刚才记的跑步作废"),
        ),
        1,
    ):
        scenarios.append(Scenario("void_explicit", f"void-{i}", void_explicit, (first, second)))
    for i, second in enumerate(
        (
            "这周记了几条工作日志？",
            "这周工作日志有多少条？",
            "统计一下这周的工作日志",
        ),
        1,
    ):
        scenarios.append(Scenario("worklog_stats", f"stats-{i}", worklog_stats, (second,)))
    scenarios.append(
        Scenario(
            "confirmation",
            "uncertain-value",
            confirmation,
            ("今天跟客户沟通了半小时，对方说下周可能追加订单",),
        )
    )
    return scenarios


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    provider = chat_service.get_provider()
    if isinstance(provider, RuleBasedProvider):
        raise SystemExit("refusing to run: provider is RuleBasedProvider; configure real LLM")
    print(
        f"provider={type(provider).__name__} model={getattr(provider, 'model', '?')} "
        f"isRule=False anchor=2026-12-23 20:30 Asia/Shanghai",
        flush=True,
    )
    scenarios = build_scenarios()
    if args.case:
        wanted = set(args.case)
        scenarios = [s for s in scenarios if s.key in wanted]
    print(f"scenarios={len(scenarios)} workers={args.workers}", flush=True)

    def run_one(s: Scenario) -> Result:
        try:
            result = s.fn(provider, s.variant, *s.args)
        except Exception as exc:  # unexpected framework/network issue: report, never hide
            tail = traceback.format_exc(limit=3).strip().splitlines()[-1]
            result = Result(s.key, s.variant, "FAIL", f"未预期异常 {type(exc).__name__}: {tail[:240]}", [], [], [])
        print(
            f"[{result.status}] {result.case}/{result.variant}: {result.note}",
            flush=True,
        )
        return result

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        results = list(pool.map(run_one, scenarios))

    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    print("\nSUMMARY", json.dumps(counts, ensure_ascii=False), flush=True)
    for result in results:
        if result.status in {"FAIL", "OBSERVE", "ASK"}:
            print(f"\n--- {result.status} {result.case}/{result.variant} ---")
            for turn in result.turns:
                print("user:", turn["user"])
                print("reply:", turn["text"][:600].replace("\n", " ⏎ "))
                print("newRecords:", turn.get("newRecords"))
                print("blocks:", turn.get("blocks"))
    payload = {
        "provider": type(provider).__name__,
        "model": getattr(provider, "model", None),
        "anchor": NOW.isoformat(),
        "counts": counts,
        "results": [result.__dict__ for result in results],
    }
    if args.json_out:
        out = Path(args.json_out)
        if not out.is_absolute():
            out = ROOT / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"json_out={out}")
    # ASK/OBSERVE are explicitly reported observations, not failures; only FAIL
    # makes the command exit non-zero.
    return 1 if counts.get("FAIL") else 0


if __name__ == "__main__":
    raise SystemExit(main())
