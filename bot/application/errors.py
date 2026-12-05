"""Safe application errors and validation shared by typed domain contracts."""
from typing import Any, Callable, Mapping, TypeVar
from pydantic import TypeAdapter, ValidationError

T = TypeVar("T")
ErrorCode = str


class BusinessError(Exception):
    """A safe classification of an expected application rejection."""

    def __init__(self, code: ErrorCode) -> None:
        self.code = code
        super().__init__(code)


# Current shared services use built-in exceptions. Limit translation to their
# explicit rejection messages; corrupt records and programming errors must not
# become ordinary client failures. No original exception text is public data.
_NOT_FOUND_MESSAGES = frozenset({"user not found", "Order not found", "offer is unavailable", "cart item not found", "payment intent not found", "attachment not found", "workflow not found", "workflow revision not found", "workflow step not found", "workflow run not found", "form field not found", "form revision not found", "form not found", "domain event not found", "schedule definition not found", "background job not found", "coupon recipient not found", "one or more coupon recipients were not found", "product group not found", "product not found", "offer not found"})
_VALIDATION_MESSAGES = frozenset({
    'support thread does not exist', 'support thread is closed', 'invalid support message',
    'support message is empty', 'invalid support status', 'support status changed',
    'support Order does not belong to the user', 'operation key must contain 1..200 characters',
    'Offer does not support quantity',
    'Offer is unavailable',
    'Offer purchase limit is reached',
    'Order Offer identities must be unique',
    'Order already has a payment attempt',
    'Order already has a provider-confirmed payment',
    'Order date bounds must be UTC timestamps',
    'Order date range is empty',
    'Order form ownership or identity does not match',
    'form requires a stored attachment',
    'Order has a provider-confirmed payment',
    'Order idempotency key is bound to another checkout',
    'Order idempotency key is required and bounded',
    'Order is not awaiting payment',
    'Order is not awaiting payment finalization',
    'Order is not ready for confirmation',
    'Order item requires one Offer identity',
    'Order items must use one currency',
    'Order payable snapshot is already final',
    'Order payment finalization requires a durable event',
    'Order quote version is stale',
    'Order requires 1..100 items',
    'Order with a payment attempt cannot be canceled safely',
    'Order-linked form event has no form_session_id',
    'Payment replay does not match the recorded payment',
    'access quantity exceeds supported terms',
    'access quantity mode has no finite terms to multiply',
    'access quantity requires an access configuration',
    'amount_minor is outside the supported range',
    'cart checkout restart requires a canceled checkout',
    'attachment exceeds 20 MiB',
    'attachment field is unavailable',
    'attachment form is unavailable or changed',
    'attachment is empty',
    'file is still in use',
    'upload has expired; use a new operation identity',
    'attachment exceeds application limit',
    'invalid file size policy',
    'attachment ownership or answer version mismatch',
    'cart composition changed',
    'cart idempotency key is bound to another operation',
    'cart idempotency key is required and bounded',
    'cart item limit is reached',
    'cart version is stale',
    'cart version must be a non-negative integer',
    'completed Order form session is unavailable',
    'exactly one offer identity is required',
    'expected payment attempt must be a nonnegative integer',
    'financially completed Order cannot be canceled',
    'form attachment content integrity failed',
    'form attachment ownership integrity failed',
    'free Order does not create a payment intent',
    'insufficient balance',
    'invalid Order item',
    'invalid offer_key',
    'offer_id must be a positive integer',
    'order identity is required',
    'order_promo_not_allowed',
    'payment amount does not match the Order snapshot',
    'payment idempotency key is bound to another request',
    'payment intent amount does not match Order snapshot',
    'payment intent cannot create a provider order',
    'payment intent identity is required',
    'payment intent is not a demo payment',
    'payment intent owner does not match Order owner',
    'payment method selection is stale',
    'payment provider is unavailable',
    'price_calculation_failed',
    'price_calculator_unavailable',
    'promo code does not apply to this Offer',
    'promo code does not apply to this Order',
    'promo code global limit is exhausted',
    'promo code is already reserved by this user',
    'promo code is unavailable',
    'promo code must contain 1..32 ASCII letters, digits, _ or -',
    'promo code was already used by this user',
    'promo identity is required',
    'provider confirmation amount or currency mismatch',
    'provider has not confirmed this payment intent',
    'provider order is not succeeded',
    'provider order snapshot does not match payment intent',
    'provider payment identity mismatch',
    'quantity must be an integer between 1 and 1000000',
    'successful provider result requires amount and currency',
    'unknown Order history section',
    'unsupported attachment content',
    'unsupported attachment content type',
    'unsupported attachment field or type',
    'unsupported attachment type',
    'unsupported cart operation',
    'unsupported checkout status',
    'unsupported provider check status',
    'unsupported provider order status',
})


def _input(model, value):
    try:
        return TypeAdapter(model).validate_python(value)
    except ValidationError:
        raise BusinessError("invalid_request") from None


def _business_call(operation: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    try:
        return operation(*args, **kwargs)
    except PermissionError:
        raise BusinessError("forbidden") from None
    except KeyError as exc:
        if (
            type(exc) is not KeyError or len(exc.args) != 1
            or not isinstance(exc.args[0], str)
            or exc.args[0] not in _NOT_FOUND_MESSAGES
        ):
            raise
        raise BusinessError("not_found") from None
    except ValueError as exc:
        from database.operation_receipts import OperationConflict
        if isinstance(exc, OperationConflict):
            raise BusinessError('conflict') from None
        from database.db_inventory import StockError, STOCK_ERROR_CODES
        if type(exc) is StockError and str(exc) in STOCK_ERROR_CODES:
            raise BusinessError(str(exc)) from None
        from database.commerce_errors import PromoUnavailable
        if type(exc) not in {ValueError, PromoUnavailable} or str(exc) not in _VALIDATION_MESSAGES:
            raise
        raise BusinessError("invalid_request") from None
    except RuntimeError as exc:
        from bot.application.forms import FormRuntimeError
        from database.requests import ConfigurationChangedError
        if isinstance(exc, (FormRuntimeError, ConfigurationChangedError)) or str(exc) in {
            "form session changed concurrently", "form session has expired", "form interaction changed concurrently",
            "form answer lost a concurrent update", "bound form interaction is not active",
            "workflow is no longer awaiting user input", "workflow step is no longer awaiting input", "workflow input is stale",
            "workflow prompt has not been delivered", "workflow interaction changed concurrently", "workflow administrator decision is stale"}:
            raise BusinessError("invalid_request") from None
        raise


def _required(row: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if row is None:
        raise BusinessError("not_found")
    return row


async def _business_await(operation, *args, **kwargs):
    try:
        return await operation(*args, **kwargs)
    except Exception as exc:
        def failure():
            raise exc
        return _business_call(failure)


