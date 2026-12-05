"""Stable authorization helpers used by Telegram handlers."""

from __future__ import annotations

import sqlite3

from bot.adapters.telegram.authorization import actor_has_permission


def has_permission(user_id: int, permission_key: str) -> bool:
    """Fail closed when identity persistence is unavailable."""
    try:
        return actor_has_permission(int(user_id), permission_key)
    except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
        return False


def is_admin(user_id: int) -> bool:
    """Return whether the actor may enter the administrator surface."""
    return has_permission(user_id, "core.admin.access")


def can_view_users(user_id: int) -> bool:
    return has_permission(user_id, "core.users.view")


def can_manage_users(user_id: int) -> bool:
    return has_permission(user_id, "core.users.manage")


def can_manage_roles(user_id: int) -> bool:
    return has_permission(user_id, "core.roles.manage")


def can_view_roles(user_id: int) -> bool:
    return has_permission(user_id, "core.roles.view")


def can_assign_owner(user_id: int) -> bool:
    return has_permission(user_id, "core.roles.assign_owner")


def can_view_resources(user_id: int) -> bool:
    return has_permission(user_id, "core.resources.view")


def can_manage_resources(user_id: int) -> bool:
    return has_permission(user_id, "core.resources.manage")


def can_view_catalog(user_id: int) -> bool:
    return has_permission(user_id, "core.catalog.view")


def can_manage_catalog(user_id: int) -> bool:
    return has_permission(user_id, "core.catalog.manage")


def can_view_orders(user_id: int) -> bool:
    return has_permission(user_id, "core.orders.view")


def can_manage_orders(user_id: int) -> bool:
    return has_permission(user_id, "core.orders.manage")


def can_view_access(user_id: int) -> bool:
    return has_permission(user_id, "core.access.view")


def can_manage_access(user_id: int) -> bool:
    return has_permission(user_id, "core.access.manage")


def can_view_payments(user_id: int) -> bool:
    return has_permission(user_id, "core.payments.view")


def can_manage_payments(user_id: int) -> bool:
    return has_permission(user_id, "core.payments.manage")


def can_manage_promotions(user_id: int) -> bool:
    return has_permission(user_id, "core.promotions.manage")


def can_view_forms(user_id: int) -> bool:
    return has_permission(user_id, "core.forms.view")


def can_manage_forms(user_id: int) -> bool:
    return has_permission(user_id, "core.forms.manage")


def can_view_workflows(user_id: int) -> bool:
    return has_permission(user_id, "core.workflows.view")


def can_manage_workflows(user_id: int) -> bool:
    return has_permission(user_id, "core.workflows.manage")


def can_view_events(user_id: int) -> bool:
    return has_permission(user_id, "core.events.view")


def can_manage_events(user_id: int) -> bool:
    return has_permission(user_id, "core.events.manage")


def can_view_jobs(user_id: int) -> bool:
    return has_permission(user_id, "core.jobs.view")


def can_manage_jobs(user_id: int) -> bool:
    return has_permission(user_id, "core.jobs.manage")


def can_manage_support(user_id: int) -> bool:
    return has_permission(user_id, "core.support.manage")


def can_broadcast(user_id: int) -> bool:
    return has_permission(user_id, "core.marketing.broadcast")


def can_manage_marketing(user_id: int) -> bool:
    return has_permission(user_id, "core.marketing.manage")


def can_manage_extensions(user_id: int) -> bool:
    return has_permission(user_id, "core.extensions.manage")


def can_customize(user_id: int) -> bool:
    return has_permission(user_id, "core.customization.manage")


def can_manage_system(user_id: int) -> bool:
    return has_permission(user_id, "core.system.manage")


def can_view_system(user_id: int) -> bool:
    return has_permission(user_id, "core.system.view")


def can_manage_updates(user_id: int) -> bool:
    return has_permission(user_id, "core.updates.manage")


def can_use_yadreno_admin(user_id: int) -> bool:
    """Allow both assistant lanes to every actor with admin-panel access."""
    return is_admin(user_id)


__all__ = [name for name in globals() if name.startswith("can_") or name in {"has_permission", "is_admin"}]
