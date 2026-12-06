"""Field-by-field configuration of stock checkout providers."""
from __future__ import annotations

import re
import uuid
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.services.money import format_minor
from bot.services.payment_gateways.specs import PROVIDER_FIELDS
from bot.services.payment_providers import (
    ProviderConfigurationReviewRequired, configure_stock_payment_provider, conversion_rate,
    provider_admin_visible, provider_diagnostics, provider_field_choices, set_conversion_rate, stock_provider_configuration,
)
from bot.states.admin_states import AdminStates
from bot.services.authorization import actor_is_owner
from bot.utils.admin import can_manage_payments, can_view_payments
from bot.utils.page_renderer import render_page
from bot.utils.telegram_links import build_telegram_link
from bot.utils.text import get_message_text_for_storage
from database.requests import get_installation_locale, get_setting, set_setting
from localization import text

router = Router()


def _owner(target):
    return can_manage_payments(target.from_user.id) and actor_is_owner(build_telegram_execution_context(target).actor_id)


async def _deny(callback):
    await answer_page(callback, "admin_business_denied", show_alert=True)


@router.callback_query(F.data == "admin_payment_providers")
async def admin_payment_providers(callback: CallbackQuery, state: FSMContext):
    if not can_view_payments(callback.from_user.id):
        return await _deny(callback)
    await state.clear()
    await show_provider_list(callback)
    await callback.answer()


async def show_provider_list(target, *, force_new=False):
    if not can_view_payments(target.from_user.id):
        return await render_page(target, "system_access_denied", force_new=force_new)
    language = get_installation_locale()
    items = [{"title": item["title"], "configured": item["configured"],
              "callback": "admin_payment_provider:" + item["provider_id"] if item["source"] == "core" else "admin_placeholder"}
             for item in provider_diagnostics() if item["source"] != "core" or provider_admin_visible(item["provider_id"], language)]
    await render_page(target, "admin_payment_providers", context={"data": {"items": items}}, force_new=force_new)


def _choice_label(field, value, locale):
    if field == "receipt":
        key = "on" if value in ("1", True) else "off"
    elif field in {"method", "environment"}:
        key = "choice." + value
    else:
        return value
    return text(key, locale, namespace="payment_setup")


async def _show_provider(target, provider, *, execution, force_new=False):
    row = stock_provider_configuration(provider)
    data = {}
    for field, value in row["fields"].items():
        if isinstance(value, dict):
            value = "••••" if value["configured"] else "—"
        elif field in {"receipt", "method", "environment"}:
            value = _choice_label(field, value, execution.locale)
        data[field] = value or ("—" if field != "enabled" else False)
    if provider == "cardlink":
        username = (await target.bot.me()).username
        data["return_example"] = build_telegram_link(username, "payment_REFERENCE")
    await render_page(target, "admin_payment_setup_" + provider, context={"data": data}, execution=execution, force_new=force_new)


@router.callback_query(F.data.startswith("admin_payment_provider:"))
async def admin_payment_provider(callback: CallbackQuery, state: FSMContext):
    provider = callback.data.split(":", 1)[1]
    if not can_view_payments(callback.from_user.id) or provider not in PROVIDER_FIELDS:
        return await _deny(callback)
    await state.clear()
    await _show_provider(callback, provider, execution=build_telegram_execution_context(callback))
    await callback.answer()


async def _prompt(target, provider, field, state, *, execution, invalid=False):
    nonce = uuid.uuid4().hex[:12]
    choices = provider_field_choices(provider, field)
    await state.set_state(AdminStates.payment_provider_field)
    await state.update_data(payment_field=[provider, field, nonce])
    data = {"field": text(field, execution.locale, namespace="payment_setup"), "invalid": invalid,
            "choices": [{"label": _choice_label(field, value, execution.locale), "token": f"{nonce}:{index}"}
                        for index, value in enumerate(choices)]}
    if provider == "ya_seller":
        data["bot_url"] = build_telegram_link((await target.bot.me()).username)
    await render_page(target, f"admin_pay_field_{provider}_{field}", context={"data": data}, execution=execution,
                      force_new=isinstance(target, Message))


