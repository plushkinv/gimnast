"""Closed stock providers and bounded Extension payment-provider dispatch."""

from __future__ import annotations
from localization.runtime import ui_text

from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission

import asyncio
import base64
import inspect
import hashlib
import hmac
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

import aiohttp

from bot.services.money import MAX_MONEY_MINOR, currency_exponent, normalize_currency
from bot.utils.http_body import read_limited_body
from database.requests import get_setting, get_user_balance_record, set_settings


_STOCK_CREATE_ADAPTERS: dict[str, Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any]]]] = {}


def register_stock_provider_create_adapter(provider_id: str, handler: Callable) -> None:
    """Bind an installation-owned transport without exposing it to business calls."""
    if provider_id not in {"telegram_stars", "telegram_payments"} or not callable(handler):
        raise ValueError("unsupported stock provider adapter")
    _STOCK_CREATE_ADAPTERS[provider_id] = handler


PAYMENT_PURPOSES = frozenset({"order_payment", "balance_topup"})
EXTENSION_PROVIDER_TIMEOUT_SECONDS = 30
STOCK_PAYMENT_PROVIDER_IDS = (
    "telegram_stars",
    "crypto_pay",
    "telegram_payments",
    "yookassa",
    "wata",
    "platega",
    "cardlink",
    "balance",
    "demo",
)
_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_SAFE_URL_SCHEMES = frozenset({"https", "tg"})
_SECRET_FIELDS = frozenset({"api_token", "provider_token", "secret", "secret_key", "token"})


class PaymentProviderError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = str(code)[:128]
        self.retryable = bool(retryable)
        self.detail = str(detail)[:512]


@dataclass(frozen=True)
class ProviderResult:
    status: str
    provider_payment_id: str | None = None
    payment_url: str | None = None
    amount_minor: int | None = None
    currency: str | None = None
    metadata: Mapping[str, Any] | None = None


ProviderHandler = Callable[[Mapping[str, Any]], Any | Awaitable[Any]]


@dataclass(frozen=True)
class PaymentProviderDefinition:
    provider_id: str
    title: str
    label: str
    presentation: str
    purposes: frozenset[str]
    currencies: frozenset[str]
    auto_check_seconds: int | None
    source: str = "core"
    extension_id: str | None = None
    create_handler: ProviderHandler | None = None
    check_handler: ProviderHandler | None = None


def _stock_titles():
    return {
        "telegram_stars": ("Telegram Stars", "⭐ Telegram Stars", "telegram_invoice"),
        "crypto_pay": ("Crypto Pay", "💎 Crypto Pay", "link"),
        "telegram_payments": ("Telegram Payments", "💳 Telegram Payments", "telegram_invoice"),
        "yookassa": (ui_text('runtime.6354bcbcbc98'), ui_text('runtime.0dcb2f8a1113'), "link"),
        "wata": ("WATA", "🌊 WATA", "link"),
        "platega": ("Platega", "💸 Platega", "link"),
        "cardlink": ("Cardlink", "🔗 Cardlink", "link"),
        "balance": (ui_text('runtime.45e15293bfbc'), ui_text('runtime.ee2d4e518a09'), "internal"),
        "demo": (ui_text('runtime.8431201c8e2f'), ui_text('runtime.cb536cac7c8b'), "demo"),
    }

_STOCK_CURRENCIES = {
    "telegram_stars": frozenset({"XTR"}),
    "crypto_pay": frozenset({"RUB", "USD", "EUR"}),
    "telegram_payments": frozenset({"*"}),
    "yookassa": frozenset({"RUB"}),
    "wata": frozenset({"RUB"}),
    "platega": frozenset({"RUB"}),
    "cardlink": frozenset({"RUB"}),
    "balance": frozenset({"*"}),
    "demo": frozenset({"*"}),
}
_STOCK_PURPOSES = {
    provider_id: (
        frozenset({"order_payment"})
        if provider_id == "balance"
        else PAYMENT_PURPOSES
    )
    for provider_id in STOCK_PAYMENT_PROVIDER_IDS
}
_AUTO_CHECK_SECONDS = {
    "telegram_stars": None,
    "telegram_payments": None,
    "balance": None,
    "demo": None,
    "crypto_pay": 120,
    "yookassa": 120,
    "wata": 120,
    "platega": 120,
    "cardlink": 120,
}
_STOCK_MINIMUM_MINOR = {
    "yookassa": 100,
    "wata": 1_000,
    "platega": 1_000,
    "cardlink": 1_000,
}


