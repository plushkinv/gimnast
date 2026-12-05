"""Integer-minor-unit validation and presentation for the commerce core."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


MAX_MONEY_MINOR = 9_000_000_000_000_000
_CURRENCY_RE = re.compile(r"^[A-Z0-9]{3,8}$")
_ZERO_DECIMAL_CURRENCIES = frozenset(
    {"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF", "XTR"}
)
_THREE_DECIMAL_CURRENCIES = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})


def normalize_currency(value: object) -> str:
    currency = str(value or "").strip().upper()
    if not _CURRENCY_RE.fullmatch(currency):
        raise ValueError("currency must contain 3..8 uppercase ASCII letters or digits")
    return currency


def currency_exponent(currency: object) -> int:
    normalized = normalize_currency(currency)
    if normalized in _ZERO_DECIMAL_CURRENCIES:
        return 0
    if normalized in _THREE_DECIMAL_CURRENCIES:
        return 3
    return 2


def validate_minor(value: object, *, allow_zero: bool = True) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("amount_minor must be an integer")
    minimum = 0 if allow_zero else 1
    if not minimum <= int(value) <= MAX_MONEY_MINOR:
        raise ValueError("amount_minor is outside the supported range")
    return int(value)


def parse_money(
    value: object,
    currency: object,
    *,
    allow_zero: bool = False,
) -> int:
    normalized_currency = normalize_currency(currency)
    raw = str(value if value is not None else "").strip().replace(" ", "").replace(",", ".")
    try:
        amount = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("amount must be a decimal number") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("amount must be a non-negative finite number")
    exponent = currency_exponent(normalized_currency)
    quantum = Decimal(1).scaleb(-exponent)
    try:
        quantized = amount.quantize(quantum, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("amount is outside the supported range") from exc
    if amount != quantized:
        raise ValueError("amount has too many decimal places for its currency")
    try:
        minor = int(quantized * (10**exponent))
    except (OverflowError, ValueError) as exc:
        raise ValueError("amount is outside the supported range") from exc
    return validate_minor(minor, allow_zero=allow_zero)


def format_minor(value: object, currency: object) -> str:
    normalized_currency = normalize_currency(currency)
    minor = validate_minor(value)
    exponent = currency_exponent(normalized_currency)
    if exponent == 0:
        rendered = str(minor)
    else:
        rendered = f"{Decimal(minor) / Decimal(10**exponent):.{exponent}f}"
        rendered = rendered.replace(".", ",")
    return f"{rendered} {normalized_currency}"


__all__ = [
    "MAX_MONEY_MINOR",
    "currency_exponent",
    "format_minor",
    "normalize_currency",
    "parse_money",
    "validate_minor",
]
