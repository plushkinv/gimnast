"""Stored administrator landing rules and permission-checked home data."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.application.context import ExecutionContext
from bot.services.authorization import actor_has_permission
from database.page_access import normalize_access_policy
from database.requests import get_admin_navigation_buttons, get_setting, get_users_stats


logger = logging.getLogger(__name__)
_PAGE_KEY_RE = re.compile(r"[a-z][a-z0-9_]{0,127}\Z")


def normalize_admin_landing_pages(value: object) -> list[dict[str, Any]]:
    """Validate ordered routing rules without resolving or rendering their pages."""
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, list):
        raise TypeError("admin_landing_pages must be a JSON list")
    rules: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise TypeError("an administrator landing rule must be an object")
        if set(item) - {"page_key", "access_policy"}:
            raise ValueError("unknown administrator landing rule field")
        page_key = item.get("page_key")
        if not isinstance(page_key, str) or not _PAGE_KEY_RE.fullmatch(page_key):
            raise ValueError("invalid administrator landing page_key")
        rules.append({
            "page_key": page_key,
            "access_policy": normalize_access_policy(item.get("access_policy", {})),
        })
    return rules


def select_admin_landing_page(*, execution: ExecutionContext) -> str | None:
    """Choose once by trusted permissions; malformed configuration denies entry."""
    from bot.utils.page_flow import access_policy_allows

    if not isinstance(execution, ExecutionContext) or not actor_has_permission(execution.actor_id, "core.admin.access"):
        return None
    try:
        rules = normalize_admin_landing_pages(get_setting("admin_landing_pages", "[]"))
    except (TypeError, ValueError, RecursionError):
        logger.warning("Administrator landing configuration is invalid")
        return None
    for rule in rules:
        if access_policy_allows(rule["access_policy"], execution=execution):
            return str(rule["page_key"])
    return "admin_home"


def can_open_admin_landing(*, execution: ExecutionContext) -> bool:
    """Preview stored access metadata only; actual entry still runs all guards."""
    from bot.utils.page_flow import can_access_page

    page_key = select_admin_landing_page(execution=execution)
    return page_key is not None and can_access_page(page_key, execution=execution)


def build_admin_home_data(*, execution: ExecutionContext | None) -> dict[str, Any]:
    """Read only the statistics authorized for the current internal account."""
    data: dict[str, Any] = {"stats": None, "commerce": None, "first_run_pending": False}
    if not isinstance(execution, ExecutionContext):
        return data
    actor_id = execution.actor_id
    if actor_has_permission(actor_id, "core.users.view"):
        data["stats"] = get_users_stats()
    if actor_has_permission(actor_id, "core.orders.view"):
        from bot.services.orders import commerce_summary

        data["commerce"] = commerce_summary(execution=execution)
    if actor_has_permission(actor_id, "core.admin.access"):
        data["first_run_pending"] = get_setting("bot_setup_completed", "0") != "1"
    return data


def parse_history_list(callback_data: str | None, *, start: int = 1) -> tuple[int, int | None]:
    """Read a page and optional internal account filter from a list callback."""
    parts = str(callback_data or "").split(":")[start:]
    if not parts:
        return 0, None
    if len(parts) > 2 or any(not value.isascii() or not value.isdigit() for value in parts):
        raise ValueError("invalid history selector")
    page = int(parts[0])
    user_id = int(parts[1]) if len(parts) == 2 else None
    if page > 2**31 - 1 or (user_id is not None and not 1 <= user_id <= 2**63 - 1):
        raise ValueError("invalid history selector")
    return page, user_id


def history_list_data(user_id: int | None, parent: str) -> dict[str, Any]:
    """Keep list pagination and return navigation in the selected account scope."""
    return {
        "history_user_id": user_id,
        "user_suffix": f":{user_id}" if user_id is not None else "",
        "back_callback": f"admin_account_view:{user_id}" if user_id is not None else parent,
    }


async def remember_history_list(state, section: str, user_id: int | None, callback: str) -> None:
    """Use the existing administrator FSM only for the latest list return link."""
    if state is not None:
        await state.update_data(**{f"admin_history_{section}": {"user_id": user_id, "callback": callback}})


async def history_back_callback(state, section: str, user_id: int | None, default: str) -> str:
    """A detail opened outside that account's list keeps its ordinary return link."""
    if state is not None:
        saved = (await state.get_data()).get(f"admin_history_{section}")
        if isinstance(saved, dict) and saved.get("user_id") in {None, user_id}:
            callback = saved.get("callback")
            if isinstance(callback, str) and callback:
                return callback
    return default


def pin_admin_navigation(keyboard: InlineKeyboardMarkup, locale: str) -> InlineKeyboardMarkup:
    """Place localized stock actions after all editable, template and hook rows."""
    buttons = get_admin_navigation_buttons(locale)
    reserved = {button["action_value"] for button in buttons}
    rows = [[button for button in row if button.callback_data not in reserved]
            for row in keyboard.inline_keyboard]
    footer = [[InlineKeyboardButton(text=button["label"], callback_data=button["action_value"],
                                    style=button.get("color"))] for button in buttons]
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row] + footer)


__all__ = [
    "build_admin_home_data", "can_open_admin_landing", "normalize_admin_landing_pages",
    "select_admin_landing_page", "pin_admin_navigation", "parse_history_list", "history_list_data",
    "remember_history_list", "history_back_callback",
]
