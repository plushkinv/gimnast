"""Signed Ya.Seller invoice references and authenticated return to Telegram."""
import hashlib
import hmac
import re
import secrets
from bot.utils.telegram_links import build_telegram_link

_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def _signature(payload, secret):
    digest = hmac.new(secret.encode(), payload.encode("ascii"), hashlib.sha256).digest()[:11]
    number = int.from_bytes(digest, "big")
    result = ""
    while number:
        number, digit = divmod(number, 62)
        result = _ALPHABET[digit] + result
    return result or "0"


def create_seller_invoice(context, item_id):
    invoice = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    amount = context["charge_amount_minor"]
    return {"status": "pending", "provider_payment_id": invoice,
            "payment_url": build_telegram_link("Ya_SellerBot", f"item-{item_id}---{invoice}-{amount}"),
            "metadata": {"item_id": item_id}}


async def confirm_seller_return(argument, *, execution):
    from database.requests import get_setting, get_seller_intent_id
    from bot.services.payments import confirm_provider_payment, get_payment_intent_for_user

    match = re.fullmatch(r"bill1-([A-Za-z0-9]{8})-([A-Za-z0-9]+)-([1-9_])-(_)-([1-9][0-9]{0,15})-([A-Za-z0-9]{1,16})", argument)
    secret = get_setting("payment_provider.ya_seller.signing_key", "")
    if not match or not secret or not hmac.compare_digest(_signature(argument.rsplit("-", 1)[0], secret), match[6]):
        raise ValueError("invalid payment acknowledgement")
    public_id = get_seller_intent_id(match[1], execution.require_actor())
    intent = get_payment_intent_for_user(public_id, execution=execution) if public_id else None
    if not intent or intent["provider_metadata"].get("item_id") != match[2]:
        raise ValueError("invalid payment acknowledgement")
    await confirm_provider_payment(execution=execution, payload=public_id, provider_id="ya_seller",
                                   total_amount=int(match[5]), currency="USDT", provider_payment_id=match[1])
    return public_id
