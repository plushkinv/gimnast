"""Live admission and closed projections for the account application modules."""

from bot.application.authorization import require_account_action
from bot.application.contracts import Page, Pagination
from bot.application.errors import BusinessError, _business_call, _input, _required
from bot.extensions.runtime_context import ensure_mutation_allowed
from bot.services.authorization import require_permission


def gate(execution, permission=None, *, mutation=False):
    _business_call(require_account_action, execution)
    if permission:
        _business_call(require_permission, execution.require_actor(), permission)
    if mutation:
        _business_call(ensure_mutation_allowed, permission or 'application.write')


def call(operation, *args, **kwargs):
    """Normalize explicitly rejected service inputs, never expose error content."""
    try:
        return _business_call(operation, *args, **kwargs)
    except ValueError as exc:
        from bot.services.access import QuotaUnavailableError, QuotaExceededError
        if isinstance(exc, QuotaExceededError):
            raise BusinessError('quota_exhausted') from None
        if isinstance(exc, QuotaUnavailableError):
            raise BusinessError('quota_unavailable') from None
        if type(exc) not in {ValueError, QuotaUnavailableError, QuotaExceededError}:
            raise
        raise BusinessError('invalid_request') from None


async def acall(operation, *args, **kwargs):
    try:
        return await operation(*args, **kwargs)
    except Exception as exc:
        def rejected():
            raise exc
        return call(rejected)


def public(model, row):
    row = _required(row)
    values = {key: row[key] for key in model.model_fields if key in row}
    for key, field in model.model_fields.items():
        if key in values and field.annotation is bool:
            values[key] = bool(values[key])
    return model(**values)


def page(model, result):
    rows, total = result
    return Page[model](items=tuple(public(model, row) for row in rows), total=total)


def pagination(offset, limit):
    return _input(Pagination, dict(offset=offset, limit=limit)).model_dump()
