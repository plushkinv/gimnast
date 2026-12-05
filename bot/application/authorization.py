"""Permission checks shared by application operations and their adapters."""

from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission


def require_application_permission(execution: ExecutionContext, permission: str) -> None:
    """Authorize installation-wide management, independent of the input resource."""
    if execution.source in {"system", "worker"}:
        return
    require_permission(execution.require_actor(), permission)


def require_account_action(execution: ExecutionContext, *, workflow_run_id: str | None = None) -> None:
    """Reject new account effects; retain an already accepted Order obligation."""
    from database.requests import get_order_item_by_workflow_run_record, get_user_by_id

    actor_id = execution.require_actor()
    account = get_user_by_id(actor_id)
    if account is not None and account.get('merged_into_user_id'):
        raise PermissionError('account_identity_changed')
    if account is not None and not account.get("is_banned"):
        return
    if account is not None and workflow_run_id is not None:
        order = get_order_item_by_workflow_run_record(workflow_run_id)
        if (
            order is not None and int(order["user_id"]) == actor_id
            and order["checkout_status"] == "completed"
            and order["payment_status"] in {"confirmed", "not_required"}
            and order["fulfillment_status"] in {"running", "awaiting_user", "awaiting_admin", "awaiting_external"}
        ):
            return
    raise PermissionError("account_action_forbidden")