@router.callback_query(F.data.startswith("pay_field:"))
async def edit_field(callback: CallbackQuery, state: FSMContext):
    _, provider, field = callback.data.split(":", 2)
    if not can_manage_payments(callback.from_user.id) or field not in PROVIDER_FIELDS.get(provider, ()):
        return await _deny(callback)
    if callback.message.chat.type != "private":
        return await answer_page(callback, "admin_pay_private", show_alert=True)
    await _prompt(callback, provider, field, state, execution=build_telegram_execution_context(callback))
    await callback.answer()


async def _apply_field(target, state, provider, field, value):
    execution = build_telegram_execution_context(target)
    try:
        if isinstance(value, str) and not value.strip():
            raise ValueError("field value is empty")
        if field == "item_id" and "://" in value:
            match = re.fullmatch(r"https://(?:t\.me|telegram\.me)/Ya_SellerBot\?start=item-([A-Za-z0-9]+)(?:-[A-Za-z0-9_-]*)?", value, re.I)
            if not match:
                raise ValueError("invalid seller link")
            value = match[1]
        patch = {field: value}
        configure_stock_payment_provider(provider, patch, execution=execution)
    except ProviderConfigurationReviewRequired as exc:
        await _show_provider_change_review(target, state, provider, patch, exc.review, execution=execution, force_new=isinstance(target, Message))
    except (TypeError, ValueError):
        if field == "enabled":
            await render_page(target, "admin_payment_invalid_configuration", execution=execution)
        else:
            await _prompt(target, provider, field, state, execution=execution, invalid=True)
    else:
        await state.clear()
        await _show_provider(target, provider, execution=execution, force_new=isinstance(target, Message))


@router.message(AdminStates.payment_provider_field, F.text, ~F.text.startswith("/"))
async def save_field(message: Message, state: FSMContext):
    if not can_manage_payments(message.from_user.id) or message.chat.type != "private":
        return
    saved = (await state.get_data()).get("payment_field")
    if not saved:
        return
    provider, field, _ = saved
    if provider_field_choices(provider, field):
        return await _prompt(message, provider, field, state, execution=build_telegram_execution_context(message), invalid=True)
    value = get_message_text_for_storage(message, "plain")
    try:
        await message.delete()
    except Exception:
        pass
    await _apply_field(message, state, provider, field, value)


@router.callback_query(F.data.startswith("pay_choice:"))
async def choose_field(callback: CallbackQuery, state: FSMContext):
    saved = (await state.get_data()).get("payment_field")
    _, nonce, index = callback.data.split(":", 2)
    if (await state.get_state() != AdminStates.payment_provider_field.state or not saved or nonce != saved[2]
            or not index.isdecimal() or not can_manage_payments(callback.from_user.id)):
        return await _deny(callback)
    provider, field, _ = saved
    choices = provider_field_choices(provider, field)
    if int(index) >= len(choices):
        return await _deny(callback)
    value = choices[int(index)]
    await _apply_field(callback, state, provider, field, value == "1" if field == "receipt" else value)
    await callback.answer()


@router.callback_query(F.data.startswith("pay_enable:"))
async def set_enabled(callback: CallbackQuery, state: FSMContext):
    _, provider, value = callback.data.split(":", 2)
    if provider not in PROVIDER_FIELDS or value not in ("0", "1") or not can_manage_payments(callback.from_user.id):
        return await _deny(callback)
    await _apply_field(callback, state, provider, "enabled", value == "1")
    await callback.answer()


@router.callback_query(F.data.startswith("pay_visible:"))
@router.callback_query(F.data == "pay_visibility")
async def provider_visibility(callback: CallbackQuery):
    if not _owner(callback):
        return await _deny(callback)
    if ":" in callback.data:
        _, provider, value = callback.data.split(":", 2)
        if provider not in PROVIDER_FIELDS or value not in ("0", "1"):
            return await _deny(callback)
        set_setting(f"payment_provider.{provider}.visible", value)
    locale = get_installation_locale()
    items = []
    for provider in PROVIDER_FIELDS:
        visible = provider_admin_visible(provider, locale)
        items.append({"id": provider, "next": int(not visible), "visible": visible,
                      "label": stock_provider_configuration(provider)["title"]})
    await render_page(callback, "admin_pay_visibility", context={"data": {"items": items}})
    await callback.answer()


