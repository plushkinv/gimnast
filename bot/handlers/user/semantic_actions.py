"""Telegram adapter for the retained bounded semantic action dispatcher."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.utils.action_dispatcher import (
    CoreActionRequest,
    dispatch_core_action,
    register_core_action_executor,
)


router = Router()


async def _open_support(request: CoreActionRequest) -> None:
    if request.state is None:
        raise RuntimeError("support.open requires an FSM context")
    from bot.handlers.user.support import _start_support_dialog

    await _start_support_dialog(request.target, request.state)
    if isinstance(request.target, CallbackQuery):
        await request.target.answer()


register_core_action_executor("support.open", _open_support, replace=True)


@router.callback_query(F.data.startswith("core_action:"))
async def handle_semantic_action(callback: CallbackQuery, state: FSMContext) -> None:
    action = str(callback.data or "").partition(":")[2]
    await dispatch_core_action(
        callback,
        action,
        source="button",
        state=state,
    )


__all__ = ["router"]
