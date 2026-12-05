"""Code-owned installation roles and permissions."""

from __future__ import annotations

from dataclasses import dataclass
from localization import text as stock_text


@dataclass(frozen=True)
class PermissionDefinition:
    key: str
    description: str


@dataclass(frozen=True)
class RoleDefinition:
    key: str
    display_name: str
    description: str


CORE_PERMISSIONS: tuple[PermissionDefinition, ...] = tuple(
    PermissionDefinition(key, stock_text("identity.permission." + key, "ru"))
    for key in (
        'core.admin.access',
        'core.users.view',
        'core.users.manage',
        'core.roles.view',
        'core.roles.manage',
        'core.roles.assign_owner',
        'core.resources.view',
        'core.resources.manage',
        'core.catalog.view',
        'core.catalog.manage',
        'core.orders.view',
        'core.orders.manage',
        'core.access.view',
        'core.access.manage',
        'core.payments.view',
        'core.payments.manage',
        'core.promotions.manage',
        'core.forms.view',
        'core.forms.manage',
        'core.workflows.view',
        'core.workflows.manage',
        'core.events.view',
        'core.events.manage',
        'core.jobs.view',
        'core.jobs.manage',
        'core.support.manage',
        'core.marketing.broadcast',
        'core.marketing.manage',
        'core.extensions.manage',
        'core.customization.manage',
        'core.system.view',
        'core.system.manage',
        'core.updates.manage',
        'core.yadreno_admin.use',
        'core.telegram.read',
    )
)


BUILTIN_ROLES: tuple[RoleDefinition, ...] = tuple(
    RoleDefinition(key, stock_text("identity.role." + key + ".name", "ru"),
                   stock_text("identity.role." + key + ".description", "ru"))
    for key in ("owner", "admin", "operator", "support", "user")
)


_ALL_CORE_KEYS = frozenset(item.key for item in CORE_PERMISSIONS)

BUILTIN_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "owner": _ALL_CORE_KEYS,
    "admin": _ALL_CORE_KEYS - {"core.roles.assign_owner"},
    "operator": frozenset(
        {
            "core.admin.access",
            "core.users.view",
            "core.roles.view",
            "core.resources.view",
            "core.resources.manage",
            "core.catalog.view",
            "core.orders.view",
            "core.access.view",
            "core.payments.view",
            "core.forms.view",
            "core.workflows.view",
            "core.events.view",
            "core.jobs.view",
            "core.support.manage",
            "core.marketing.broadcast",
            "core.system.view",
            "core.telegram.read",
        }
    ),
    "support": frozenset(
        {
            "core.admin.access",
            "core.users.view",
            "core.roles.view",
            "core.support.manage",
        }
    ),
    "user": frozenset(),
}


BUILTIN_ROLE_KEYS = frozenset(item.key for item in BUILTIN_ROLES)
CORE_PERMISSION_KEYS = frozenset(item.key for item in CORE_PERMISSIONS)


__all__ = [
    "BUILTIN_ROLES",
    "BUILTIN_ROLE_KEYS",
    "BUILTIN_ROLE_PERMISSIONS",
    "CORE_PERMISSIONS",
    "CORE_PERMISSION_KEYS",
    "PermissionDefinition",
    "RoleDefinition",
]
