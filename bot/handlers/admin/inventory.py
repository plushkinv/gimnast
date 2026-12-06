"""Telegram inventory administration through the shared Business API."""

import uuid

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.admin.field_editor import saves, start_edit
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.application.api import BusinessAPI, BusinessError
from bot.services.authorization import require_permission
from bot.states.admin_states import AdminStates
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage

router = Router()


def _api(target):
    return BusinessAPI(build_telegram_execution_context(target))


async def _failed(target, code):
    await render_page(target, "inventory_error", context={"data": {"code": code}}, force_new=isinstance(target, Message))
    if isinstance(target, CallbackQuery):
        await target.answer()


@router.callback_query(F.data.startswith("admin_stock:"))
async def stock_detail(callback: CallbackQuery, state: FSMContext):
    parts = str(callback.data).split(":")
    if len(parts) != 3 or not all(value.isdigit() for value in parts[1:]):
        await answer_page(callback, "system_invalid_request", show_alert=True)
        return
    offer_id, page = map(int, parts[1:])
    try:
        api = _api(callback)
        stock = api.offer_stock(offer_id)
        movements = api.stock_history(offer_id, offset=page * 5, limit=5)
        policy = api.stock_policy()
    except BusinessError as exc:
        await _failed(callback, exc.code)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(callback, "admin_stock", context={"data": {**stock.model_dump(),
        "reservation_seconds": policy.reservation_seconds, "items": [{**item.model_dump(), "kind_states": {item.kind: True}, "custom_reason": item.kind == "adjustment"} for item in movements.items],
        "has_previous": page > 0, "has_next": (page + 1) * 5 < movements.total,
        "previous_page": max(0, page - 1), "next_page": page + 1}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_stock_edit:"))
async def stock_edit(callback: CallbackQuery, state: FSMContext):
    raw = str(callback.data).partition(":")[2]
    try:
        if not raw.isdigit():
            raise BusinessError("invalid_request")
        api = _api(callback)
        require_permission(api.execution.require_actor(), "core.catalog.manage")
        stock = api.offer_stock(int(raw))
    except (BusinessError, PermissionError) as exc:
        await _failed(callback, exc.code if isinstance(exc, BusinessError) else "forbidden")
        return
    await state.update_data(inventory_edit={"offer_id": stock.offer_id, "expected_version": stock.version,
        "idempotency_key": uuid.uuid4().hex})
    await start_edit(callback, state, "stock", permission="core.catalog.manage",
                     parent=f"admin_stock:{stock.offer_id}", initial=stock.model_dump())
    await callback.answer()


@saves('stock')
async def stock_input(message: CallbackQuery, state: FSMContext, payload: dict) -> None:
    try:
        request = (await state.get_data())["inventory_edit"]
        patch = payload
        if not isinstance(patch, dict) or set(patch) != {"enabled", "on_hand", "reason"}:
            raise BusinessError("invalid_request")
        result = _api(message).update_offer_stock(**request, **patch)
    except (BusinessError, ValueError, KeyError) as exc:
        await _failed(message, exc.code if isinstance(exc, BusinessError) else "invalid_request")
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_stock_saved", context={"data": result.model_dump()}, force_new=True)


@router.callback_query(F.data == "admin_stock_policy")
async def stock_policy_edit(callback: CallbackQuery, state: FSMContext):
    try:
        api = _api(callback)
        require_permission(api.execution.require_actor(), "core.catalog.manage")
        policy = api.stock_policy()
    except (BusinessError, PermissionError):
        await _failed(callback, "forbidden")
        return
    await state.set_state(AdminStates.inventory_policy)
    await state.update_data(inventory_policy_seconds=policy.reservation_seconds)
    await render_page(callback, "admin_stock_policy", context={"data": policy.model_dump()})
    await callback.answer()


@router.message(AdminStates.inventory_policy)
async def stock_policy_input(message: Message, state: FSMContext):
    try:
        value = get_message_text_for_storage(message, "plain").strip()
        result = _api(message).update_stock_policy(reservation_seconds=value,
            expected_seconds=(await state.get_data())["inventory_policy_seconds"])
    except (BusinessError, KeyError) as exc:
        await _failed(message, exc.code if isinstance(exc, BusinessError) else "invalid_request")
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_stock_policy_saved", context={"data": result.model_dump()}, force_new=True)


@router.callback_query(F.data.startswith("admin_stock_allocate:"))
async def allocate_stock(callback: CallbackQuery):
    parts = str(callback.data).split(":")
    try:
        if len(parts) != 3 or not parts[2].isdigit():
            raise BusinessError("invalid_request")
        result = _api(callback).allocate_order_stock(parts[1], expected_version=int(parts[2]))
    except BusinessError as exc:
        await _failed(callback, exc.code)
        return
    await render_page(callback, "admin_stock_allocated", context={"data": result.model_dump()})
    await callback.answer()
