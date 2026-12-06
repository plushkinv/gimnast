"""Core-owned authorization service for roles and resource-scoped grants."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bot.application.context import ExecutionContext
from database.requests import (
    assign_user_role,
    count_role_members,
    get_effective_permissions,
    get_role,
    get_role_permission_keys,
    get_user_by_id,
    get_user_roles,
    grant_resource_permission,
    has_permission,
    list_roles,
    list_users_with_permission,
    revoke_resource_permission,
    revoke_user_role,
    save_custom_role_record,
    set_custom_role_assignment_record,
    user_has_role,
)


class AuthorizationDenied(PermissionError):
    """Raised when a core operation lacks an explicit permission grant."""


@dataclass(frozen=True)
class RoleChangeResult:
    changed: bool
    role_key: str
    assigned: bool


def actor_has_permission(
    actor_id: int,
    permission_key: str,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
) -> bool:
    if type(actor_id) is not int or actor_id <= 0:
        return False
    return has_permission(
        actor_id,
        permission_key,
        resource_id=resource_id,
        scope_key=scope_key,
    )


def require_permission(
    actor_id: int,
    permission_key: str,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
) -> None:
    if not actor_has_permission(
        actor_id,
        permission_key,
        resource_id=resource_id,
        scope_key=scope_key,
    ):
        raise AuthorizationDenied(permission_key)


def effective_permissions(
    actor_id: int,
    *,
    resource_id: int | None = None,
    scope_key: str = "",
) -> tuple[str, ...]:
    if type(actor_id) is not int or actor_id <= 0:
        return ()
    return get_effective_permissions(
        actor_id,
        resource_id=resource_id,
        scope_key=scope_key,
    )


def role_catalog() -> list[dict[str, Any]]:
    return [dict(role, permission_keys=get_role_permission_keys(role["role_key"])) for role in list_roles()]


def user_role_snapshot(actor_id: int) -> list[dict[str, Any]]:
    if type(actor_id) is not int or actor_id <= 0:
        return []
    return get_user_roles(actor_id)


def actor_is_owner(actor_id: int) -> bool:
    return any(role["role_key"] == "owner" for role in user_role_snapshot(actor_id))


def permission_recipients(permission_key: str) -> list[int]:
    """Return internal account IDs with a global permission, excluding banned accounts."""
    return list_users_with_permission(permission_key)


def set_account_banned(*, actor_id: int, target_actor_id: int, banned: bool) -> bool | None:
    """Authorize a replay-safe base-access change for an internal account."""
    from database.requests import set_account_banned as persist

    require_permission(actor_id, "core.users.manage")
    return persist(target_actor_id, banned=banned)


def set_builtin_role(
    *,
    actor_id: int,
    target_actor_id: int,
    role_key: str,
    assigned: bool,
) -> RoleChangeResult:
    """Assign or revoke one built-in role while protecting owner continuity."""
    role = get_role(role_key)
    target = get_user_by_id(target_actor_id)
    if not role or not target or not bool(role.get("is_system")):
        raise ValueError("unknown built-in role or user")

    normalized_role = str(role["role_key"])
    require_permission(actor_id, "core.roles.manage")
    if normalized_role == "owner":
        require_permission(actor_id, "core.roles.assign_owner")
    if normalized_role == "user" and not assigned:
        raise ValueError("the ordinary user role cannot be revoked")

    currently_assigned = user_has_role(target_actor_id, normalized_role)
    if currently_assigned == bool(assigned):
        return RoleChangeResult(False, normalized_role, bool(assigned))

    if not assigned and normalized_role == "owner":
        if int(actor_id) == int(target_actor_id):
            raise ValueError("an owner cannot revoke their own owner role")
        if count_role_members("owner") <= 1:
            raise ValueError("the installation must retain at least one owner")

    changed = (
        assign_user_role(
            target_actor_id,
            normalized_role,
            assigned_by_user_id=actor_id,
        )
        if assigned
        else revoke_user_role(target_actor_id, normalized_role)
    )
    return RoleChangeResult(changed, normalized_role, bool(assigned))


def save_custom_role(
    *, execution: ExecutionContext, role_key: str, display_name: str,
    permission_keys: list[str], description: str = "",
) -> dict[str, Any]:
    """Create or replace a custom role without changing the built-in catalog."""
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.roles.manage")
    if not isinstance(role_key, str) or not isinstance(display_name, str) or not display_name.strip():
        raise ValueError("role key and a non-empty display name are required")
    if not isinstance(description, str):
        raise ValueError("description must be a string")
    if not isinstance(permission_keys, list) or not all(isinstance(key, str) for key in permission_keys):
        raise ValueError("permission_keys must be a list of strings")
    try:
        return save_custom_role_record(
            role_key=role_key, display_name=display_name.strip(), description=description,
            permission_keys=permission_keys,
            allow_owner_permission=actor_has_permission(actor_id, "core.roles.assign_owner"),
        )
    except PermissionError as exc:
        raise AuthorizationDenied("core.roles.assign_owner") from exc


def set_role(
    *, execution: ExecutionContext, target_actor_id: int, role_key: str, assigned: bool,
) -> RoleChangeResult:
    """Change built-in or custom membership through the same live authority check."""
    if type(assigned) is not bool:
        raise ValueError("assigned must be bool")
    if type(target_actor_id) is not int or target_actor_id <= 0 or not isinstance(role_key, str):
        raise ValueError("a positive target account and role key are required")
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.roles.manage")
    role = get_role(role_key)
    if role is None:
        raise ValueError("unknown role")
    key = str(role["role_key"])
    if bool(role["is_system"]):
        return set_builtin_role(actor_id=actor_id, target_actor_id=target_actor_id, role_key=key, assigned=assigned)
    try:
        changed = set_custom_role_assignment_record(
            actor_id=actor_id, target_actor_id=target_actor_id, role_key=key, assigned=assigned,
            allow_owner_permission=actor_has_permission(actor_id, "core.roles.assign_owner"),
        )
    except PermissionError as exc:
        raise AuthorizationDenied("core.roles.assign_owner") from exc
    return RoleChangeResult(changed, key, assigned)


def grant_scoped_permission(
    *,
    actor_id: int,
    resource_id: int,
    permission_key: str,
    principal_actor_id: int | None = None,
    principal_role_key: str | None = None,
    scope_key: str = "",
) -> bool:
    """Grant a resource permission only through the core authorization boundary."""
    require_permission(
        actor_id,
        "core.resources.manage",
        resource_id=resource_id,
    )
    return grant_resource_permission(
        resource_id,
        permission_key,
        principal_user_id=principal_actor_id,
        principal_role_key=principal_role_key,
        scope_key=scope_key,
        granted_by_user_id=actor_id,
    )


def revoke_scoped_permission(
    *,
    actor_id: int,
    resource_id: int,
    permission_key: str,
    principal_actor_id: int | None = None,
    principal_role_key: str | None = None,
    scope_key: str = "",
) -> bool:
    require_permission(
        actor_id,
        "core.resources.manage",
        resource_id=resource_id,
    )
    return revoke_resource_permission(
        resource_id,
        permission_key,
        principal_user_id=principal_actor_id,
        principal_role_key=principal_role_key,
        scope_key=scope_key,
    )


__all__ = [
    "AuthorizationDenied",
    "RoleChangeResult",
    "actor_has_permission",
    "effective_permissions",
    "grant_scoped_permission",
    "permission_recipients",
    "require_permission",
    "revoke_scoped_permission",
    "role_catalog",
    "set_builtin_role",
    "save_custom_role",
    "set_role",
    "set_account_banned",
    "user_role_snapshot",
]
