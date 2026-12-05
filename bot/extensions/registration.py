"""Shared registration ownership and rollback bookkeeping, without a loader."""

from __future__ import annotations

from database.db_extensions import normalize_extension_id
from .runtime_context import CURRENT_EXTENSION


REGISTRATION_KINDS = (
    'actions', 'business_actions', 'business_policies', 'price_calculators', 'action_policies',
    'guards', 'page_hooks', 'callback_handlers', 'command_handlers', 'input_handlers',
    'user_access_guards', 'schemas', 'settings', 'admin_actions',
    'admin_collections', 'admin_forms', 'admin_sections', 'collection_providers',
    'payment_providers', 'event_handlers', 'health_checks', 'audience_predicates',
    'referral_reward_policies', 'jobs', 'telegram_subscriptions', 'http_routes',
    'workflow_actions',
)
REGISTRATIONS: dict[str, dict[str, set[str]]] = {}


def require_current_extension() -> str:
    extension_id = CURRENT_EXTENSION.get()
    if extension_id is None:
        raise ValueError('operation requires an active extension invocation')
    return normalize_extension_id(extension_id)


def record_registration(kind: str, name: object) -> None:
    extension_id = CURRENT_EXTENSION.get()
    if extension_id is None or kind not in REGISTRATION_KINDS:
        return
    value = str(name or '').strip()
    normalized = value if kind == 'actions' else value.casefold()
    if not normalized:
        return
    items = REGISTRATIONS.setdefault(extension_id, {key: set() for key in REGISTRATION_KINDS})
    items.setdefault(kind, set()).add(normalized)
