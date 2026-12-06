"""Hosted invoice creation and authoritative status checks for the commerce service."""
import hashlib
import json
from decimal import Decimal

from bot.services.money import currency_exponent


async def hosted_payment(provider, context, settings, *, check=False):
    from .common import ExpectedPayment
    from . import myfatoorah, nowpayments, paypal, paytabs, stripe

    adapters = {"myfatoorah": myfatoorah, "nowpayments": nowpayments, "paypal": paypal, "paytabs": paytabs, "stripe": stripe}
    adapter = adapters[provider]
    currency = context["charge_currency"]
    amount = Decimal(context["charge_amount_minor"]).scaleb(-currency_exponent(currency))
    external_id = context.get("provider_payment_id") or ""
    expected = ExpectedPayment(context["intent_id"], external_id, amount, currency, context["intent_id"])
    identity_fields = {"paypal": ("client_id", "environment"), "paytabs": ("profile_id", "region"),
                       "nowpayments": ("api_key",), "stripe": ("secret_key",), "myfatoorah": ("api_token", "region")}
    account = hashlib.sha256(json.dumps([settings.get(key) for key in identity_fields[provider]]).encode()).hexdigest()
    if check:
        metadata = context.get("provider_metadata") or {}
        if metadata.get("account") != account:
            from bot.services.payment_providers import PaymentProviderError
            raise PaymentProviderError("provider_account_changed", retryable=True)
        settings.update({key: metadata[key] for key in ("region", "environment", "profile_id") if key in metadata})
        status = await adapter.check(expected, settings, metadata)
        return {"status": status, "provider_payment_id": external_id,
                "amount_minor": context["charge_amount_minor"], "currency": currency, "metadata": metadata}
    result = await adapter.create(expected, settings, context["description"], context["return_url"])
    result["metadata"]["account"] = account
    return result
