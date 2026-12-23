from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from app.schemas.records import canonical_decimal_str

UNIT_LABELS: dict[str, str] = {
    "minute": "分钟",
    "hour": "小时",
    "second": "秒",
    "day": "天",
    "CNY": "元",
    "km": "公里",
    "meter": "米",
    "kcal": "千卡",
    "kg": "千克",
    "g": "克",
    "page": "页",
    "record": "条记录",
}


def unit_label(unit: str | None) -> str | None:
    if unit is None:
        return None
    return UNIT_LABELS.get(unit, unit)


def format_money(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"


def format_display_value(value: Decimal, unit: str | None) -> str:
    """Format a numeric value for display without changing the stored value."""
    numeric = canonical_decimal_str(value) or "0"
    if unit == "record":
        return f"{numeric} 条记录"
    label = unit_label(unit)
    if label is None:
        return numeric
    if unit == "CNY":
        return f"{format_money(value)} {label}"
    return f"{numeric} {label}"
