"""User-facing stock catalog navigation."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from bot.services.catalog import (
    format_price_minor,
    get_catalog_group,
    get_catalog_offer,
    get_catalog_product,
    list_catalog_groups,
    list_catalog_offers,
    list_catalog_products,
    normalize_catalog_key,
)
from bot.adapters.telegram.locale import resolve_telegram_locale_context as resolve_locale_context
from bot.utils.admin import can_manage_catalog
from bot.utils.page_renderer import render_page
from bot.utils.user_pages import pagination_data
from database.requests import get_setting


router = Router()
CATALOG_PAGE_SIZE = 8


def _message(target: CallbackQuery | Message) -> Message:
    return target.message if isinstance(target, CallbackQuery) else target


def _locale(target: CallbackQuery | Message) -> str:
    message = _message(target)
    return resolve_locale_context(
        actor_telegram_id=int(target.from_user.id),
        chat_id=int(message.chat.id),
        thread_id=int(getattr(message, "message_thread_id", None) or 0),
        telegram_locale=getattr(target.from_user, "language_code", None),
    ).locale


def _catalog_enabled() -> bool:
    return get_setting("catalog_enabled", "1") == "1"


async def show_catalog(
    target: CallbackQuery | Message,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    if not _catalog_enabled():
        await render_page(target, "catalog_disabled", force_new=force_new)
        return
    safe_page = max(int(page), 0)
    locale = _locale(target)
    groups, total = list_catalog_groups(
        locale=locale,
        offset=safe_page * CATALOG_PAGE_SIZE,
        limit=CATALOG_PAGE_SIZE,
    )
    if total == 0:
        await render_page(
            target,
            "catalog_empty",
            context={"data": {"can_manage_catalog": can_manage_catalog(target.from_user.id)}},
            force_new=force_new,
        )
        return
    if total == 1 and groups:
        await show_catalog_group(
            target, int(groups[0]["id"]), page=0, force_new=force_new
        )
        return
    await render_page(
        target,
        "catalog_groups",
        context={"data": {"groups": [{**item, "name_short": " ".join(str(item["name"]).split())[:62]} for item in groups],
                          **pagination_data(safe_page, total, CATALOG_PAGE_SIZE)}},
        force_new=force_new,
    )


async def show_catalog_group(
    target: CallbackQuery | Message,
    group_id: int,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    if not _catalog_enabled():
        await render_page(target, "catalog_disabled", force_new=force_new)
        return
    locale = _locale(target)
    group = get_catalog_group(int(group_id), locale=locale)
    if (
        group is None
        or bool(group["is_archived"])
        or not bool(group["is_active"])
        or not bool(group["is_visible"])
    ):
        await render_page(target, "catalog_unavailable", force_new=force_new)
        return
    safe_page = max(int(page), 0)
    products, total = list_catalog_products(
        int(group_id),
        locale=locale,
        offset=safe_page * CATALOG_PAGE_SIZE,
        limit=CATALOG_PAGE_SIZE,
    )
    if total == 0:
        await render_page(target, "catalog_unavailable", force_new=force_new)
        return
    for item in products:
        # Leave room for the stock icon and the availability text.
        label_space = 42 if item.get("sold_out") else 61
        if item.get("price_currency"):
            price = format_price_minor(item["min_price_minor"], item["price_currency"])
            item["display_price"] = price
            # Reserve the separator and the longest stock translation of "from ".
            label_space -= len(price) + 3 + (5 if item.get("price_varies") else 0)
        name = " ".join(str(item["name"]).split())
        limit = max(1, label_space)
        item["name_short"] = name if len(name) <= limit else name[:limit - 1].rstrip() + "…"
    _groups, group_total = list_catalog_groups(locale=locale, limit=1)
    await render_page(
        target,
        "catalog_products",
        context={
            "product_group": group["name"],
            "data": {"group_id": int(group_id), "products": products,
                     **pagination_data(safe_page, total, CATALOG_PAGE_SIZE)},
        },
        visibility={"catalog_root": group_total > 1},
        force_new=force_new,
        media_policy="runtime",
        runtime_media=group.get("media_file_id"),
        runtime_media_type=group.get("media_type"),
    )


async def show_catalog_product(
    target: CallbackQuery | Message,
    product_id: int,
    *,
    page: int = 0,
    force_new: bool = False,
) -> None:
    if not _catalog_enabled():
        await render_page(target, "catalog_disabled", force_new=force_new)
        return
    locale = _locale(target)
    product = get_catalog_product(int(product_id), locale=locale)
    if (
        product is None
        or bool(product["is_archived"])
        or not bool(product["is_active"])
        or not bool(product["is_visible"])
        or bool(product["group_is_archived"])
        or not bool(product["group_is_active"])
        or not bool(product["group_is_visible"])
    ):
        await render_page(target, "catalog_unavailable", force_new=force_new)
        return
    safe_page = max(int(page), 0)
    offers, total = list_catalog_offers(
        int(product_id),
        locale=locale,
        offset=safe_page * CATALOG_PAGE_SIZE,
        limit=CATALOG_PAGE_SIZE,
    )
    if total == 0:
        await render_page(target, "catalog_unavailable", force_new=force_new)
        return
    common = {
        "product": product,
        "product_group": product.get("group_name"),
        "data": {
            "product_id": int(product_id), "group_id": product["group_id"],
            "description": product.get("full_description") or product.get("short_description"),
            "offers": [
                {**item, "name_short": " ".join(str(item["name"]).split())[:max(1, 59 - len(str(item["price"])))]}
                for item in offers
            ],
            **pagination_data(safe_page, total, CATALOG_PAGE_SIZE),
        },
    }
    if total == 1 and offers:
        common["offer"] = offers[0]
        common["data"]["offer"] = offers[0]
        common["data"]["variant"] = offers[0]["name"] if offers[0]["name"] != product["name"] else ""
        common["data"]["sold_out"] = offers[0].get("stock_enabled") and offers[0].get("available_quantity") == 0
        page_key = "catalog_product_single_offer"
    else:
        page_key = "catalog_product"
    await render_page(
        target,
        page_key,
        context=common,
        force_new=force_new,
        media_policy="runtime",
        runtime_media=product.get("media_file_id"),
        runtime_media_type=product.get("media_type"),
    )


async def show_catalog_offer(
    target: CallbackQuery | Message,
    *,
    offer_id: int | None = None,
    offer_key: str | None = None,
    allow_hidden: bool = False,
    force_new: bool = False,
) -> bool:
    if not _catalog_enabled():
        await render_page(target, "catalog_disabled", force_new=force_new)
        return False
    locale = _locale(target)
    offer = get_catalog_offer(
        locale=locale,
        offer_id=offer_id,
        offer_key=offer_key,
        allow_hidden=allow_hidden,
    )
    if offer is None:
        await render_page(target, "catalog_unavailable", force_new=force_new)
        return False
    product = {
        "product_key": offer["product_key"],
        "name": offer["product_name"],
        "short_description": offer.get("short_description", ""),
        "full_description": offer.get("full_description", ""),
    }
    await render_page(
        target,
        "catalog_offer",
        context={"product": product, "offer": offer, "data": {"product_id": offer["product_id"], "offer": offer,
                 "direct_link": allow_hidden, "from_product": not allow_hidden,
                 "sold_out": offer.get("stock_enabled") and offer.get("available_quantity") == 0}},
        force_new=force_new,
        media_policy="runtime",
        runtime_media=offer.get("product_media_file_id"),
        runtime_media_type=offer.get("product_media_type"),
    )
    return True


async def show_catalog_deep_link(
    target: CallbackQuery | Message, payload: object, *, force_new: bool = False
) -> bool:
    raw = str(payload or "").strip()
    if not raw.startswith("offer_"):
        return False
    try:
        offer_key = normalize_catalog_key(raw.removeprefix("offer_"), field="offer_key")
    except ValueError:
        await render_page(target, "catalog_unavailable", force_new=force_new)
        return True
    await show_catalog_offer(
        target,
        offer_key=offer_key,
        allow_hidden=True,
        force_new=force_new,
    )
    return True


@router.message(Command("catalog"))
async def catalog_command(message: Message, command: CommandObject) -> None:
    argument = str(command.args or "").strip()
    if argument:
        try:
            offer_key = normalize_catalog_key(
                argument.removeprefix("offer:"), field="offer_key"
            )
        except ValueError:
            await render_page(message, "catalog_unavailable", force_new=True)
            return
        await show_catalog_offer(
            message,
            offer_key=offer_key,
            allow_hidden=True,
            force_new=True,
        )
        return
    await show_catalog(message, force_new=True)


@router.callback_query(F.data == "catalog")
async def catalog_callback(callback: CallbackQuery) -> None:
    await show_catalog(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("catalog_groups_page:"))
async def catalog_groups_page(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").rsplit(":", 1)[-1]
    await show_catalog(callback, page=int(raw) if raw.isdigit() else 0)
    await callback.answer()


@router.callback_query(F.data.startswith("catalog_group:"))
async def catalog_group_callback(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if len(parts) not in {2, 3} or not parts[1].isdigit():
        await render_page(callback, "catalog_unavailable")
        await callback.answer()
        return
    page = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else 0
    await show_catalog_group(callback, int(parts[1]), page=page)
    await callback.answer()


@router.callback_query(F.data.startswith("catalog_product:"))
async def catalog_product_callback(callback: CallbackQuery) -> None:
    parts = str(callback.data or "").split(":")
    if len(parts) not in {2, 3} or not parts[1].isdigit():
        await render_page(callback, "catalog_unavailable")
    else:
        page = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else 0
        await show_catalog_product(callback, int(parts[1]), page=page)
    await callback.answer()


@router.callback_query(F.data.startswith("catalog_offer:"))
async def catalog_offer_callback(callback: CallbackQuery) -> None:
    raw = str(callback.data or "").partition(":")[2]
    if not raw.isdigit():
        await render_page(callback, "catalog_unavailable")
    else:
        await show_catalog_offer(callback, offer_id=int(raw))
    await callback.answer()


__all__ = ["router", "show_catalog", "show_catalog_deep_link"]
