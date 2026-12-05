"""Permission-aware administrator CRUD and first-run catalog wizard."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.application.context import ExecutionContext
from bot.services.catalog import (
    catalog_summary, create_offer, create_product_group, create_product_with_default_offer,
    generated_catalog_key, get_catalog_group, get_catalog_offer_admin, get_catalog_product,
    list_catalog_admin, normalize_currency, parse_price_minor, set_catalog_enabled, set_catalog_first_run_completed,
    set_offer_archived, set_product_archived, set_product_group_archived,
    update_offer_definition, update_product_definition, update_product_group_definition,
)
from bot.states.admin_states import AdminStates
from bot.utils.admin import can_manage_catalog, can_view_catalog
from bot.utils.page_renderer import render_page
from bot.utils.text import get_message_text_for_storage

router = Router()
ADMIN_CATALOG_PAGE_SIZE = 8


def _denied(user_id: int, *, manage: bool = False) -> bool:
    return not (can_manage_catalog(user_id) if manage else can_view_catalog(user_id))


async def _deny(callback: CallbackQuery) -> None:
    await answer_page(callback, "admin_business_denied", show_alert=True)


def _summary_data(summary: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **{key: summary[key] for key in (
            "groups_current", "products_current", "offers_current", "enabled",
            "first_run_completed", "ready",
        )},
        **{f"{kind}_archived": int(summary[f"{kind}_total"]) - int(summary[f"{kind}_current"])
           for kind in ("groups", "products", "offers")},
        "enable_value": 0 if summary["enabled"] else 1,
    }


def _entity_data(item: Mapping[str, Any], *, kind: str) -> dict[str, Any]:
    fields = ("id", "name", "version", "group_key", "group_name", "group_id", "product_key",
              "product_name", "product_id", "offer_key", "price", "product_count", "offer_count",
              "purchase_limit", "quantity_mode", "pre_payment_form_revision_id", "fulfillment_workflow_revision_id")
    archived = bool(item.get("is_archived"))
    inactive = not bool(item.get("is_active"))
    hidden = not bool(item.get("is_visible"))
    return {
        **{key: item.get(key) for key in fields}, "kind": kind,
        "archived": archived, "inactive": not archived and inactive,
        "hidden": not archived and not inactive and hidden,
        "visible": not archived and not inactive and not hidden,
        "can_restore": archived,
        "can_archive": not archived and not (kind == "group" and item.get("is_system")),
    }


def _entity(kind: str, item_id: int, *, execution: ExecutionContext) -> dict[str, Any] | None:
    if kind == "offer":
        return get_catalog_offer_admin(item_id, execution=execution, locale=execution.locale)
    return {"group": get_catalog_group, "product": get_catalog_product}[kind](item_id, locale=execution.locale)


@router.callback_query(F.data == "admin_catalog")
async def admin_catalog(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(callback, "admin_catalog", context={"data": _summary_data(
        catalog_summary())})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_catalog_list:"))
async def admin_catalog_list(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.admin_menu)
    parts = str(callback.data or "").split(":")
    if len(parts) != 4 or parts[1] not in {"groups", "products", "offers"} or not parts[2].isdigit() or not parts[3].isdigit():
        await answer_page(callback, "admin_business_invalid_request", show_alert=True)
        return
    kind, parent_id, page = parts[1], int(parts[2]) or None, int(parts[3])
    execution = build_telegram_execution_context(callback)
    rows, total = list_catalog_admin(
        kind, execution=execution, locale=execution.locale, parent_id=parent_id,
        include_archived=True, offset=page * ADMIN_CATALOG_PAGE_SIZE, limit=ADMIN_CATALOG_PAGE_SIZE)
    singular = {"groups": "group", "products": "product", "offers": "offer"}[kind]
    back_callback = "admin_catalog" if kind == "groups" or parent_id is None else (
        f"admin_catalog_group:{parent_id}" if kind == "products" else f"admin_catalog_product:{parent_id}")
    await render_page(callback, "admin_catalog_list", execution=execution, context={"data": {
        "kind": kind, "kinds": {kind: True}, "parent_id": parent_id or 0, "total": total,
        "items": [_entity_data(row, kind=singular) for row in rows],
        "has_previous": page > 0, "has_next": (page + 1) * ADMIN_CATALOG_PAGE_SIZE < total,
        "previous_page": max(page - 1, 0), "next_page": page + 1,
        "create_group": kind == "groups",
        "create_product": kind == "products",
        "create_offer": kind == "offers" and parent_id is not None,
        "create_product_callback": f"admin_catalog_quick_product:{parent_id}" if parent_id else "admin_catalog_choose_group",
        "back_callback": back_callback,
    }})
    await callback.answer()


async def _show_entity(callback: CallbackQuery, state: FSMContext, kind: str) -> None:
    if _denied(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.admin_menu)
    raw = str(callback.data or "").partition(":")[2]
    item = _entity(kind, int(raw), execution=build_telegram_execution_context(callback)) if raw.isdigit() else None
    if item is None:
        await answer_page(callback, f"admin_catalog_{kind}_missing", show_alert=True)
        return
    await render_page(callback, f"admin_catalog_{kind}", context={"data": _entity_data(
        item, kind=kind)})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_catalog_group:"))
async def admin_catalog_group(callback: CallbackQuery, state: FSMContext) -> None:
    await _show_entity(callback, state, "group")


@router.callback_query(F.data.startswith("admin_catalog_product:"))
async def admin_catalog_product(callback: CallbackQuery, state: FSMContext) -> None:
    await _show_entity(callback, state, "product")


@router.callback_query(F.data.startswith("admin_catalog_offer:"))
async def admin_catalog_offer(callback: CallbackQuery, state: FSMContext) -> None:
    await _show_entity(callback, state, "offer")


@router.callback_query(F.data == "admin_catalog_group_quick")
async def admin_catalog_group_quick(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    await state.set_state(AdminStates.catalog_quick_group_name)
    await render_page(callback, "admin_catalog_group_quick")
    await callback.answer()


@router.message(AdminStates.catalog_quick_group_name)
async def admin_catalog_group_quick_input(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    try:
        name = get_message_text_for_storage(message, "plain").strip()
        group = create_product_group(
            {"group_key": generated_catalog_key("group"), "name": {"ru": name}},
            execution=build_telegram_execution_context(message))
    except (TypeError, ValueError, KeyError, sqlite3.Error):
        await render_page(message, "admin_catalog_group_create_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_catalog_group_created", context={"data": {"id": group["id"]}}, force_new=True)


@router.callback_query(F.data == "admin_catalog_choose_group")
async def admin_catalog_choose_group(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    await state.set_state(AdminStates.admin_menu)
    execution = build_telegram_execution_context(callback)
    groups, _ = list_catalog_admin("groups", execution=execution, locale=execution.locale, include_archived=False, limit=100)
    await render_page(callback, "admin_catalog_choose_group", execution=execution, context={"data": {
        "items": [{"id": row["id"], "name": row["name"]} for row in groups if not row["is_archived"]]}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_catalog_quick_product:"))
async def admin_catalog_quick_product(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    group = get_catalog_group(int(raw), locale=build_telegram_execution_context(callback).locale) if raw.isdigit() else None
    if group is None or bool(group["is_archived"]):
        await answer_page(callback, "admin_catalog_group_missing", show_alert=True)
        return
    await state.set_state(AdminStates.catalog_quick_product_name)
    await state.update_data(catalog_group_id=int(group["id"]))
    await render_page(callback, "admin_catalog_quick_product", context={"data": {"group_id": group["id"]}})
    await callback.answer()


@router.message(AdminStates.catalog_quick_product_name)
async def admin_catalog_quick_product_name(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    name = get_message_text_for_storage(message, "plain").strip()
    if not name or len(name) > 160:
        await render_page(message, "admin_catalog_invalid_name", force_new=True)
        return
    await state.update_data(catalog_product_name=name)
    await state.set_state(AdminStates.catalog_quick_product_price)
    data = await state.get_data()
    await render_page(message, "admin_catalog_quick_product_price",
                      context={"data": {"group_id": data["catalog_group_id"]}}, force_new=True)


@router.message(AdminStates.catalog_quick_product_price)
async def admin_catalog_quick_product_price(message: Message, state: FSMContext) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    data = await state.get_data()
    try:
        price_minor = parse_price_minor(get_message_text_for_storage(message, "plain"))
        product, _offer = create_product_with_default_offer(
            execution=build_telegram_execution_context(message), group_id=int(data["catalog_group_id"]),
            name={"ru": str(data["catalog_product_name"])}, price_minor=price_minor)
    except (TypeError, ValueError, KeyError, RuntimeError, sqlite3.Error):
        await render_page(message, "admin_catalog_product_create_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_catalog_product_created", context={"data": {"id": product["id"]}}, force_new=True)


async def _start_json_editor(callback: CallbackQuery, state: FSMContext, *, kind: str, item: Mapping[str, Any], create: bool = False) -> None:
    states = {"group": AdminStates.catalog_group_json, "product": AdminStates.catalog_product_json, "offer": AdminStates.catalog_offer_json}
    await state.set_state(states[kind])
    await state.update_data(
        catalog_entity_kind=kind, catalog_entity_id=None if create else int(item["id"]),
        catalog_parent_id=int(item["product_id"]) if create and kind == "offer" else None,
        catalog_expected_version=None if create else int(item["version"]))
    await render_page(callback, "admin_catalog_json_editor", context={"data": {
        "kind": kind, "kinds": {kind: True}, "create": create}})


async def _edit_entity(callback: CallbackQuery, state: FSMContext, kind: str) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    item = _entity(kind, int(raw), execution=build_telegram_execution_context(callback)) if raw.isdigit() else None
    if item is None:
        await answer_page(callback, f"admin_catalog_{kind}_missing", show_alert=True)
        return
    await _start_json_editor(callback, state, kind=kind, item=item)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_catalog_group_edit:"))
async def admin_catalog_group_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await _edit_entity(callback, state, "group")


@router.callback_query(F.data.startswith("admin_catalog_product_edit:"))
async def admin_catalog_product_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await _edit_entity(callback, state, "product")


@router.callback_query(F.data.startswith("admin_catalog_offer_edit:"))
async def admin_catalog_offer_edit(callback: CallbackQuery, state: FSMContext) -> None:
    await _edit_entity(callback, state, "offer")


@router.callback_query(F.data.startswith("admin_catalog_offer_add:"))
async def admin_catalog_offer_add(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    product = get_catalog_product(int(raw), locale=build_telegram_execution_context(callback).locale) if raw.isdigit() else None
    if product is None or bool(product["is_archived"]):
        await answer_page(callback, "admin_catalog_product_missing", show_alert=True)
        return
    await _start_json_editor(callback, state, kind="offer", item={"product_id": int(product["id"])}, create=True)
    await callback.answer()


def _json_payload(message: Message) -> dict[str, Any]:
    value = json.loads(get_message_text_for_storage(message, "plain"))
    if not isinstance(value, dict):
        raise ValueError("json_object_required")
    return value


async def _catalog_json_input(message: Message, state: FSMContext, kind: str) -> None:
    if _denied(message.from_user.id, manage=True):
        await state.clear()
        return
    data = await state.get_data()
    execution = build_telegram_execution_context(message)
    try:
        payload = _json_payload(message)
        item_id = data.get("catalog_entity_id")
        if "price" in payload:
            if "price_minor" in payload:
                raise ValueError("conflicting_price_fields")
            price_currency = payload.get("currency")
            if "currency" not in payload and kind == "offer" and item_id is not None:
                current_offer = get_catalog_offer_admin(int(item_id), execution=execution, locale=execution.locale)
                if current_offer is None:
                    raise KeyError("offer_not_found")
                price_currency = current_offer["currency"]
            price_currency = normalize_currency(price_currency)
            payload["currency"] = price_currency
            payload["price_minor"] = parse_price_minor(payload.pop("price"), price_currency)
        expected_version = data.get("catalog_expected_version")
        if kind == "group":
            if item_id is None:
                payload.setdefault("group_key", generated_catalog_key("group"))
                item = create_product_group(payload, execution=execution)
            else:
                item = update_product_group_definition(int(item_id), payload, execution=execution, expected_version=int(expected_version))
        elif kind == "product":
            if item_id is None:
                raise ValueError("product_wizard_required")
            item = update_product_definition(int(item_id), payload, execution=execution, expected_version=int(expected_version))
        elif item_id is None:
            payload["product_id"] = int(data["catalog_parent_id"])
            payload.setdefault("offer_key", generated_catalog_key("offer"))
            item = create_offer(payload, execution=execution)
        else:
            item = update_offer_definition(int(item_id), payload, execution=execution, expected_version=int(expected_version))
    except (TypeError, ValueError, KeyError, RuntimeError, json.JSONDecodeError, sqlite3.Error):
        await render_page(message, "admin_catalog_save_failed", force_new=True)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(message, "admin_catalog_saved", context={"data": {"kind": kind, "id": item["id"]}}, force_new=True)


@router.message(AdminStates.catalog_group_json)
async def admin_catalog_group_json(message: Message, state: FSMContext) -> None:
    await _catalog_json_input(message, state, "group")


@router.message(AdminStates.catalog_product_json)
async def admin_catalog_product_json(message: Message, state: FSMContext) -> None:
    await _catalog_json_input(message, state, "product")


@router.message(AdminStates.catalog_offer_json)
async def admin_catalog_offer_json(message: Message, state: FSMContext) -> None:
    await _catalog_json_input(message, state, "offer")


@router.callback_query(F.data.startswith("admin_catalog_archive_confirm:"))
async def admin_catalog_archive_confirm(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    parts = str(callback.data or "").split(":")
    if len(parts) != 3 or parts[1] not in {"group", "product", "offer"} or not parts[2].isdigit():
        await answer_page(callback, "admin_business_invalid_request", show_alert=True)
        return
    kind, item_id = parts[1], int(parts[2])
    item = _entity(kind, item_id, execution=build_telegram_execution_context(callback))
    if item is None or bool(item["is_archived"]):
        await answer_page(callback, "admin_catalog_entity_missing", show_alert=True)
        return
    await render_page(callback, "admin_catalog_archive_confirm",
                      context={"data": {"kind": kind, "id": item_id, "version": item["version"]}})
    await callback.answer()


async def _change_archive(callback: CallbackQuery, *, archived: bool) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    parts = str(callback.data or "").split(":")
    if len(parts) != 4 or parts[1] not in {"group", "product", "offer"} or not parts[2].isdigit() or not parts[3].isdigit():
        await answer_page(callback, "admin_business_invalid_request", show_alert=True)
        return
    kind, item_id, version = parts[1], int(parts[2]), int(parts[3])
    try:
        item = {"group": set_product_group_archived, "product": set_product_archived, "offer": set_offer_archived}[kind](
            item_id, archived, execution=build_telegram_execution_context(callback), expected_version=version)
    except (TypeError, ValueError, KeyError, RuntimeError, sqlite3.Error):
        await answer_page(callback, "admin_catalog_save_failed", show_alert=True)
        return
    await render_page(callback, "admin_catalog_archive_changed",
                      context={"data": {"kind": kind, "id": item["id"], "archived": archived}})
    await callback.answer()


@router.callback_query(F.data.startswith("admin_catalog_archive:"))
async def admin_catalog_archive(callback: CallbackQuery) -> None:
    await _change_archive(callback, archived=True)


@router.callback_query(F.data.startswith("admin_catalog_restore:"))
async def admin_catalog_restore(callback: CallbackQuery) -> None:
    await _change_archive(callback, archived=False)


@router.callback_query(F.data.startswith("admin_catalog_enabled:"))
async def admin_catalog_enabled(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    raw = str(callback.data or "").partition(":")[2]
    if raw not in {"0", "1"}:
        await answer_page(callback, "admin_business_invalid_request", show_alert=True)
        return
    set_catalog_enabled(raw == "1", execution=build_telegram_execution_context(callback))
    await render_page(callback, "admin_catalog", context={"data": _summary_data(catalog_summary())})
    await answer_page(callback, "admin_catalog_setting_saved")


@router.callback_query(F.data == "admin_catalog_wizard")
async def admin_catalog_wizard(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    await state.set_state(AdminStates.admin_menu)
    await render_page(callback, "admin_catalog_wizard", context={"data": _summary_data(catalog_summary())})
    await callback.answer()


@router.callback_query(F.data == "admin_catalog_wizard_complete")
async def admin_catalog_wizard_complete(callback: CallbackQuery) -> None:
    if _denied(callback.from_user.id, manage=True):
        await _deny(callback)
        return
    try:
        set_catalog_first_run_completed(True, execution=build_telegram_execution_context(callback))
    except ValueError:
        await answer_page(callback, "admin_catalog_wizard_incomplete", show_alert=True)
        return
    await answer_page(callback, "admin_catalog_wizard_completed")
    await render_page(callback, "admin_catalog", context={"data": _summary_data(catalog_summary())})


@router.callback_query(F.data == "admin_catalog_preview")
async def admin_catalog_preview(callback: CallbackQuery, state: FSMContext) -> None:
    if _denied(callback.from_user.id):
        await _deny(callback)
        return
    await state.set_state(AdminStates.admin_menu)
    from bot.handlers.user.catalog import show_catalog
    await show_catalog(callback)
    await callback.answer()


__all__ = ["router"]
