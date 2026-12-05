"""Typed presentation data for Yadreno Admin database pages."""
from __future__ import annotations

from typing import Any

from bot.services.yadreno_admin_hub_contract import YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID
from bot.utils.telegram_links import build_telegram_link


def yadreno_page_data(
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID, *, controls: str = "agent", active_request: bool = True,
    show_api_key_action: bool = True, show_core_toggle: bool = False,
    core_changes_allowed: bool = False, **fields: Any,
) -> dict[str, Any]:
    """Project bounded control state without selecting labels or layouts."""
    return {
        "topic_id": int(topic_id),
        "hub_bot_url": build_telegram_link("YadrenoAdmin_Bot"),
        "controls_no_key": controls == "no_key",
        "controls_chat": controls in {"chat", "customization"},
        "controls_customization": controls == "customization",
        "controls_warning": controls == "warning",
        "controls_key": controls == "key",
        "controls_agent": controls == "agent",
        "controls_broadcast": controls == "broadcast",
        "agent_active": controls == "agent" and active_request,
        "agent_idle": controls == "agent" and not active_request,
        "active_request": active_request,
        "show_key_action": controls in {"chat", "customization"} and show_api_key_action,
        "show_core_toggle": controls in {"customization", "build"} and show_core_toggle,
        "core_changes_allowed": core_changes_allowed,
        "show_navigation": controls in {"no_key", "chat", "customization", "warning", "build"},
        "back_callback": "admin_yadreno" if controls in {"warning", "build"} else "admin_panel",
        **fields,
    }
