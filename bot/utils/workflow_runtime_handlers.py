"""Closed interaction adapters for the core workflow runtime."""

from __future__ import annotations

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.utils.text import get_message_text_for_storage

from bot.services.workflow_runtime import (
    cancel_workflow_run,
    handle_workflow_input,
)
from bot.utils.interaction_actions import (
    InteractionActionContext,
    InteractionActionResult,
    register_interaction_action,
)
from bot.utils.interaction_inputs import (
    InteractionInputContext,
    register_interaction_input_handler,
)


async def _workflow_input(context: InteractionInputContext):
    from database.requests import get_workflow_step_run

    data = context.session.get("data") or {}
    run_id, step_key = str(data["workflow_run_id"]), str(data["step_key"])
    step = get_workflow_step_run(run_id, step_key)
    if step is None:
        raise RuntimeError("workflow input step is unavailable")
    mode = "html" if data.get("input_kind") == "html" else "plain"
    return await handle_workflow_input(
        run_id, get_message_text_for_storage(context.message, mode),
        execution=build_telegram_execution_context(context.message),
        step_key=step_key, expected_step_version=int(step["version"]),
        interaction_version=int(context.session["version"]),
    )


async def _workflow_cancel(context: InteractionActionContext) -> InteractionActionResult:
    from bot.utils.page_renderer import render_page

    run_id = str((context.session.get("data") or {}).get("workflow_run_id") or "")
    if not run_id:
        raise RuntimeError("workflow interaction has no run identity")
    await cancel_workflow_run(
        run_id,
        execution=build_telegram_execution_context(context.callback),
    )
    await render_page(context.callback, "workflow_canceled")
    return InteractionActionResult(
        answer_text_key=None,
        session={**dict(context.session), "status": "canceled"},
    )


def register_workflow_runtime_handlers() -> None:
    """Install the closed workflow interaction adapters idempotently."""

    register_interaction_input_handler(
        owner_type="core",
        owner_id="core.workflows",
        interaction_key="workflow",
        handler=_workflow_input,
        replace=True,
    )
    register_interaction_action("workflow.cancel", _workflow_cancel, replace=True)


__all__ = ["register_workflow_runtime_handlers"]
