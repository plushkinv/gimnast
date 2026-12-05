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


async def show_cart(target, *, page: int = 0):
    api = BusinessAPI(build_telegram_execution_context(target))
    cart = api.cart()
    page = min(max(page, 0), max((len(cart.items) - 1) // PAGE_SIZE, 0))
    rows = []
    for item in cart.items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        def action(kind, quantity=0):
            return f"cart_edit:{kind}:{item.id}:{quantity}:{cart.version}:{uuid4().hex[:16]}"
        rows.append({"id": item.id, "name": item.offer.name if item.offer else "", "available": item.offer is not None,
            "quantity": item.quantity, "amount": format_minor(item.offer.price_minor * item.quantity, item.offer.currency) if item.offer else "",
            "can_increase": item.offer is not None and item.offer.quantity_mode != "single" and item.quantity < 1_000_000,
            "can_decrease": item.quantity > 1, "increase": action("set", item.quantity + 1),
            "decrease": action("set", item.quantity - 1), "remove": action("remove")})
    await render_page(target, "cart", context={"data": {"items": rows, "has_items": bool(cart.items), "version": cart.version,
        "checkout": f"cart_checkout:{cart.version}:{uuid4().hex[:16]}:{int(cart.checkout_status in {'canceled', 'expired'})}", "clear": f"cart_clear:{cart.version}:{uuid4().hex[:16]}",
        **pagination_data(page, len(cart.items), PAGE_SIZE)}})


@router.message(Command("cart"))
async def cart_command(message):
    await show_cart(message)


@router.callback_query(F.data == "cart")
@router.callback_query(F.data.startswith("cart_page:"))
async def cart_open(callback):
    page = str(callback.data).partition(":")[2]
    await show_cart(callback, page=int(page) if page.isdigit() else 0)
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
    await show_cart(callback)
    await callback.answer()
