"""Exact, bounded numeric normalization for authored configuration and input."""

from __future__ import annotations

from decimal import Decimal


def normalize_integer(value: object, *, field: str) -> int:
    """Accept integers and integer text without truncating a numeric value."""
    if isinstance(value, bool) or not isinstance(value, (int, str, float, Decimal)):
        raise TypeError(f"{field} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError(f"{field} must be an integer") from exc
    if isinstance(value, (float, Decimal)) and value != result:
        raise TypeError(f"{field} must be an integer")
    return result


def decimal_text(number: Decimal, *, max_length: int = 128) -> str:
    """Render a finite decimal exactly, bounding expansion before allocation."""
    if not number.is_finite():
        raise ValueError("number must be finite")
    sign, digits, exponent = number.as_tuple()
    prefix = "-" if sign else ""
    if not number:
        return prefix + "0"
    end = len(digits)
    while exponent < 0 and digits[end - 1] == 0:
        end -= 1
        exponent += 1
    point = end + exponent
    size = end + exponent if exponent >= 0 else end + 1 if point > 0 else 2 - point + end
    if size + len(prefix) > max_length:
        raise ValueError("number exceeds the representation limit")
    text = "".join(str(digit) for digit in digits[:end])
    if exponent >= 0:
        return prefix + text + "0" * exponent
    if point > 0:
        return prefix + text[:point] + "." + text[point:]
    return prefix + "0." + "0" * -point + text