@router.callback_query(F.data == "pay_rates")
async def show_rates(callback: CallbackQuery, state: FSMContext):
    if not _owner(callback):
        return await _deny(callback)
    await state.clear()
    base = get_setting("base_currency", "RUB")
    from bot.services.payment_gateways.specs import REGIONAL_CURRENCY_EXPONENTS
    currencies = sorted({"RUB", "USD", "EUR", "XTR", "USDT", *REGIONAL_CURRENCY_EXPONENTS} - {base})
    items = [{"currency": currency, "label": currency + " · " + (conversion_rate(base, currency) or "—")} for currency in currencies]
    await render_page(callback, "admin_pay_rates", context={"data": {"base": base, "items": items}})
    await callback.answer()


@router.callback_query(F.data.startswith("pay_rate:"))
async def edit_rate(callback: CallbackQuery, state: FSMContext):
    if not _owner(callback):
        return await _deny(callback)
    target = callback.data.split(":", 1)[1]
    base = get_setting("base_currency", "RUB")
    await state.set_state(AdminStates.payment_rate)
    await state.update_data(payment_rate=[base, target])
    await render_page(callback, "admin_pay_rate_input", context={"data": {"base": base, "target": target, "rate": conversion_rate(base, target) or "—"}})
    await callback.answer()


@router.message(AdminStates.payment_rate, F.text, ~F.text.startswith("/"))
async def save_rate(message: Message, state: FSMContext):
    if not _owner(message):
        return
    rate = (await state.get_data()).get("payment_rate")
    if not rate:
        return
    base, target = rate
    execution = build_telegram_execution_context(message)
    try:
        set_conversion_rate(base, target, message.text, execution=execution)
    except ValueError:
        await render_page(message, "admin_pay_rate_input", context={"data": {"base": base, "target": target, "field": target,
                          "rate": conversion_rate(base,target) or "—", "invalid": True}}, execution=execution, force_new=True)
        return
    await state.clear()
    await render_page(message, "admin_pay_rate_saved", execution=execution, force_new=True)


async def _show_provider_change_review(target, state, provider_id, patch, review, *, execution, force_new=False):
    nonce = uuid.uuid4().hex
    await state.set_state(AdminStates.payment_provider_review)
    await state.update_data(provider_change={
        "provider_id": provider_id, "patch": patch, "confirmation": review["confirmation"], "nonce": nonce,
    })
    items = [{**item, "amount": format_minor(item["charge_amount_minor"], item["charge_currency"])} for item in review["items"]]
    visible = {key: value for key, value in review.items() if key != "confirmation"}
    await render_page(target, "admin_payment_provider_change_review", context={"data": {**visible, "items": items, "nonce": nonce}}, execution=execution, force_new=force_new)


@router.callback_query(F.data.startswith("admin_pay_cfg_apply:"))
async def confirm_provider_change(callback: CallbackQuery, state: FSMContext) -> None:
    if not can_manage_payments(callback.from_user.id):
        await answer_page(callback, "admin_business_denied", show_alert=True)
        return
    change = (await state.get_data()).get("provider_change")
    if (await state.get_state() != AdminStates.payment_provider_review.state or not change
            or change["nonce"] != str(callback.data).partition(":")[2]):
        await answer_page(callback, "admin_payment_invalid_configuration", show_alert=True)
        return
    execution = build_telegram_execution_context(callback)
    try:
        result = configure_stock_payment_provider(
            change["provider_id"], change["patch"], execution=execution, confirmation=change["confirmation"],
        )
    except ProviderConfigurationReviewRequired as review:
        await _show_provider_change_review(callback, state, change["provider_id"], change["patch"], review.review, execution=execution)
        await callback.answer()
        return
    except (ValueError, TypeError):
        await render_page(callback, "admin_payment_invalid_configuration", execution=execution)
        await callback.answer()
        return
    await state.clear()
    await render_page(callback, "admin_payment_provider_saved", context={"data": {"provider_id": change["provider_id"], "configured": bool(result["configured"])}}, execution=execution)
    await callback.answer()
