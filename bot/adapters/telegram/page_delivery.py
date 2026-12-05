"""Specialized transports for content produced by the common page preparer."""

from __future__ import annotations

from typing import Any

from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from bot.application.context import ExecutionContext
from bot.utils.page_flow import resolve_page_execution
from bot.utils.page_renderer import (
    PageRenderDenied,
    PreparedPageRender,
    prepare_page_render,
)
from bot.utils.text import html_to_plain_text


class PagePreparationDenied(RuntimeError):
    """A specialized transport must not send content after its page was denied."""


async def prepare_page_keyboard(
    target: Any,
    page_key: str,
    *,
    context: dict[str, Any] | None = None,
    execution: ExecutionContext | None = None,
    visibility: dict[str, bool] | None = None,
) -> InlineKeyboardMarkup | None:
    """Prepare authored-content controls with the same guards/hooks as a screen.

    Interaction pages which will be sent as a new message must retain the full
    prepared outcome and bind its action references after delivery instead.
    """
    outcome = await prepare_page_render(
        target, page_key, context=context, execution=execution, visibility=visibility,
    )
    if not isinstance(outcome, PreparedPageRender) or outcome.page_key != page_key:
        raise PagePreparationDenied(f"page controls unavailable: {page_key}")
    return outcome.reply_markup


async def answer_page(
    callback: CallbackQuery,
    page_key: str,
    *,
    context: dict[str, Any] | None = None,
    execution: ExecutionContext | None = None,
    visibility: dict[str, bool] | None = None,
    show_alert: bool = False,
) -> Any:
    """Use a stored page for a plain Telegram callback notice (maximum 200 chars)."""
    trusted_execution = resolve_page_execution(callback, execution)
    outcome = await prepare_page_render(
        callback, page_key, context=context, execution=trusted_execution,
        visibility=visibility,
    )
    if not isinstance(outcome, PreparedPageRender):
        denial = outcome.guard_result if isinstance(outcome, PageRenderDenied) else None
        if denial and denial.message:
            return await callback.answer(denial.message[:200], show_alert=denial.show_alert)
        outcome = await prepare_page_render(
            callback, (denial.page_key if denial else '') or "action_unavailable",
            execution=trusted_execution,
            _bypass_guards=True,
        )
        show_alert = True
    if not isinstance(outcome, PreparedPageRender):
        raise PagePreparationDenied(f"callback page unavailable: {page_key}")
    return await callback.answer(html_to_plain_text(outcome.text)[:200], show_alert=show_alert)
