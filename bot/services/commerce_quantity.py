"""Explicit quantity semantics; one workflow and one access bundle per item."""

from copy import deepcopy
from typing import Any, Mapping

QUANTITY_MODES = frozenset({"single", "workflow", "access_duration", "access_capacity"})
MAX_ITEM_QUANTITY = 1_000_000


def quantity_terms(snapshot: Mapping[str, Any], quantity: int) -> dict[str, Any]:
    from bot.services.access import normalize_offer_access_config

    if type(quantity) is not int or not 1 <= quantity <= MAX_ITEM_QUANTITY:
        raise ValueError("quantity must be an integer between 1 and 1000000")
    result = deepcopy(dict(snapshot))
    offer = result["offer"]
    mode = offer["quantity_mode"]
    if mode not in QUANTITY_MODES or (mode == "single" and quantity != 1):
        raise ValueError("Offer does not support quantity")
    if mode in {"access_duration", "access_capacity"}:
        config = offer["access_config"]
        if not config.get("grants"):
            raise ValueError("access quantity requires an access configuration")
        scaled = False
        for grant in config["grants"]:
            field = "duration_seconds" if mode == "access_duration" else "remaining_uses"
            if grant.get(field) is not None:
                grant[field] *= quantity
                scaled = True
        if mode == "access_capacity":
            for quota in config.get("quotas", []):
                if quota.get("limit") is not None:
                    quota["limit"] *= quantity
                    scaled = True
        if not scaled:
            raise ValueError("access quantity mode has no finite terms to multiply")
        try:
            offer["access_config"] = normalize_offer_access_config(config)
        except (ValueError, OverflowError) as exc:
            raise ValueError("access quantity exceeds supported terms") from exc
    return result