_PROVIDER_CONFIG_FIELDS = {
    "telegram_stars": frozenset({"enabled"}),
    "crypto_pay": frozenset({"enabled", "api_token"}),
    "telegram_payments": frozenset({"enabled", "provider_token"}),
    "yookassa": frozenset({"enabled", "shop_id", "secret_key"}),
    "wata": frozenset({"enabled", "token"}),
    "platega": frozenset({"enabled", "merchant_id", "secret"}),
    "cardlink": frozenset({"enabled", "shop_id", "api_token"}),
    "balance": frozenset({"enabled"}),
    "demo": frozenset({"enabled"}),
}


def normalize_provider_id(value: object) -> str:
    provider_id = str(value or "").strip().casefold()
    if not _PROVIDER_ID_RE.fullmatch(provider_id):
        raise ValueError("invalid payment provider id")
    return provider_id


def _setting_key(provider_id: str, field: str) -> str:
    return f"payment_provider.{provider_id}.{field}"


def _config(provider_id: str, field: str, default: str = "") -> str:
    return str(get_setting(_setting_key(provider_id, field), default) or "").strip()


def _configured(provider_id: str) -> bool:
    if _config(provider_id, "enabled", "0") != "1":
        return False
    required = {
        "crypto_pay": ("api_token",),
        "telegram_payments": ("provider_token",),
        "yookassa": ("shop_id", "secret_key"),
        "wata": ("token",),
        "platega": ("merchant_id", "secret"),
        "cardlink": ("shop_id", "api_token"),
    }.get(provider_id, ())
    return all(_config(provider_id, field) for field in required)


class ProviderConfigurationReviewRequired(ValueError):
    def __init__(self, review: Mapping[str, Any]):
        super().__init__("open payments require review before changing credentials")
        self.review = dict(review)


