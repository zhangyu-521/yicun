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

UNIT_CODES_BY_LABEL: dict[str, str] = {label: code for code, label in UNIT_LABELS.items()}


def unit_label(unit: str | None) -> str | None:
    if unit is None:
        return None
    return UNIT_LABELS.get(unit, unit)


def canonical_unit_code(unit: str | None) -> str | None:
    """Map a unit code or its Chinese display label to the canonical unit code.

    ``minute`` stays ``minute``; ``分钟`` also becomes ``minute``.  Unknown
    strings are returned unchanged (stripped) instead of guessing a unit.
    """
    if unit is None:
        return None
    text = unit.strip()
    if not text:
        return None
    if text in UNIT_LABELS:
        return text
    return UNIT_CODES_BY_LABEL.get(text, text)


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
