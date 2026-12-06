"""Exact-money transport and verification shared by hosted adapters."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse, quote
from weakref import WeakValueDictionary

from bot.services.payment_providers import PaymentProviderError, _request_json


class PaymentApiResponseError(PaymentProviderError):
    def __init__(self, detail):
        super().__init__("hosted_provider_response", retryable=False, detail=detail)


class HttpError(PaymentApiResponseError):
    def __init__(self, status):
        self.status = status
        # Provider error payloads can echo credentials or customer data.
        super().__init__(f'HTTP {status}')


def decimal_json(value):
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError('Non-finite payment amount')
        return format(value, 'f')
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(k) + ':' + decimal_json(v) for k, v in value.items()) + '}'
    if isinstance(value, (list, tuple)):
        return '[' + ','.join(decimal_json(v) for v in value) + ']'
    return json.dumps(value, ensure_ascii=True, allow_nan=False)


async def request(provider, operation, order_id, method, url, *, retry=False,
                  headers=None, payload=None, data=None, params=None):
    request_headers = dict(headers or {})
    if payload is not None:
        request_headers['Content-Type'] = 'application/json'
        data = decimal_json(payload)
    for attempt in range(2 if retry else 1):
        try:
            return await _request_json(method, url, headers=request_headers, data=data, params=params,
                                       expected=range(200, 300), exact=True)
        except PaymentProviderError as exc:
            if retry and attempt == 0 and exc.retryable and exc.code != "provider_http_429":
                continue
            if exc.code.startswith("provider_http_") and not exc.retryable:
                raise HttpError(int(exc.code.rsplit("_", 1)[1])) from exc
            raise


def identifier(value):
    value = str(value or '')
    if not value or len(value) > 255 or any(ord(c) < 33 for c in value):
        raise PaymentApiResponseError('Missing or invalid provider identifier')
    return value


def path_id(value):
    return quote(identifier(value), safe='')


def same(actual, expected, field):
    if str(actual or '') != str(expected):
        raise PaymentApiResponseError(f'Provider {field} mismatch')


def amount_matches(actual, expected):
    try:
        value = Decimal(str(actual))
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise PaymentApiResponseError('Invalid provider amount') from exc
    if not value.is_finite() or value != expected:
        raise PaymentApiResponseError('Provider amount mismatch')


@dataclass(frozen=True)
class ExpectedPayment:
    order_id: str
    external_id: str
    amount: Decimal
    currency: str
    creation_key: str = ''

    def money(self, amount, currency):
        amount_matches(amount, self.amount)
        same(str(currency or '').upper(), self.currency, 'currency')


def invoice(external_id, url, **metadata):
    external_id = identifier(external_id)
    parsed = urlparse(str(url or ''))
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        raise PaymentApiResponseError('Invalid hosted payment URL')
    return {'provider_payment_id': external_id, 'payment_url': url, 'status': 'pending', 'metadata': metadata}


def idempotency_key(provider, operation, order_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f'gimnast:{provider}:{operation}:{order_id}'))


_tokens = {}
_token_locks = WeakValueDictionary()


async def access_token(provider, credentials, loader, *, rejected=None):
    """Single-flight refresh; cache only by credential digest, never log credentials."""
    key = (provider, hashlib.sha256(json.dumps(credentials, sort_keys=True).encode()).hexdigest())
    lock = _token_locks.setdefault(key, asyncio.Lock())
    async with lock:
        token, deadline = _tokens.get(key, ('', 0))
        if token and time.monotonic() < deadline and token != rejected:
            return token
        token, lifetime = await loader()
        if not isinstance(token, str) or not token or any(ord(c) < 33 for c in token):
            raise PaymentApiResponseError('Invalid provider access token')
        if len(_tokens) >= 16:
            _tokens.clear()
        _tokens[key] = (token, time.monotonic() + max(1, float(lifetime) - 30))
        return token
