"""Offline, deterministic provider used for local demos and tests.

This is intentionally not a pretending-to-be-an-LLM.  It recognizes a small set
of common Chinese phrasings and emits the *same* tool calls a real model would.
All facts, validation, IDs, versions, timezone math and cards still come from the
backend services.  Production deployments should configure ``LLM_API_KEY`` to use
the OpenAI-compatible provider instead.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from app.ai.models import (
    ModelContext,
    ModelMessage,
    ModelTurn,
    ToolCall,
    ToolSpec,
    coerce_context,
    coerce_message,
)

DEFAULT_TOOLS = {
    "create_record",
    "update_record",
    "void_record",
    "query_records",
    "query_stats",
    "schedule_notification",
    "list_notifications",
    "update_notification",
    "cancel_notification",
}
_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_NUM_PATTERN = r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十]+)"


def _cn_int(text: str) -> int | None:
    text = text.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if left and left not in _CN_DIGITS:
            return None
        if right and right not in _CN_DIGITS:
            return None
        return tens * 10 + ones
    if all(ch in _CN_DIGITS for ch in text):
        value = 0
        for ch in text:
            value = value * 10 + _CN_DIGITS[ch]
        return value
    return None


def _number(text: str) -> Decimal | None:
    cleaned = text.strip()
    try:
        if re.fullmatch(r"\d+(?:\.\d+)?", cleaned):
            return Decimal(cleaned)
    except InvalidOperation:
        return None
    value = _cn_int(cleaned)
    return Decimal(value) if value is not None else None


def _norm(value: Decimal) -> str:
    return format(value.normalize(), "f") if value else "0"


def _short_id(prefix: str = "call") -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def _parse_time_text(text: str) -> str | None:
    explicit = re.search(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)", text)
    if explicit:
        hour, minute = int(explicit.group(1)), int(explicit.group(2))
    else:
        match = re.search(rf"({_NUM_PATTERN})\s*点\s*(?:(半)|({_NUM_PATTERN})\s*分?)?", text)
        if not match:
            return None
        hour_value = _cn_int(match.group(1))
        if hour_value is None or hour_value > 23:
            return None
        hour = hour_value
        if match.group(2):
            minute = 30
        elif match.group(3):
            minute_value = _cn_int(match.group(3))
            if minute_value is None or minute_value > 59:
                return None
            minute = minute_value
        else:
            minute = 0
    if any(word in text for word in ("下午", "晚上", "傍晚", "今晚", "明晚", "夜里")) and hour < 12:
        hour += 12
    elif "中午" in text and hour < 11:
        hour += 12
    elif "凌晨" in text and hour == 12:
        hour = 0
    if hour == 24:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def _date_from_text(text: str, today: date, default_offset: int = 0) -> date:
    iso = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            pass
    month_day = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", text)
    if month_day:
        try:
            parsed = date(today.year, int(month_day.group(1)), int(month_day.group(2)))
            if parsed < today - timedelta(days=180):
                parsed = parsed.replace(year=today.year + 1)
            return parsed
        except ValueError:
            pass
    # Longest phrases first, otherwise 昨天 also matches inside 大后天? It doesn't.
    for words, offset in (
        (("大后天",), 3),
        (("后天",), 2),
        (("明天", "明晚", "明早", "明日"), 1),
        (("今天", "今晚", "今早", "今日", "现在"), 0),
        (("昨天", "昨晚", "昨日", "昨夜"), -1),
        (("前天", "前晚"), -2),
    ):
        if any(word in text for word in words):
            return today + timedelta(days=offset)
    return today + timedelta(days=default_offset)


def _extract_json(content: str) -> Any:
    if not content:
        return {}
    try:
        return json.loads(content)
    except (TypeError, ValueError):
        return {"text": content}


def _find_last_tool(messages: list[ModelMessage]) -> tuple[str | None, Any, str | None]:
    """Return (tool name, decoded payload, last user text) after last user message."""
    last_user_index = max(
        (i for i, m in enumerate(messages) if m.role == "user"),
        default=-1,
    )
    user_text = messages[last_user_index].content if last_user_index >= 0 else ""
    call_names: dict[str, str] = {}
    last_tool: ModelMessage | None = None
    for message in messages[last_user_index + 1 :] if last_user_index >= 0 else messages:
        for call in message.tool_calls:
            call_names[call.id] = call.name
        if message.role == "tool":
            last_tool = message
    if last_tool is None:
        return None, None, user_text
    name = last_tool.name or call_names.get(last_tool.tool_call_id or "")
    return name, _extract_json(last_tool.content), user_text


def _payload_error(payload: Any) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    if payload.get("ok") is False or payload.get("success") is False:
        err = payload.get("error")
        if isinstance(err, Mapping):
            return str(err.get("message") or "这个操作没有完成。")
        if isinstance(err, str) and err:
            return err
        return str(payload.get("message") or "这个操作没有完成。")
    error = payload.get("error")
    if isinstance(error, Mapping) and error.get("message"):
        return str(error["message"])
    return None


def _unwrap(payload: Any) -> Any:
    current = payload
    for _ in range(4):
        if not isinstance(current, Mapping):
            break
        if "result" in current and current["result"] is not None:
            current = current["result"]
        elif "data" in current and isinstance(current["data"], Mapping) and set(current.keys()) <= {"data", "ok", "success"}:
            current = current["data"]
        else:
            break
    return current


def _find_list(value: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def visit(node: Any, depth: int) -> None:
        nonlocal found
        if found or depth > 5:
            return
        if isinstance(node, Mapping):
            for key in keys:
                candidate = node.get(key)
                if isinstance(candidate, list) and all(isinstance(item, Mapping) for item in candidate):
                    found = [dict(item) for item in candidate]
                    return
            for child in node.values():
                if isinstance(child, (Mapping, list)):
                    visit(child, depth + 1)
        elif isinstance(node, list):
            for child in node:
                visit(child, depth + 1)

    visit(value, 0)
    return found


def _fmt_result_error(payload: Any) -> str:
    return _payload_error(payload) or "这个操作没有完成，请稍后再试。"


class RuleBasedProvider:
    """Deterministic Chinese rule provider with a ModelProvider-compatible API."""

    provider_name = "rule-based-local"

    def __init__(self, *, now: datetime | None = None) -> None:
        # Only used when caller does not supply a server time context. In tests
        # callers should always inject ``context={'today': ...}`` for determinism.
        self._fixed_now = now

    def generate(
        self,
        messages: Sequence[ModelMessage | Mapping[str, Any]],
        tools: Sequence[ToolSpec | Mapping[str, Any]] | None = None,
        context: ModelContext | Mapping[str, Any] | None = None,
    ) -> ModelTurn:
        normalized = [coerce_message(m) for m in messages]
        ctx = coerce_context(context)
        if self._fixed_now is not None and context is None:
            if self._fixed_now.tzinfo is None:
                ctx = ModelContext.from_now(ctx.timezone, self._fixed_now)
            else:
                ctx = ModelContext.from_now(ctx.timezone, self._fixed_now)
        if tools is None:
            allowed = set(DEFAULT_TOOLS)
        else:
            allowed = set()
            for tool in tools:
                if isinstance(tool, ToolSpec):
                    allowed.add(tool.name)
                elif isinstance(tool, Mapping) and isinstance(tool.get("function"), Mapping):
                    allowed.add(str(tool["function"].get("name", "")))
                elif isinstance(tool, Mapping):
                    allowed.add(str(tool.get("name", "")))
        last_tool_name, last_payload, user_text = _find_last_tool(normalized)
        if last_tool_name and last_payload is not None:
            return self._after_tool(last_tool_name, last_payload, user_text, allowed, ctx)

        def call(name: str, arguments: dict[str, Any]) -> ModelTurn:
            if name not in allowed:
                return ModelTurn(text="当前版本还没有开放这个操作。")
            return ModelTurn(
                text="",
                tool_calls=[ToolCall(id=_short_id(), name=name, arguments=arguments)],
                finish_reason="tool_calls",
            )

        text = user_text.strip()
        if not text:
            return ModelTurn(text="你可以直接告诉我发生了什么，或者问一个与记录有关的问题。")
        if re.search(r"^(你好|您好|嗨|hi|hello)[!！。.\s]*$", text, re.I):
            return ModelTurn(text="你好，我是你的记录助手。你可以告诉我运动、支出或睡眠，也可以让我查统计、改记录或设提醒。")
        if any(word in text for word in ("你能做什么", "怎么用", "可以做什么", "帮助")):
            return ModelTurn(
                text="直接说一句就行，例如「今天跑步 30 分钟，5 公里」「午饭花了 35 元」「这周运动了多久」「明晚 9 点提醒我记账」。记完后可以在卡片上修改或撤销。"
            )

        # Reminders are checked before expense/records: "提醒我记账" must not
        # create an expense record.
        if "提醒" in text:
            if any(word in text for word in ("取消", "不要了", "删掉", "关闭")):
                return call("list_notifications", {"status": "scheduled", "limit": 5})
            if any(word in text for word in ("改成", "改为", "改到", "换成", "推迟到", "延后到")):
                return call("list_notifications", {"status": "scheduled", "limit": 5})
            if any(word in text for word in ("有哪些", "查看", "列出", "列表", "最近", "什么时候", "几点")):
                return call("list_notifications", {"limit": 10})
            return self._schedule(text, ctx, call)

        # Undo / edit an existing record.
        if any(word in text for word in ("撤销", "作废", "删掉", "删除", "不要了", "记错了", "改一下", "改成", "改为", "应该是")):
            if any(word in text for word in ("刚才", "刚刚", "那笔", "那条", "上一笔", "上一个", "最近", "今天")):
                args: dict[str, Any] = {"limit": 3}
                if any(word in text for word in ("运动", "跑步", "跑步", "游泳", "健身")):
                    args["kind"] = "exercise"
                elif any(word in text for word in ("支出", "花了", "买的", "消费", "零食", "午饭", "咖啡")):
                    args["kind"] = "expense"
                elif "睡" in text:
                    args["kind"] = "sleep"
                return call("query_records", args)

        # Stats queries. They must go through query_stats; never calculate here.
        looks_like_question = any(word in text for word in ("？", "?", "多少", "多久", "几次", "几天", "统计", "汇总", "趋势", "一共", "总共", "花了", "查一下", "查询"))
        stats_topic = any(word in text for word in ("运动", "跑步", "游泳", "健身", "支出", "消费", "花费", "睡", "喝水", "阅读", "体重"))
        if looks_like_question and stats_topic and not re.search(r"\d+\s*(?:分钟|小时|元|块|公里|页|杯)", text):
            return self._stats(text, ctx, call)
        if "花了多少" in text or "支出" in text and any(word in text for word in ("按天", "按周", "按月", "多少", "统计", "汇总")):
            return self._stats(text, ctx, call)
        if re.search(r"这周|本周|上周|这个月|本月|上月|上个月", text) and stats_topic and not re.search(r"记一下|记录", text):
            return self._stats(text, ctx, call)

        # Record creation.
        if re.search(r"睡", text):
            duration = self._duration(text)
            if duration is None:
                return ModelTurn(text="昨晚大概睡了多久？告诉我几小时或几分钟就能记下来。")
            value, unit = duration
            occurred_on = ctx.today.isoformat()
            title = f"睡眠 {_norm(value)} {'小时' if unit == 'hour' else '分钟'}"
            return call(
                "create_record",
                {
                    "kind": "sleep",
                    "title": title,
                    "occurredOn": occurred_on,
                    "primaryValue": _norm(value),
                    "primaryUnit": unit,
                },
            )
        if re.search(r"运动|跑步|游泳|健身|散步|走路|骑行|跳绳|瑜伽|拉伸|引体|俯卧撑|锻炼", text) and not any(word in text for word in ("什么运动", "哪些运动")):
            return self._exercise(text, ctx, call)
        money = self._money(text)
        if money is not None or any(word in text for word in ("花了", "花", "支出", "买了", "买", "消费", "付了", "记账")) and not any(word in text for word in ("什么", "哪些", "花了多少", "支出多少")):
            if money is None:
                return ModelTurn(text="这笔花了多少钱？告诉我金额和单位，例如 35 元。")
            return self._expense(text, ctx, money, call)
        if "喝水" in text or re.search(r"喝.{0,4}水", text):
            primary = re.search(r"(\d+(?:\.\d+)?)\s*(毫升|ml|mL|升|L)", text)
            arguments: dict[str, Any] = {
                "kind": "water",
                "title": "喝水" + (f" {primary.group(1)} {primary.group(2)}" if primary else ""),
                "occurredOn": ctx.today.isoformat(),
                "data": {"raw": text},
            }
            if primary:
                value = Decimal(primary.group(1))
                unit_text = primary.group(2).lower()
                if unit_text in {"升", "l"}:
                    value *= 1000
                    unit_text = "ml"
                elif unit_text == "ml":
                    unit_text = "ml"
                arguments.update({"primaryValue": _norm(value), "primaryUnit": unit_text})
            return call("create_record", arguments)
        if "阅读" in text or "看了" in text and "页" in text:
            pages = re.search(r"(\d+)\s*页", text)
            if pages:
                return call(
                    "create_record",
                    {
                        "kind": "reading",
                        "title": f"阅读 {pages.group(1)} 页",
                        "occurredOn": ctx.today.isoformat(),
                        "primaryValue": pages.group(1),
                        "primaryUnit": "page",
                        "data": {"raw": text},
                    },
                )
        weight = re.search(r"(\d+(?:\.\d+)?)\s*(公斤|千克|kg|斤)", text)
        if weight and any(word in text for word in ("体重", "称重", "重")):
            value = Decimal(weight.group(1))
            unit = "jin" if weight.group(2) == "斤" else "kg"
            return call(
                "create_record",
                {
                    "kind": "body",
                    "title": f"体重 {_norm(value)} {weight.group(2)}",
                    "occurredOn": ctx.today.isoformat(),
                    "primaryValue": _norm(value),
                    "primaryUnit": unit,
                },
            )
        if any(word in text for word in ("记一下", "记录一下", "帮我记")):
            return ModelTurn(text="你想记下什么？可以带上数值、时间或简单说明，例如「喝了两杯水」「阅读 30 页」。")
        return ModelTurn(text="我暂时没听明白。你可以告诉我一件刚发生的事，例如「今天跑步 30 分钟」；也可以问「这周运动了多久」。")

    # ------------------------------------------------------------------ parsers
    @staticmethod
    def _duration(text: str) -> tuple[Decimal, str] | None:
        match = re.search(rf"({_NUM_PATTERN})\s*(分钟|分|min|小时|个小时|h)(?:\s*(\d+)\s*分)?", text, re.I)
        if not match:
            return None
        value = _number(match.group(1))
        if value is None:
            return None
        raw_unit = match.group(2).lower()
        if raw_unit in {"小时", "个小时", "h"}:
            if match.group(3):
                value += Decimal(match.group(3)) / Decimal(60)
            return value, "hour"
        return value, "minute"

    @staticmethod
    def _money(text: str) -> Decimal | None:
        match = re.search(rf"(?:¥|￥)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:块钱|块|元|rmb|cny|人民币)", text, re.I)
        if match:
            return Decimal(match.group(1) or match.group(2))
        match = re.search(r"(?:花了|花|付了|付|价格是|总共|一共)\s*(\d+(?:\.\d+)?)", text)
        return Decimal(match.group(1)) if match else None

    @staticmethod
    def _exercises(text: str) -> list[str]:
        names = ["俯卧撑", "引体向上", "跑步", "慢跑", "游泳", "健身", "散步", "走路", "骑行", "跳绳", "瑜伽", "拉伸", "爬楼", "力量训练"]
        found: list[str] = []
        for name in names:
            if name in text and not any(name in existing or existing in name for existing in found):
                found.append(name)
        return found

    @staticmethod
    def _local_time_text(text: str) -> str | None:
        return _parse_time_text(text)

    def _exercise(self, text: str, ctx: ModelContext, call) -> ModelTurn:
        duration = self._duration(text)
        exercises = self._exercises(text)
        arguments: dict[str, Any] = {
            "kind": "exercise",
            "occurredOn": _date_from_text(text, ctx.today).isoformat(),
            "data": {"exercises": exercises} if exercises else {},
        }
        if not duration and not exercises:
            return ModelTurn(text="这次做了什么运动、持续了多久？")
        if duration:
            value, raw_unit = duration
            if raw_unit == "hour":
                value *= 60
            arguments["primaryValue"] = _norm(value)
            arguments["primaryUnit"] = "minute"
        if duration:
            label = f"{exercises[0] if exercises else '运动'} {_norm(value if raw_unit == 'minute' else value)} 分钟"
        else:
            label = "运动：" + "、".join(exercises)
        arguments["title"] = label
        metrics: list[dict[str, str]] = []
        distance = re.search(r"(\d+(?:\.\d+)?)\s*(公里|千米|km)", text, re.I)
        if distance:
            metrics.append({"key": "distance_km", "value": _norm(Decimal(distance.group(1))), "unit": "km"})
        calories = re.search(r"(\d+(?:\.\d+)?)\s*(千卡|大卡|kcal|卡路里)", text, re.I)
        if calories:
            metrics.append({"key": "calories", "value": _norm(Decimal(calories.group(1))), "unit": "kcal"})
        if metrics:
            arguments["metrics"] = metrics
        local_time = self._local_time_text(text)
        if local_time:
            arguments["localTime"] = local_time
        return call("create_record", arguments)

    def _expense(self, text: str, ctx: ModelContext, amount: Decimal, call) -> ModelTurn:
        category = None
        for words, value in (
            (("零食", "薯片", "糖果"), "零食"),
            (("午饭", "午餐", "中饭"), "餐饮"),
            (("早饭", "早餐"), "餐饮"),
            (("晚饭", "晚餐"), "餐饮"),
            (("吃饭", "吃"), "餐饮"),
            (("咖啡", "奶茶", "饮料"), "饮品"),
            (("打车", "出租", "滴滴", "地铁", "公交"), "交通"),
            (("超市", "购物", "日用品"), "购物"),
        ):
            if any(word in text for word in words):
                category = value
                break
        title = "支出"
        if "买" in text and "零食" in text:
            title = "买零食"
        elif category:
            title = category
        title = f"{title} {_norm(amount)} 元"
        arguments: dict[str, Any] = {
            "kind": "expense",
            "title": title,
            "occurredOn": _date_from_text(text, ctx.today).isoformat(),
            "primaryValue": _norm(amount),
            "primaryUnit": "CNY",
        }
        if category:
            arguments["category"] = category
        local_time = self._local_time_text(text)
        if local_time:
            arguments["localTime"] = local_time
        return call("create_record", arguments)

    def _schedule(self, text: str, ctx: ModelContext, call) -> ModelTurn:
        local_time = _parse_time_text(text)
        if not local_time:
            return ModelTurn(text="什么时候提醒你？例如「明晚 9 点提醒我记账」。")
        deliver_on = _date_from_text(text, ctx.today, default_offset=0)
        action = re.sub(r"(今天|明天|明晚|明早|后天|大后天|今晚|今早|早上|上午|中午|下午|晚上)?\s*[零〇一二两三四五六七八九十\d]{0,3}\s*(?:点|[:：])?\s*(?:半|\d{1,2}|[零〇一二两三四五六七八九十]{1,3})?\s*分?\s*", "", text)
        action = re.sub(r"^(请|麻烦)?(你)?(提醒我|记得提醒我|叫我|提醒一下|提醒)", "", action).strip(" ，,。.!！")
        action = re.sub(r"^(我|要|该|去)", "", action).strip()
        if not action:
            action = "提醒"
        title = action if action.endswith("提醒") else f"{action}提醒"
        return call(
            "schedule_notification",
            {
                "title": title[:200],
                "body": f"到时间啦：{action}"[:500],
                "deliverOn": deliver_on.isoformat(),
                "localTime": local_time,
            },
        )

    def _stats(self, text: str, ctx: ModelContext, call) -> ModelTurn:
        today = ctx.today
        start, end = today, today
        if "上周" in text:
            monday = today - timedelta(days=today.weekday() + 7)
            start, end = monday, monday + timedelta(days=6)
        elif any(word in text for word in ("上月", "上个月")):
            first_this = today.replace(day=1)
            end = first_this - timedelta(days=1)
            start = end.replace(day=1)
        elif any(word in text for word in ("这个月", "本月")):
            start = today.replace(day=1)
            end = today
        elif any(word in text for word in ("近一周", "最近一周", "近7天", "过去七天", "最近七天")):
            start, end = today - timedelta(days=6), today
        elif any(word in text for word in ("这周", "本周", "一周内")):
            start, end = today - timedelta(days=today.weekday()), today
        elif "昨天" in text:
            start = end = today - timedelta(days=1)
        elif "前天" in text:
            start = end = today - timedelta(days=2)
        else:
            # No range: use this week, matching the built-in stats default.
            start, end = today - timedelta(days=today.weekday()), today

        if "睡" in text:
            kind = "sleep"
        elif any(word in text for word in ("支出", "花费", "花了", "消费", "花钱")):
            kind = "expense"
        elif "喝水" in text or "水" in text:
            kind = "water"
        elif "阅读" in text:
            kind = "reading"
        elif "体重" in text:
            kind = "body"
        else:
            kind = "exercise"
        aggregation = "sum"
        if any(word in text for word in ("几次", "多少次", "几条", "几笔", "有几天", "多少天")):
            aggregation = "count"
        elif any(word in text for word in ("平均", "均值")):
            aggregation = "average"
        elif any(word in text for word in ("最多", "最高")):
            aggregation = "max"
        elif any(word in text for word in ("最少", "最低")):
            aggregation = "min"
        group_by = "none"
        if any(word in text for word in ("按周", "每周", "各周")):
            group_by = "week"
        elif any(word in text for word in ("按天", "每天", "逐日", "哪几天", "每日")):
            group_by = "day"
        elif any(word in text for word in ("按月", "每月", "逐月")):
            group_by = "month"
        return call(
            "query_stats",
            {
                "kind": kind,
                "metric": "primary",
                "aggregation": aggregation,
                "occurredOnFrom": start.isoformat(),
                "occurredOnTo": end.isoformat(),
                "groupBy": group_by,
            },
        )

    # -------------------------------------------------------------- after tool
    def _after_tool(
        self,
        name: str,
        payload: Any,
        user_text: str,
        allowed: set[str],
        ctx: ModelContext,
    ) -> ModelTurn:
        error = _payload_error(payload)
        if error:
            return ModelTurn(text=error)
        result = _unwrap(payload)
        text = user_text.strip()
        if name == "create_record":
            if isinstance(result, Mapping):
                title = result.get("title") or (result.get("record") or {}).get("title") if isinstance(result.get("record"), Mapping) else result.get("title")
                return ModelTurn(text=f"已记录「{title or '这条记录'}」。可以在卡片上修改或撤销。")
            return ModelTurn(text="已记录。可以在卡片上修改或撤销。")
        if name == "update_record":
            return ModelTurn(text="已更新这条记录，统计也会按新值计算。")
        if name == "void_record":
            return ModelTurn(text="已撤销这条记录，它不再计入统计。")
        if name == "propose_void_records":
            return ModelTurn(text="请确认是否撤销这些记录；确认后才会生效。")
        if name == "schedule_notification":
            if isinstance(result, Mapping):
                display = result.get("displayTime") or result.get("localDisplay") or ""
                deferred = bool(result.get("deferredForQuietHours"))
                if display:
                    prefix = "该时间在免打扰时段内，已顺延到" if deferred else "好的，将在"
                    return ModelTurn(text=f"{prefix} {display} 提醒你。")
            return ModelTurn(text="好的，已设置该提醒。")
        if name == "update_notification":
            if isinstance(result, Mapping) and result.get("displayTime"):
                return ModelTurn(text=f"已把提醒改到 {result['displayTime']}。")
            return ModelTurn(text="已修改这条提醒。")
        if name == "cancel_notification":
            return ModelTurn(text="已取消这条提醒，到时间不会再通知你。")
        if name == "query_stats":
            return ModelTurn(text=self._stats_text(result))
        if name == "query_records":
            records = _find_list(payload, ("records", "items", "rows"))
            wants_void = any(word in text for word in ("撤销", "作废", "删掉", "删除", "不要了"))
            wants_update = any(word in text for word in ("改成", "改为", "记错了", "修正", "应该是", "改一下"))
            if not records:
                return ModelTurn(text="没有找到符合条件的记录。")
            first = records[0]
            record_id = first.get("recordId") or first.get("id")
            card = first.get("card") if isinstance(first.get("card"), Mapping) else {}
            version = first.get("version") or card.get("version") or first.get("expectedVersion")
            if not record_id:
                return ModelTurn(text="我没有找到可操作的那条记录，你可以换一种说法并告诉我是哪一笔。")
            if wants_void:
                if "void_record" not in allowed:
                    return ModelTurn(text="当前版本暂时不能撤销记录。")
                args: dict[str, Any] = {"recordId": str(record_id)}
                if version is not None:
                    args["expectedVersion"] = int(version)
                return ModelTurn(tool_calls=[ToolCall(id=_short_id(), name="void_record", arguments=args)], finish_reason="tool_calls")
            if wants_update:
                if "update_record" not in allowed:
                    return ModelTurn(text="当前版本暂时不能修改记录。")
                changes = self._update_changes(text, first, card)
                if not changes:
                    return ModelTurn(text="你想把这条记录改成多少？例如「改成 40 元」或「改成 40 分钟」。")
                args = {"recordId": str(record_id), "changes": changes}
                if version is not None:
                    args["expectedVersion"] = int(version)
                return ModelTurn(tool_calls=[ToolCall(id=_short_id(), name="update_record", arguments=args)], finish_reason="tool_calls")
            return ModelTurn(text=self._records_text(records))
        if name == "list_notifications":
            notifications = _find_list(payload, ("notifications", "items", "rows"))
            scheduled = [n for n in notifications if n.get("status") == "scheduled"]
            wants_cancel = any(word in text for word in ("取消", "不要了", "删掉", "关闭"))
            wants_update = any(word in text for word in ("改成", "改为", "改到", "换成", "推迟到", "延后到"))
            if wants_cancel:
                if not scheduled:
                    return ModelTurn(text="目前没有可以取消的待发送提醒。")
                if "cancel_notification" not in allowed:
                    return ModelTurn(text="当前版本暂时不能取消提醒。")
                target = self._pick_notification(scheduled, text)
                args = {"notificationId": str(target.get("id") or target.get("notificationId"))}
                if target.get("version") is not None:
                    args["expectedVersion"] = int(target["version"])
                return ModelTurn(tool_calls=[ToolCall(id=_short_id(), name="cancel_notification", arguments=args)], finish_reason="tool_calls")
            if wants_update:
                if not scheduled:
                    return ModelTurn(text="目前没有可以修改的待发送提醒。")
                new_time = _parse_time_text(text)
                if not new_time:
                    return ModelTurn(text="想把提醒改到几点？例如「改到晚上十点」。")
                if "update_notification" not in allowed:
                    return ModelTurn(text="当前版本暂时不能修改提醒。")
                target = self._pick_notification(scheduled, text)
                changes: dict[str, Any] = {"localTime": new_time}
                if any(word in text for word in ("明天", "明晚", "今天", "今晚", "后天", "大后天")):
                    changes["deliverOn"] = _date_from_text(text, ctx.today).isoformat()
                args = {"notificationId": str(target.get("id") or target.get("notificationId")), "changes": changes}
                if target.get("version") is not None:
                    args["expectedVersion"] = int(target["version"])
                return ModelTurn(tool_calls=[ToolCall(id=_short_id(), name="update_notification", arguments=args)], finish_reason="tool_calls")
            if not notifications:
                return ModelTurn(text="你目前没有设置提醒。")
            return ModelTurn(text=self._notifications_text(notifications))
        if name == "list_record_kinds":
            return ModelTurn(text="已读取记录种类。")
        return ModelTurn(text="已完成。")

    @staticmethod
    def _pick_notification(notifications: list[dict[str, Any]], text: str) -> dict[str, Any]:
        if len(notifications) == 1:
            return notifications[0]
        for item in notifications:
            haystack = f"{item.get('title', '')}{item.get('body', '')}"
            if any(word in haystack for word in ("记账", "运动", "复盘", "喝水")) and any(word == item or word in text for word in ("记账", "运动", "复盘", "喝水")):
                # prefer a word that appears both in the request and this card
                for keyword in ("记账", "运动", "复盘", "喝水"):
                    if keyword in text and keyword in haystack:
                        return item
        return notifications[0]

    @staticmethod
    def _update_changes(text: str, record: Mapping[str, Any], card: Mapping[str, Any]) -> dict[str, Any]:
        match = re.search(rf"(?:改成|改为|记成|应该是|修正为|修正成)\s*({_NUM_PATTERN})\s*(分钟|小时|个小时|元|块|块钱|公里|页)?", text)
        if not match:
            return {}
        value = _number(match.group(1))
        if value is None:
            return {}
        kind = str(record.get("kind") or card.get("kind") or "")
        raw_unit = match.group(2) or ""
        if raw_unit in {"小时", "个小时"}:
            changes: dict[str, Any] = {"primaryValue": _norm(value), "primaryUnit": "hour"}
            if kind == "exercise":
                changes = {"primaryValue": _norm(value * 60), "primaryUnit": "minute"}
            return changes
        if raw_unit in {"分钟"}:
            return {"primaryValue": _norm(value), "primaryUnit": "minute"}
        if raw_unit in {"元", "块", "块钱"}:
            return {"primaryValue": _norm(value), "primaryUnit": "CNY"}
        unit = ""
        primary = record.get("primary")
        if isinstance(primary, Mapping):
            unit = str(primary.get("unit") or "")
        return {"primaryValue": _norm(value), **({"primaryUnit": unit} if unit else {})}

    @staticmethod
    def _stats_text(result: Any) -> str:
        if not isinstance(result, Mapping):
            return "查询完成。"
        data = result
        if "recordCount" in data and not data.get("recordCount"):
            return "这段时间没有找到符合条件的记录。"
        display = data.get("displayValue") or data.get("formattedValue") or data.get("display")
        if display:
            return f"查询结果：{display}。"
        value = data.get("value")
        unit = data.get("unit") or ""
        if value is not None:
            if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value):
                return f"查询结果：{value} {unit}".strip() + "。"
            return f"查询结果：{value}{(' ' + str(unit)) if unit else ''}。"
        buckets = data.get("buckets") or data.get("groups")
        if isinstance(buckets, list) and buckets:
            parts = []
            for bucket in buckets[:8]:
                if isinstance(bucket, Mapping):
                    label = bucket.get("label") or bucket.get("bucket") or bucket.get("start") or ""
                    bvalue = bucket.get("display") or bucket.get("displayValue") or bucket.get("value")
                    if bvalue is not None:
                        parts.append(f"{label} {bvalue}".strip())
            if parts:
                return "按时间段统计：" + "；".join(parts) + "。"
        return "查询完成，结果已放在下面的卡片里。"

    @staticmethod
    def _records_text(records: list[dict[str, Any]]) -> str:
        lines = ["最近找到这些记录："]
        for index, item in enumerate(records[:5], start=1):
            title = item.get("title") or (item.get("card") or {}).get("title") or "记录"
            day = item.get("occurredOn") or (item.get("card") or {}).get("occurredOn") or ""
            lines.append(f"{index}. {title}" + (f"（{day}）" if day else ""))
        return "\n".join(lines)

    @staticmethod
    def _notifications_text(notifications: list[dict[str, Any]]) -> str:
        lines = ["你的提醒："]
        label_map = {"scheduled": "待发送", "sent": "已发送", "read": "已读", "cancelled": "已取消", "failed": "未送达"}
        for index, item in enumerate(notifications[:5], start=1):
            title = item.get("title") or "提醒"
            display = item.get("displayTime") or item.get("deliverAt") or ""
            status = label_map.get(str(item.get("status")), str(item.get("status") or ""))
            lines.append(f"{index}. {title}（{display}，{status}）")
        return "\n".join(lines)


__all__ = ["DEFAULT_TOOLS", "RuleBasedProvider"]
