"""Translate Telegram identities at the edge of account-owned authorization."""

from __future__ import annotations

from typing import Any, Iterable

from bot.services import authorization as accounts
from bot.services.authorization import AuthorizationDenied, RoleChangeResult, role_catalog
from database.requests import (
    bootstrap_owner_roles,
    get_or_create_user,
    get_user_by_id,
    get_user_internal_id,
    is_authorization_initialized,
)


def _account_id(telegram_id: int) -> int | None:
    if type(telegram_id) is not int or telegram_id <= 0:
        return None
    return get_user_internal_id(telegram_id)


def _require_account(telegram_id: int) -> int:
    actor_id = _account_id(telegram_id)
    if actor_id is None:
        raise AuthorizationDenied("Telegram identity is not bound to an account")
    return actor_id


def initialize_authorization(admin_ids: Iterable[int]) -> bool:
    """Resolve configured Telegram owners only for the one-time bootstrap."""
    if is_authorization_initialized():
        return False
    telegram_ids: set[int] = set()
    for value in admin_ids:
        if isinstance(value, bool):
            continue
        try:
            telegram_id = int(value)
        except (TypeError, ValueError):
            continue
        if telegram_id > 0:
            telegram_ids.add(telegram_id)
    if not telegram_ids:
        raise RuntimeError("ADMIN_IDS must contain at least one positive Telegram ID")
    account_ids = [get_or_create_user(value)[0]["id"] for value in sorted(telegram_ids)]
    return bootstrap_owner_roles(account_ids)


def actor_has_permission(
    actor_telegram_id: int,
    permission_key: str,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
) -> bool:
    actor_id = _account_id(actor_telegram_id)
    return actor_id is not None and accounts.actor_has_permission(
        actor_id, permission_key, resource_id=resource_id, scope_key=scope_key
    )


def require_permission(
    actor_telegram_id: int,
    permission_key: str,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
) -> None:
    accounts.require_permission(
        _require_account(actor_telegram_id),
        permission_key,
        resource_id=resource_id,
        scope_key=scope_key,
    )


def effective_permissions(
    actor_telegram_id: int,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
) -> tuple[str, ...]:
    actor_id = _account_id(actor_telegram_id)
    if actor_id is None:
        return ()
    return accounts.effective_permissions(actor_id, resource_id=resource_id, scope_key=scope_key)


def user_role_snapshot(telegram_id: int) -> list[dict[str, Any]]:
    actor_id = _account_id(telegram_id)
    return accounts.user_role_snapshot(actor_id) if actor_id is not None else []


def permission_recipients(permission_key: str) -> list[int]:
    """Resolve Telegram destinations after selecting authorized internal accounts."""
    recipients: list[int] = []
    for actor_id in accounts.permission_recipients(permission_key):
        account = get_user_by_id(actor_id)
        if account is not None and account.get("telegram_id") is not None:
            recipients.append(int(account["telegram_id"]))
    return sorted(recipients)


def set_builtin_role(
    *,
    actor_telegram_id: int,
    target_telegram_id: int,
    role_key: str,
    assigned: bool,
) -> RoleChangeResult:
    target_id = _account_id(target_telegram_id)
    if target_id is None:
        raise ValueError("unknown target Telegram account")
    return accounts.set_builtin_role(
        actor_id=_require_account(actor_telegram_id),
        target_actor_id=target_id,
        role_key=role_key,
        assigned=assigned,
    )


def grant_scoped_permission(
    *,
    actor_telegram_id: int,
    resource_id: int,
    permission_key: str,
    principal_telegram_id: int | None = None,
    principal_role_key: str | None = None,
    scope_key: str = "",
) -> bool:
    return accounts.grant_scoped_permission(
        actor_id=_require_account(actor_telegram_id),
        resource_id=resource_id,
        permission_key=permission_key,
        principal_actor_id=(
            _require_account(principal_telegram_id) if principal_telegram_id is not None else None
        ),
        principal_role_key=principal_role_key,
        scope_key=scope_key,
    )


def revoke_scoped_permission(
    *,
    actor_telegram_id: int,
    resource_id: int,
    permission_key: str,
    principal_telegram_id: int | None = None,
    principal_role_key: str | None = None,
    scope_key: str = "",
) -> bool:
    return accounts.revoke_scoped_permission(
        actor_id=_require_account(actor_telegram_id),
        resource_id=resource_id,
        permission_key=permission_key,
        principal_actor_id=(
            _require_account(principal_telegram_id) if principal_telegram_id is not None else None
        ),
        principal_role_key=principal_role_key,
        scope_key=scope_key,
    )


__all__ = [
    "AuthorizationDenied", "RoleChangeResult", "actor_has_permission", "effective_permissions",
    "grant_scoped_permission", "initialize_authorization", "permission_recipients",
    "require_permission", "revoke_scoped_permission", "role_catalog", "set_builtin_role",
    "user_role_snapshot",
]