def configure_stock_payment_provider(
    provider_id: object,
    patch: Mapping[str, Any],
    *, execution: ExecutionContext,
    confirmation: str | None = None,
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.payments.manage")
    normalized = normalize_provider_id(provider_id)
    if normalized not in STOCK_PAYMENT_PROVIDER_IDS:
        raise ValueError("only stock provider configuration is supported")
    if not isinstance(patch, Mapping):
        raise TypeError("provider configuration patch must be an object")
    unknown = set(patch) - _PROVIDER_CONFIG_FIELDS[normalized]
    if unknown:
        raise ValueError(f"unsupported provider configuration fields: {sorted(unknown)}")
    values: dict[str, str] = {}
    for field, raw in patch.items():
        if field == "enabled":
            if not isinstance(raw, bool):
                raise ValueError("enabled must be bool")
            values[_setting_key(normalized, field)] = "1" if raw else "0"
            continue
        if not isinstance(raw, str):
            raise ValueError(f"{field} must be a string")
        text = raw.strip()
        if len(text) > 512 or "\n" in text or "\r" in text:
            raise ValueError(f"{field} is invalid or too long")
        values[_setting_key(normalized, field)] = text
    current = {_setting_key(normalized, field): get_setting(_setting_key(normalized, field)) for field in _PROVIDER_CONFIG_FIELDS[normalized]}
    if patch.get("enabled") is True:
        complete = {
            field: values.get(_setting_key(normalized, field), current[_setting_key(normalized, field)])
            for field in _PROVIDER_CONFIG_FIELDS[normalized]
            if field != "enabled"
        }
        if any(not value for value in complete.values()):
            raise ValueError("provider credentials must be configured before enabling")
    if values:
        from database.requests import list_payment_intent_records

        credentials_changed = any(key != _setting_key(normalized, "enabled") and value != (current[key] or "") for key, value in values.items())
        if credentials_changed:
            rows, total = list_payment_intent_records(provider_id=normalized, open_only=True, limit=20)
            if total:
                token = hashlib.sha256(json.dumps(
                    {"actor": execution.actor_id, "provider": normalized, "current": current, "patch": values},
                    sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest()
                identity_field = {"yookassa": "shop_id", "cardlink": "shop_id", "platega": "merchant_id"}.get(normalized)
                removed = any(not value for key, value in values.items() if key != _setting_key(normalized, "enabled"))
                account_changed = identity_field is not None and _setting_key(normalized, identity_field) in values and values[_setting_key(normalized, identity_field)] != current[_setting_key(normalized, identity_field)]
                if confirmation is None or not hmac.compare_digest(str(confirmation), token):
                    raise ProviderConfigurationReviewRequired({
                        "confirmation": token, "provider_id": normalized, "total": total,
                        "account_changed": account_changed, "identity_unknown": identity_field is None,
                        "key_rotation": identity_field is not None and not account_changed and not removed,
                        "credentials_removed": removed,
                        "items": [{key: row.get(key) for key in ("id", "intent_id", "order_id", "status", "charge_amount_minor", "charge_currency")} for row in rows],
                        "has_more": total > len(rows),
                    })
        set_settings(values, expected=current)
    return stock_provider_configuration(normalized)


def stock_provider_configuration(provider_id: object) -> dict[str, Any]:
    normalized = normalize_provider_id(provider_id)
    if normalized not in STOCK_PAYMENT_PROVIDER_IDS:
        raise ValueError("unknown stock payment provider")
    fields: dict[str, Any] = {}
    for field in sorted(_PROVIDER_CONFIG_FIELDS[normalized]):
        raw = _config(normalized, field, "0" if field == "enabled" else "")
        if field == "enabled":
            fields[field] = raw == "1"
        elif field in _SECRET_FIELDS:
            fields[field] = {"configured": bool(raw), "masked": "••••" if raw else ""}
        else:
            fields[field] = raw
    return {
        "provider_id": normalized,
        "title": _stock_titles()[normalized][0],
        "configured": _configured(normalized),
        "fields": fields,
    }


def _stock_definition(provider_id: str) -> PaymentProviderDefinition:
    title, label, presentation = _stock_titles()[provider_id]
    return PaymentProviderDefinition(
        provider_id=provider_id,
        title=title,
        label=label,
        presentation=presentation,
        purposes=_STOCK_PURPOSES[provider_id],
        currencies=_STOCK_CURRENCIES[provider_id],
        auto_check_seconds=_AUTO_CHECK_SECONDS[provider_id],
    )


def _extension_definition(provider_id: str) -> PaymentProviderDefinition | None:
    try:
        from bot.extensions.registry import get_payment_provider_registration

        registration = get_payment_provider_registration(provider_id)
    except (ImportError, KeyError, ValueError):
        return None
    if registration is None:
        return None
    return PaymentProviderDefinition(
        provider_id=str(registration.provider_id),
        title=str(registration.title),
        label=str(registration.label),
        presentation="link",
        purposes=frozenset(registration.purposes),
        currencies=frozenset(registration.currencies),
        auto_check_seconds=registration.auto_check_seconds,
        source="extension",
        extension_id=str(registration.extension_id),
        create_handler=registration.create_handler,
        check_handler=registration.check_handler,
    )


def get_payment_provider(provider_id: object) -> PaymentProviderDefinition | None:
    normalized = normalize_provider_id(provider_id)
    if normalized in STOCK_PAYMENT_PROVIDER_IDS:
        return _stock_definition(normalized)
    return _extension_definition(normalized)


def list_payment_providers() -> list[PaymentProviderDefinition]:
    providers = [_stock_definition(provider_id) for provider_id in STOCK_PAYMENT_PROVIDER_IDS]
    try:
        from bot.extensions.registry import list_payment_provider_registrations

        extension_ids = [item.provider_id for item in list_payment_provider_registrations()]
    except ImportError:
        extension_ids = []
    providers.extend(
        definition
        for provider_id in extension_ids
        if (definition := _extension_definition(provider_id)) is not None
    )
    return providers


def provider_supports(
    provider: PaymentProviderDefinition,
    *,
    purpose: str,
    currency: str,
) -> bool:
    normalized_currency = normalize_currency(currency)
    if provider.provider_id == "telegram_payments" and normalized_currency == "XTR":
        return False
    return (
        str(purpose) in provider.purposes
        and ("*" in provider.currencies or normalized_currency in provider.currencies)
    )


def provider_is_available(
    provider: PaymentProviderDefinition,
    *,
    purpose: str,
    currency: str,
    user_id: int,
    amount_minor: int,
) -> bool:
    if get_setting("payments_enabled", "1") != "1":
        return False
    if not provider_supports(provider, purpose=purpose, currency=currency):
        return False
    if provider.source == "core" and not _configured(provider.provider_id):
        return False
    minimum = _STOCK_MINIMUM_MINOR.get(provider.provider_id, 1)
    if int(amount_minor) < minimum:
        return False
    if provider.provider_id == "balance":
        return get_user_balance_record(int(user_id), normalize_currency(currency)) >= int(amount_minor)
    return True


def available_payment_providers(
    *,
    purpose: str,
    currency: str,
    user_id: int,
    amount_minor: int,
) -> list[PaymentProviderDefinition]:
    return [
        provider
        for provider in list_payment_providers()
        if provider_is_available(
            provider,
            purpose=purpose,
            currency=currency,
            user_id=int(user_id),
            amount_minor=int(amount_minor),
        )
    ]


def provider_snapshot(provider: PaymentProviderDefinition) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "provider_id": provider.provider_id,
        "title": provider.title,
        "presentation": provider.presentation,
        "purposes": sorted(provider.purposes),
        "currencies": sorted(provider.currencies),
        "source": provider.source,
        "extension_id": provider.extension_id,
        "auto_check_seconds": provider.auto_check_seconds,
    }


def _safe_url(value: object | None) -> str | None:
    if value in {None, ""}:
        return None
    url = str(value).strip()
    parsed = urlparse(url)
    if len(url) > 2048 or parsed.scheme not in _SAFE_URL_SCHEMES or not parsed.netloc:
        raise PaymentProviderError("invalid_payment_url", retryable=False)
    return url


def _metadata(value: object | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise PaymentProviderError("invalid_provider_metadata", retryable=False)
    try:
        encoded = json.dumps(
            dict(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise PaymentProviderError("invalid_provider_metadata", retryable=False) from exc
    if len(encoded.encode("utf-8")) > 16_384:
        raise PaymentProviderError("provider_metadata_too_large", retryable=False)
    decoded = json.loads(encoded)
    return decoded if isinstance(decoded, dict) else {}


def normalize_provider_result(value: object, *, require_amount: bool = False) -> ProviderResult:
    if isinstance(value, ProviderResult):
        raw = {
            "status": value.status,
            "provider_payment_id": value.provider_payment_id,
            "payment_url": value.payment_url,
            "amount_minor": value.amount_minor,
            "currency": value.currency,
            "metadata": value.metadata,
        }
    else:
        if not isinstance(value, Mapping):
            raise PaymentProviderError("invalid_provider_result", retryable=False)
        raw = dict(value)
    status = str(raw.get("status") or "pending").strip().casefold()
    aliases = {
        "active": "pending",
        "created": "pending",
        "in_progress": "pending",
        "new": "pending",
        "open": "pending",
        "opened": "pending",
        "closed": "pending",
        "processing": "pending",
        "waiting_for_capture": "pending",
        "paid": "succeeded",
        "success": "succeeded",
        "confirmed": "succeeded",
        "completed": "succeeded",
        "cancelled": "canceled",
        "expired": "canceled",
        "declined": "canceled",
        "fail": "failed",
    }
    status = aliases.get(status, status)
    if status not in {"pending", "succeeded", "canceled", "failed", "ambiguous"}:
        raise PaymentProviderError("invalid_provider_status", retryable=False)
    amount = raw.get("amount_minor")
    if amount is not None and (
        isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0
    ):
        raise PaymentProviderError("invalid_provider_amount", retryable=False)
    currency = normalize_currency(raw["currency"]) if raw.get("currency") else None
    result = ProviderResult(
        status=status,
        provider_payment_id=(str(raw.get("provider_payment_id") or "").strip() or None),
        payment_url=_safe_url(raw.get("payment_url")),
        amount_minor=int(amount) if amount is not None else None,
        currency=currency,
        metadata=_metadata(raw.get("metadata")),
    )
    if require_amount and result.status == "succeeded" and (
        result.amount_minor is None or result.currency is None
    ):
        raise PaymentProviderError("provider_confirmation_missing_amount", retryable=False)
    return result


async def _invoke(
    handler: ProviderHandler, context: Mapping[str, Any], *,
    execution: ExecutionContext, extension_id: str,
) -> Any:
    from bot.extensions.runtime_context import extension_execution_context, extension_invocation

    with extension_execution_context(execution, surface="business"), extension_invocation(extension_id, "business"):
        if inspect.iscoroutinefunction(handler):
            result = handler(dict(context))
        else:
            result = await asyncio.to_thread(handler, dict(context))
        if inspect.isawaitable(result):
            result = await result
        return result


async def create_provider_payment(
    provider: PaymentProviderDefinition,
    context: Mapping[str, Any],
    *, execution: ExecutionContext,
) -> ProviderResult:
    if provider.source == "extension":
        if provider.create_handler is None:
            raise PaymentProviderError("provider_create_unavailable", retryable=False)
        public_context = dict(context)
        try:
            value = await asyncio.wait_for(
                _invoke(provider.create_handler, public_context, execution=execution, extension_id=str(provider.extension_id)),
                timeout=EXTENSION_PROVIDER_TIMEOUT_SECONDS,
            )
        except PaymentProviderError:
            raise
        except asyncio.TimeoutError as exc:
            raise PaymentProviderError(
                "extension_provider_timeout", retryable=True
            ) from exc
        except Exception as exc:
            raise PaymentProviderError(
                "extension_provider_create_error",
                retryable=False,
                detail=type(exc).__name__,
            ) from exc
        return normalize_provider_result(value)
    return normalize_provider_result(
        await _create_stock_payment(provider.provider_id, context, execution=execution)
    )


async def check_provider_payment(
    provider: PaymentProviderDefinition,
    context: Mapping[str, Any],
    *, execution: ExecutionContext,
) -> ProviderResult:
    if provider.source == "extension":
        if provider.check_handler is None:
            raise PaymentProviderError("provider_check_unavailable", retryable=False)
        try:
            value = await asyncio.wait_for(
                _invoke(provider.check_handler, dict(context), execution=execution, extension_id=str(provider.extension_id)),
                timeout=EXTENSION_PROVIDER_TIMEOUT_SECONDS,
            )
        except PaymentProviderError:
            raise
        except asyncio.TimeoutError as exc:
            raise PaymentProviderError(
                "extension_provider_timeout", retryable=True
            ) from exc
        except Exception as exc:
            raise PaymentProviderError(
                "extension_provider_check_error",
                retryable=False,
                detail=type(exc).__name__,
            ) from exc
        return normalize_provider_result(value, require_amount=True)
    return normalize_provider_result(
        await _check_stock_payment(provider.provider_id, context), require_amount=True
    )


def _decimal_amount(amount_minor: int, currency: str) -> str:
    exponent = currency_exponent(currency)
    return f"{Decimal(int(amount_minor)) / Decimal(10**exponent):.{exponent}f}"


def _minor_from_decimal(value: object, currency: str) -> int:
    try:
        decimal = Decimal(str(value))
        if not decimal.is_finite():
            raise InvalidOperation
        exponent = currency_exponent(currency)
        scaled = decimal * Decimal(10**exponent)
        if (
            scaled != scaled.to_integral_value()
            or scaled <= 0
            or scaled > MAX_MONEY_MINOR
        ):
            raise InvalidOperation
        return int(scaled)
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise PaymentProviderError(
            "provider_amount_invalid", retryable=False
        ) from exc



async def _request_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    json_body: Mapping[str, Any] | None = None,
    data: Mapping[str, str] | None = None,
    params: Mapping[str, str] | None = None,
    expected: tuple[int, ...] = (200, 201),
) -> dict[str, Any]:
    timeout = aiohttp.ClientTimeout(total=20, connect=8, sock_read=12)
    try:
        async with aiohttp.ClientSession(timeout=timeout, raise_for_status=False) as session:
            async with session.request(
                method,
                url,
                headers=dict(headers or {}),
                json=dict(json_body) if json_body is not None else None,
                data=dict(data) if data is not None else None,
                params=dict(params) if params is not None else None,
                allow_redirects=False,
            ) as response:
                body = await read_limited_body(response.content, 1_048_576)
                if len(body) > 1_048_576:
                    raise PaymentProviderError("provider_response_too_large", retryable=False)
                if response.status not in expected:
                    raise PaymentProviderError(
                        f"provider_http_{response.status}",
                        retryable=response.status == 429 or response.status >= 500,
                    )
    except PaymentProviderError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise PaymentProviderError(
            "provider_network_error", retryable=True, detail=type(exc).__name__
        ) from exc
    try:
        decoded = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PaymentProviderError("provider_response_invalid", retryable=False) from exc
    if not isinstance(decoded, dict):
        raise PaymentProviderError("provider_response_invalid", retryable=False)
    return decoded


def _return_url(context: Mapping[str, Any]) -> str:
    return str(context.get("return_url") or "")

async def _create_stock_payment(
    provider_id: str,
    context: Mapping[str, Any],
    *, execution: ExecutionContext,
) -> Mapping[str, Any]:
    amount_minor = int(context["charge_amount_minor"])
    currency = normalize_currency(context["charge_currency"])
    intent_id = str(context["intent_id"])
    description = str(context.get("description") or ui_text('runtime.737b293f129b'))[:255]
    if provider_id == "balance":
        return {
            "status": "succeeded",
            "provider_payment_id": intent_id,
            "amount_minor": amount_minor,
            "currency": currency,
        }
    if provider_id == "demo":
        return {"status": "pending", "provider_payment_id": intent_id}
    if provider_id in {"telegram_stars", "telegram_payments"}:
        handler = _STOCK_CREATE_ADAPTERS.get(provider_id)
        if handler is None:
            raise PaymentProviderError("provider_transport_unavailable", retryable=True)
        return await handler(dict(context), execution=execution)
    amount = _decimal_amount(amount_minor, currency)
    return_url = _return_url(context)
    if provider_id == "crypto_pay":
        data = await _request_json(
            "POST",
            "https://pay.crypt.bot/api/createInvoice",
            headers={"Crypto-Pay-API-Token": _config(provider_id, "api_token")},
            json_body={
                "currency_type": "fiat",
                "fiat": currency,
                "amount": amount,
                "description": description,
                "payload": intent_id,
                "expires_in": 3600,
            },
        )
        payload = data.get("result")
        if not data.get("ok") or not isinstance(payload, Mapping):
            raise PaymentProviderError("crypto_pay_contract_error", retryable=False)
        return {
            "status": str(payload.get("status") or "pending"),
            "provider_payment_id": str(payload.get("invoice_id") or "") or None,
            "payment_url": payload.get("bot_invoice_url") or payload.get("mini_app_invoice_url"),
            "metadata": {"payload": str(payload.get("payload") or "")},
        }
    if provider_id == "yookassa":
        credentials = base64.b64encode(
            f"{_config(provider_id, 'shop_id')}:{_config(provider_id, 'secret_key')}".encode()
        ).decode()
        data = await _request_json(
            "POST",
            "https://api.yookassa.ru/v3/payments",
            headers={
                "Authorization": f"Basic {credentials}",
                "Idempotence-Key": intent_id,
                "Content-Type": "application/json",
            },
            json_body={
                "amount": {"value": amount, "currency": currency},
                "capture": True,
                "confirmation": {"type": "redirect", "return_url": return_url},
                "description": description,
                "metadata": {"payment_intent_id": intent_id},
            },
        )
        confirmation = data.get("confirmation") or {}
        return {
            "status": data.get("status") or "pending",
            "provider_payment_id": data.get("id"),
            "payment_url": confirmation.get("confirmation_url") if isinstance(confirmation, Mapping) else None,
        }
    if provider_id == "wata":
        data = await _request_json(
            "POST",
            "https://api.wata.pro/api/h2h/links/",
            headers={"Authorization": f"Bearer {_config(provider_id, 'token')}"},
            json_body={
                "amount": float(amount),
                "currency": currency,
                "description": description,
                "orderId": intent_id,
                "successRedirectUrl": return_url,
                "failRedirectUrl": return_url,
            },
        )
        return {
            "status": data.get("status") or "pending",
            "provider_payment_id": data.get("id") or data.get("linkId") or data.get("uuid"),
            "payment_url": data.get("url") or data.get("paymentUrl"),
        }
    if provider_id == "platega":
        data = await _request_json(
            "POST",
            "https://app.platega.io/v2/transaction/process",
            headers={
                "X-MerchantId": _config(provider_id, "merchant_id"),
                "X-Secret": _config(provider_id, "secret"),
            },
            json_body={
                "paymentDetails": {"amount": float(amount), "currency": currency},
                "description": description,
                "return": return_url,
                "failedUrl": return_url,
                "payload": intent_id,
                "metadata": {"userId": str(context.get("user_id") or "")},
            },
        )
        return {
            "status": data.get("status") or "pending",
            "provider_payment_id": data.get("id") or data.get("transactionId") or data.get("uuid"),
            "payment_url": data.get("redirect") or data.get("redirectUrl") or data.get("url") or data.get("paymentUrl"),
        }
    if provider_id == "cardlink":
        data = await _request_json(
            "POST",
            "https://cardlink.link/api/v1/bill/create",
            headers={"Authorization": f"Bearer {_config(provider_id, 'api_token')}"},
            data={
                "shop_id": _config(provider_id, "shop_id"),
                "amount": amount,
                "order_id": intent_id,
                "currency_in": currency,
                "type": "normal",
                "description": description,
                "name": description[:100],
                "return_url": return_url,
                "success_url": return_url,
                "fail_url": return_url,
            },
        )
        payload = data.get("success") if isinstance(data.get("success"), Mapping) else data
        return {
            "status": payload.get("status") or "pending",
            "provider_payment_id": payload.get("bill_id") or payload.get("id") or payload.get("uuid"),
            "payment_url": payload.get("link_page_url") or payload.get("url") or payload.get("payment_url"),
        }
    raise PaymentProviderError("stock_provider_not_implemented", retryable=False)


def _status(value: object) -> str:
    raw = str(value or "pending").strip().casefold()
    if raw in {"paid", "succeeded", "success", "confirmed", "completed", "overpaid"}:
        return "succeeded"
    if raw in {"canceled", "cancelled", "expired", "declined", "fail", "failed", "chargebacked"}:
        return "canceled"
    return "pending"


async def _check_wata_payment(context: Mapping[str, Any]) -> Mapping[str, Any]:
    """A link can have declined attempts before its successful Payment transaction."""
    external_id = str(context["provider_payment_id"])
    expected_currency = normalize_currency(context["charge_currency"])
    expected_amount = int(context["charge_amount_minor"])
    amount = _decimal_amount(expected_amount, expected_currency)
    params = {
        "orderId": str(context["intent_id"]), "statuses": "Paid",
        "currencies": expected_currency, "amountFrom": amount, "amountTo": amount,
        "sorting": "creationTime desc", "maxResultCount": "100",
    }
    pending = {"status": "pending", "provider_payment_id": external_id,
               "amount_minor": expected_amount, "currency": expected_currency}
    seen_cursors: set[tuple[str, str]] = set()
    for _ in range(5):
        response = await _request_json(
            "GET", "https://api.wata.pro/api/h2h/v2/transactions",
            headers={"Authorization": f"Bearer {_config('wata', 'token')}"}, params=params,
        )
        items = response.get("items")
        if not isinstance(items, list):
            raise PaymentProviderError("wata_contract_error", retryable=False)
        for item in items:
            if not isinstance(item, Mapping) or (
                item.get("status") != "Paid" or item.get("kind") != "Payment"
                or str(item.get("orderId") or "") != str(context["intent_id"])
                or str(item.get("paymentLinkId") or "") != external_id
                or item.get("currency") != expected_currency
            ):
                continue
            if _minor_from_decimal(item.get("amount"), expected_currency) == expected_amount:
                return {**pending, "status": "succeeded"}
        if not response.get("hasNextPage"):
            return pending
        cursor = (str(response.get("nextCursorId") or ""), str(response.get("nextCursorDate") or ""))
        if not all(cursor) or cursor in seen_cursors or any(len(part) > 100 for part in cursor):
            raise PaymentProviderError("wata_cursor_invalid", retryable=True)
        seen_cursors.add(cursor)
        params = {**params, "cursorId": cursor[0], "cursorDate": cursor[1]}
    raise PaymentProviderError("wata_search_incomplete", retryable=True)


async def _check_stock_payment(
    provider_id: str,
    context: Mapping[str, Any],
) -> Mapping[str, Any]:
    external_id = str(context.get("provider_payment_id") or "").strip()
    expected_amount = int(context["charge_amount_minor"])
    expected_currency = normalize_currency(context["charge_currency"])
    if provider_id in {"telegram_stars", "telegram_payments", "demo"}:
        return {"status": "pending"}
    if provider_id == "balance":
        return {
            "status": "succeeded",
            "provider_payment_id": external_id or str(context["intent_id"]),
            "amount_minor": expected_amount,
            "currency": expected_currency,
        }
    if not external_id:
        raise PaymentProviderError("provider_payment_id_missing", retryable=False)
    data: Mapping[str, Any]
    if provider_id == "crypto_pay":
        response = await _request_json(
            "GET",
            "https://pay.crypt.bot/api/getInvoices",
            headers={"Crypto-Pay-API-Token": _config(provider_id, "api_token")},
            params={"invoice_ids": external_id},
        )
        result = response.get("result") or {}
        items = result.get("items") if isinstance(result, Mapping) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], Mapping):
            raise PaymentProviderError("crypto_pay_invoice_missing", retryable=True)
        data = items[0]
        status = _status(data.get("status"))
        currency = normalize_currency(data.get("fiat") or expected_currency)
        amount = _minor_from_decimal(data.get("amount"), currency)
    elif provider_id == "yookassa":
        credentials = base64.b64encode(
            f"{_config(provider_id, 'shop_id')}:{_config(provider_id, 'secret_key')}".encode()
        ).decode()
        data = await _request_json(
            "GET",
            f"https://api.yookassa.ru/v3/payments/{external_id}",
            headers={"Authorization": f"Basic {credentials}"},
        )
        amount_data = data.get("amount") or {}
        status = _status(data.get("status"))
        currency = normalize_currency(amount_data.get("currency"))
        amount = _minor_from_decimal(amount_data.get("value"), currency)
    elif provider_id == "wata":
        return await _check_wata_payment(context)
    elif provider_id == "platega":
        data = await _request_json(
            "GET",
            f"https://app.platega.io/transaction/{external_id}",
            headers={
                "X-MerchantId": _config(provider_id, "merchant_id"),
                "X-Secret": _config(provider_id, "secret"),
            },
        )
        payment = data.get("paymentDetails") or {}
        status = _status(data.get("status"))
        currency = normalize_currency(payment.get("currency") or expected_currency)
        amount = _minor_from_decimal(payment.get("amount") or data.get("amount"), currency)
    elif provider_id == "cardlink":
        response = await _request_json(
            "GET",
            "https://cardlink.link/api/v1/bill/status",
            headers={"Authorization": f"Bearer {_config(provider_id, 'api_token')}"},
            params={"id": external_id},
        )
        data = response.get("success") if isinstance(response.get("success"), Mapping) else response
        status = _status(data.get("status"))
        currency = normalize_currency(data.get("currency_in") or data.get("currency") or expected_currency)
        amount = _minor_from_decimal(data.get("amount"), currency)
    else:
        raise PaymentProviderError("stock_provider_not_implemented", retryable=False)
    return {
        "status": status,
        "provider_payment_id": external_id,
        "amount_minor": amount,
        "currency": currency,
        "metadata": {},
    }


def provider_diagnostics() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for provider in list_payment_providers():
        if provider.source == "core":
            config = stock_provider_configuration(provider.provider_id)
            configured = bool(config["configured"])
            enabled = bool(config["fields"]["enabled"])
        else:
            config = None
            configured = enabled = True
        rows.append(
            {
                "provider_id": provider.provider_id,
                "title": provider.title,
                "source": provider.source,
                "extension_id": provider.extension_id,
                "purposes": sorted(provider.purposes),
                "currencies": sorted(provider.currencies),
                "presentation": provider.presentation,
                "enabled": enabled,
                "configured": configured,
                "auto_check_seconds": provider.auto_check_seconds,
                "configuration": config,
            }
        )
    return rows


__all__ = [
    "EXTENSION_PROVIDER_TIMEOUT_SECONDS",
    "PAYMENT_PURPOSES",
    "STOCK_PAYMENT_PROVIDER_IDS",
    "PaymentProviderDefinition",
    "PaymentProviderError",
    "ProviderResult",
    "available_payment_providers",
    "check_provider_payment",
    "configure_stock_payment_provider",
    "create_provider_payment",
    "get_payment_provider",
    "list_payment_providers",
    "normalize_provider_id",
    "normalize_provider_result",
    "provider_diagnostics",
    "provider_is_available",
    "provider_snapshot",
    "provider_supports",
    "stock_provider_configuration",
]
