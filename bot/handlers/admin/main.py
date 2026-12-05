"""Administrator entry points backed by the shared page renderer."""

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.states.admin_states import AdminStates
from bot.utils.admin_navigation import select_admin_landing_page
from bot.utils.page_renderer import (
    PreparedPageRender,
    deliver_page_prepare_outcome,
    prepare_page_render,
    render_page,
)
from bot.utils.telegram_links import build_telegram_link

router = Router()


async def _show_admin_landing(
    target: Message | CallbackQuery, state: FSMContext, *, force_new: bool = False,
) -> None:
    execution = build_telegram_execution_context(target)
    page_key = select_admin_landing_page(execution=execution)
    if page_key is None:
        if isinstance(target, CallbackQuery):
            await answer_page(target, "system_access_denied", execution=execution, show_alert=True)
        else:
            await render_page(target, "system_access_denied", execution=execution, force_new=force_new)
        return
    prepared = await prepare_page_render(target, page_key, context={"_admin_landing": True}, execution=execution)
    delivery = await deliver_page_prepare_outcome(
        target, prepared, execution=execution, force_new=force_new,
    )
    if (
        isinstance(prepared, PreparedPageRender)
        and prepared.page_key == page_key
        and delivery.status == "ready"
        and delivery.message is not None
    ):
        await state.set_state(AdminStates.admin_menu)
    if isinstance(target, CallbackQuery) and not delivery.callback_answered:
        await target.answer()


@router.message(Command("admin"), StateFilter("*"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await _show_admin_landing(message, state, force_new=True)


@router.callback_query(F.data == "admin_panel")
async def show_admin_panel(callback: CallbackQuery, state: FSMContext) -> None:
    await _show_admin_landing(callback, state)


@router.callback_query(F.data == "admin_marketing")
async def show_marketing_menu(callback: CallbackQuery, state: FSMContext) -> None:
    rendered = await render_page(callback, "admin_marketing", execution=build_telegram_execution_context(callback))
    if rendered is not None:
        await state.set_state(AdminStates.admin_menu)
    await callback.answer()


@router.callback_query(F.data == "admin_placeholder")
async def admin_placeholder(callback: CallbackQuery) -> None:
    await answer_page(callback, "system_action_unavailable")


@router.callback_query(F.data == "admin_author_support")
async def show_author_support(callback: CallbackQuery) -> None:
    await render_page(callback, "admin_author", context={"data": {
        "developer_url": build_telegram_link("plushkin_blog"),
        "seller_url": build_telegram_link("Ya_SellerBot", "item-40"),
    }}, execution=build_telegram_execution_context(callback))
    await callback.answer()
