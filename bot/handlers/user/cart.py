"""Telegram presentation over the shared versioned cart API."""

from uuid import uuid4

from aiogram import F, Router
from aiogram.filters import Command

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.adapters.telegram.page_delivery import answer_page
from bot.application.api import BusinessAPI, BusinessError
from bot.services.money import format_minor
from bot.utils.page_renderer import render_page
from bot.utils.user_pages import pagination_data

router = Router()
PAGE_SIZE = 8


def _cart_line(item):
    offer = item.offer
    product = (offer.product_name or offer.name) if offer else ""
    variant = offer.name if offer and offer.name != product else ""
    label = " · ".join(filter(None, (product, variant)))
    available = bool(offer and (not offer.stock_enabled or (offer.available_quantity or 0) >= item.quantity))
    return {"id": item.id, "product": product, "variant": variant, "label": " ".join(label.split())[:55],
            "quantity": item.quantity, "available": available,
            "amount": format_minor(offer.price_minor * item.quantity, offer.currency) if offer else ""}


async def show_cart(target, *, page: int = 0):
    cart = BusinessAPI(build_telegram_execution_context(target)).cart()
    page = min(max(page, 0), max((len(cart.items) - 1) // PAGE_SIZE, 0))
    totals = {}
    for item in cart.items:
        if item.offer:
            currency = item.offer.currency
            totals[currency] = totals.get(currency, 0) + item.quantity * item.offer.price_minor
    lines = [_cart_line(item) for item in cart.items]
    rows = lines[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    restart = cart.checkout_status in {"canceled", "expired"}
    previous = cart.checkout_public_order_id if not restart else None
    purchasable = bool(cart.items) and cart.checkout_issue is None
    await render_page(target, "cart", context={"data": {
        "items": rows, "has_items": bool(cart.items), "can_clear": len(cart.items) > 1, "can_checkout": purchasable and not previous,
        "checkout": f"cart_checkout:{cart.version}:{uuid4().hex[:16]}:{int(restart)}",
        "previous_order": previous, "blocked": cart.checkout_issue == "unavailable" and not previous,
        "mixed_currency": cart.checkout_issue == "mixed_currency" and not previous,
        "subtotal": " + ".join(format_minor(amount, currency) for currency, amount in totals.items())
                    if all(item.offer for item in cart.items) else "",
        **pagination_data(page, len(cart.items), PAGE_SIZE),
    }})


async def show_cart_item(target, item_id: int):
    cart = BusinessAPI(build_telegram_execution_context(target)).cart()
    for index, item in enumerate(cart.items):
        if item.id != item_id:
            continue
        def action(kind, quantity=0):
            return f"cart_edit:{kind}:{item.id}:{quantity}:{cart.version}:{uuid4().hex[:12]}"
        offer = item.offer
        await render_page(target, "cart_item", context={"data": {
            **_cart_line(item), "page": index // PAGE_SIZE,
            "can_decrease": item.quantity > 1 and offer is not None,
            "can_increase": bool(offer and offer.quantity_mode != "single" and item.quantity < 1_000_000
                                 and (not offer.stock_enabled or item.quantity < (offer.available_quantity or 0))),
            "increase": action("set", item.quantity + 1), "decrease": action("set", item.quantity - 1),
            "remove": action("remove"),
        }})
        return
    await show_cart(target)


@router.message(Command("cart"))
async def cart_command(message):
    await show_cart(message)


@router.callback_query(F.data == "cart")
@router.callback_query(F.data.startswith("cart_page:"))
async def cart_open(callback):
    page = str(callback.data).partition(":")[2]
    await show_cart(callback, page=int(page) if page.isdigit() else 0)
    await callback.answer()


@router.callback_query(F.data.startswith("cart_item:"))
async def cart_item_open(callback):
    item_id = str(callback.data).partition(":")[2]
    if item_id.isdigit():
        await show_cart_item(callback, int(item_id))
    else:
        await show_cart(callback)
    await callback.answer()


@router.callback_query(F.data == "cart_clear_prompt")
async def confirm_clear(callback):
    cart = BusinessAPI(build_telegram_execution_context(callback)).cart()
    if cart.items:
        await render_page(callback, "cart_confirm_clear", context={"data": {
            "clear": f"cart_clear:{cart.version}:{uuid4().hex[:16]}",
        }})
    else:
        await show_cart(callback)
    await callback.answer()


@router.callback_query(F.data.startswith("cart_add:"))
@router.callback_query(F.data.startswith("cart_edit:"))
@router.callback_query(F.data.startswith("cart_clear:"))
@router.callback_query(F.data.startswith("cart_checkout:"))
async def cart_mutation(callback):
    parts = str(callback.data or "").split(":")
    api = BusinessAPI(build_telegram_execution_context(callback))
    key = str(callback.data)
    try:
        if parts[0] == "cart_add" and len(parts) == 4:
            api.add_cart_item(offer_id=int(parts[1]), quantity=1, expected_version=int(parts[2]), idempotency_key=key)
        elif parts[0] == "cart_edit" and len(parts) == 6:
            if parts[1] == "set":
                api.set_cart_item(int(parts[2]), quantity=int(parts[3]), expected_version=int(parts[4]), idempotency_key=key)
            elif parts[1] == "remove":
                api.remove_cart_item(int(parts[2]), expected_version=int(parts[4]), idempotency_key=key)
            else:
                raise ValueError("invalid cart action")
        elif parts[0] == "cart_clear" and len(parts) == 3:
            api.clear_cart(expected_version=int(parts[1]), idempotency_key=key)
        elif parts[0] == "cart_checkout" and len(parts) == 4:
            result = api.checkout_cart(expected_version=int(parts[1]), idempotency_key=key, restart=parts[3] == "1")
            from .orders import _continue_order
            await _continue_order(callback, result.order.public_order_id)
            await callback.answer()
            return
        else:
            raise ValueError("invalid cart action")
    except (BusinessError, ValueError):
        await answer_page(callback, "cart_changed", show_alert=True)
        await show_cart(callback)
        return
    if parts[:2] == ["cart_edit", "set"]:
        await show_cart_item(callback, int(parts[2]))
    else:
        await show_cart(callback)
    await callback.answer()
