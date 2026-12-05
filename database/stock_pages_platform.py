"""Shared page structure, materialized from stock language catalogs."""
from __future__ import annotations

from localization import text as stock_text


def build_pages(locale: str):
    """Stored notices emitted by the common page and action boundaries."""

    STOCK_PAGES = (
        {"page_key": "action_failed", "text": stock_text('stock.platform.c6e5d6832627', locale), "buttons": []},
        {"page_key": "action_temporarily_unavailable", "text": stock_text('stock.platform.9761de2ff7a3', locale), "buttons": []},
        {"page_key": "guard_temporarily_unavailable", "text": stock_text('stock.platform.bede764d3403', locale), "buttons": []},
        {"page_key": "guard_access_denied", "text": stock_text('stock.platform.0ef775c2a7f6', locale), "buttons": []},
        {"page_key": "guard_access_missing", "text": stock_text('stock.platform.18226bf32997', locale), "buttons": []},
        {"page_key": "guard_access_required", "text": stock_text('stock.platform.dfd942812d52', locale), "buttons": []},
        {"page_key": "guard_quota_missing", "text": stock_text('stock.platform.c720f571d127', locale), "buttons": []},
        {"page_key": "guard_quota_required", "text": stock_text('stock.platform.df570f81dec4', locale), "buttons": []},
    )

    # Denials must remain renderable for actors who do not hold any permission.
    STOCK_PAGES = tuple(dict(page, access_policy={}) for page in STOCK_PAGES)

    return tuple(STOCK_PAGES)


STOCK_PAGES = build_pages("ru")
