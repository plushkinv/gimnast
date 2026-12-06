"""Release-owned Telegram screens for Yadreno Admin."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from bot.utils.page_templates import render_data_template
from bot.utils.text import html_to_plain_text, safe_edit_or_send
from localization import text

from bot.services.yadreno_admin_hub_contract import YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID
from bot.utils.telegram_links import build_telegram_link


def yadreno_page_data(
    topic_id: int = YADRENO_ADMIN_CUSTOMIZATION_TOPIC_ID, *, controls: str = "agent", active_request: bool = True,
    show_api_key_action: bool = True,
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
        "core_changes_allowed": core_changes_allowed,
        "show_navigation": controls in {"no_key", "chat", "customization", "warning", "build"},
        "back_callback": "admin_extensions_diagnostics" if controls == "warning" else "admin_yadreno" if controls == "build" else "admin_panel",
        **fields,
    }


@dataclass(frozen=True)
class AgentScreen:
    text: str
    reply_markup: InlineKeyboardMarkup | None


# Controls in the same row are declared in display order.
_CONTROLS = (
    (0, 'original', 'original_url', '{{original_url}}', 'url', None),
    (0, 'set_key', 'controls_no_key', 'admin_yadreno_set_key', 'callback', 'primary'),
    (0, 'new_chat', 'controls_chat', 'admin_yadreno_new_chat:{{topic_id}}', 'callback', None),
    (0, 'confirm_core', 'controls_warning', 'admin_yadreno_core_enable_confirm', 'callback', 'danger'),
    (0, 'cancel_key', 'controls_key', 'admin_yadreno', 'callback', None),
    (0, 'viewer', 'viewer_url', '{{viewer_url}}', 'url', None),
    (0, 'preview', 'controls_broadcast', 'broadcast_editor_preview', 'callback', None),
    (0, 'replace_key', 'show_key_action', 'admin_yadreno_set_key', 'callback', None),
    (0, 'save', 'controls_broadcast', 'broadcast_editor_save', 'callback', None),
    (1, 'open_hub', 'controls_no_key', '{{hub_bot_url}}', 'url', None),
    (1, 'build_status', 'controls_customization', 'admin_yadreno_build_status', 'callback', None),
    (1, 'cancel', 'agent_active', 'admin_yadreno_cancel:{{topic_id}}', 'callback', None),
    (1, 'exit', 'agent_idle', 'admin_panel', 'callback', None),
    (1, 'launch', 'controls_broadcast', 'broadcast_editor_launch', 'callback', None),
    (1, 'nudge', 'controls_agent', 'admin_yadreno_nudge:{{topic_id}}', 'callback', None),
    (2, 'broadcast_exit', 'controls_broadcast', 'broadcast_editor_exit', 'callback', None),
    (3, 'back', 'show_navigation', '{{back_callback}}', 'callback', None),
    (3, 'home', 'show_navigation', 'start', 'callback', None),
)

_TEXT_ONLY = frozenset({
    'yaa_access_denied',
    'yaa_originals_unconfirmed', 'yaa_footer_broadcast', 'yaa_footer_page',
    'yaa_core_disabled_notice', 'yaa_core_enabled_notice', 'yaa_new_chat_notice',
    'yaa_key_required_notice', 'yaa_idle_notice', 'yaa_orphan_cleared_notice',
    'yaa_lock_retained_notice', 'yaa_cancel_retry_notice', 'yaa_cancel_sent_notice',
    'yaa_updated_notice', 'yaa_recovering_notice', 'yaa_no_updates_notice',
    'yaa_busy_notice',
})


def prepare_screen(screen: str, *, execution, context=None) -> AgentScreen:
    """Render the installed release in the trusted actor's language."""
    from bot.utils.telegram_links import is_allowed_button_url

    values = context or {}
    language = execution.locale
    body = render_data_template(text(screen, language, namespace="yadreno_admin"), values)
    rows: dict[int, list[InlineKeyboardButton]] = {}
    if screen not in _TEXT_ONLY:
        data = values.get("data", {})
        for row, name, condition, action, kind, color in _CONTROLS:
            if not data.get(condition):
                continue
            value = render_data_template(action, values, mode="plain")
            if kind == "url" and not is_allowed_button_url(value):
                continue
            label = text("button." + name, language, namespace="yadreno_admin")
            button = InlineKeyboardButton(text=render_data_template(label, values, mode="button_label"),
                                          style=color, **{"url" if kind == "url" else "callback_data": value})
            rows.setdefault(row, []).append(button)
    return AgentScreen(body, InlineKeyboardMarkup(inline_keyboard=list(rows.values())) if rows else None)


async def render_screen(target, screen: str, *, execution, context=None, force_new=False):
    prepared = prepare_screen(screen, execution=execution, context=context)
    message = target.message if isinstance(target, CallbackQuery) else target
    return await safe_edit_or_send(message, prepared.text, reply_markup=prepared.reply_markup, force_new=force_new)


async def answer_screen(callback, screen: str, *, context=None, execution=None, show_alert=False):
    from bot.adapters.telegram.context import build_telegram_execution_context

    prepared = prepare_screen(screen, execution=execution or build_telegram_execution_context(callback), context=context)
    return await callback.answer(html_to_plain_text(prepared.text)[:200], show_alert=show_alert)
