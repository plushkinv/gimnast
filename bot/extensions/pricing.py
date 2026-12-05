"""One installation-selected price calculator; Core owns the resulting Order."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import inspect
import logging
from typing import Any

from bot.application.context import ExecutionContext
from bot.services.money import validate_minor
from .registration import record_registration
from .runtime_context import ensure_mutation_allowed, extension_execution_context, extension_invocation


logger = logging.getLogger(__name__)
PRICE_CALCULATOR_SETTING = "commerce_price_calculator"


@dataclass(frozen=True)
class PriceQuote:
    position: int
    unit_amount_minor: int
    promo_allowed: bool


@dataclass(frozen=True)
class PriceCalculator:
    extension_id: str
    handler: Callable[..., Any]


PRICE_CALCULATORS: dict[str, PriceCalculator] = {}


def register_price_calculator(handler: Callable[..., Any], *, replace: bool = False) -> str:
    """Register the extension's synchronous, read-only calculator."""
    from .registry import require_capability

    ensure_mutation_allowed("register_price_calculator")
    manifest = require_capability("commerce.pricing")
    if not callable(handler) or inspect.iscoroutinefunction(handler):
        raise TypeError("price calculator must be synchronous")
    key = manifest.extension_id
    if key in PRICE_CALCULATORS and not replace:
        raise ValueError("extension price calculator is already registered")
    PRICE_CALCULATORS[key] = PriceCalculator(key, handler)
    record_registration("price_calculators", key)
    return key


def calculate_order_price(items: list[Mapping[str, Any]], *, execution: ExecutionContext) -> tuple[PriceQuote, ...]:
    """Calculate all unit prices together; Core checks quantities, discounts and totals."""
    from database.requests import get_setting
    from bot.utils.action_policy import ensure_action_policy_read_only

    selected = str(get_setting(PRICE_CALCULATOR_SETTING, "core") or "core").strip()
    data = []
    for position, item in enumerate(items):
        snapshot = item["snapshot"]
        data.append({**{f"{kind}_{field}": snapshot[kind][field]
                       for kind in ("group", "product", "offer") for field in ("id", "key")},
                     "position": position, "quantity": item["quantity"],
                     "base_unit_amount_minor": snapshot["offer"]["price_minor"],
                     "currency": snapshot["offer"]["currency"]})
    if selected == "core":
        return tuple(PriceQuote(row["position"], validate_minor(row["base_unit_amount_minor"]), True) for row in data)
    calculator = PRICE_CALCULATORS.get(selected.removeprefix("extension:")) if selected.startswith("extension:") else None
    if calculator is None:
        raise ValueError("price_calculator_unavailable")
    try:
        with extension_execution_context(execution, surface="policy"):
            with extension_invocation(calculator.extension_id):
                value = calculator.handler(execution, ensure_action_policy_read_only({"items": data}))
        if inspect.isawaitable(value):
            if inspect.iscoroutine(value):
                value.close()
            raise TypeError("price calculator returned an awaitable")
        if not isinstance(value, Mapping) or set(value) != {"items"} or not isinstance(value["items"], (list, tuple)):
            raise ValueError("price calculator must return items")
        rows = value["items"]
        if len(rows) != len(data):
            raise ValueError("price calculator changed composition")
        quotes = []
        for position, row in enumerate(rows):
            if (not isinstance(row, Mapping) or set(row) != {"position", "unit_amount_minor", "promo_allowed"}
                    or type(row["position"]) is not int or row["position"] != position
                    or type(row["promo_allowed"]) is not bool):
                raise ValueError("invalid item price")
            quotes.append(PriceQuote(position, validate_minor(row["unit_amount_minor"]), row["promo_allowed"]))
        return tuple(quotes)
    except Exception as exc:
        logger.warning("Price calculator failed: extension=%s error=%s", calculator.extension_id, type(exc).__name__)
        raise ValueError("price_calculation_failed") from None
