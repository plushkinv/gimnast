"""Registration adapters between forms and the closed interaction registries."""

from __future__ import annotations

from bot.adapters.telegram.forms import (
    back_form_step,
    cancel_form_session,
    handle_form_input,
    next_form_step,
    select_form_option,
    show_form_review_page,
    submit_form_session,
    toggle_form_option,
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


async def _select(context: InteractionActionContext) -> InteractionActionResult:
    await select_form_option(context.callback, context.session, context.params)
    return InteractionActionResult(answer_text_key=None)


async def _toggle(context: InteractionActionContext) -> InteractionActionResult:
    await toggle_form_option(context.callback, context.session, context.params)
    return InteractionActionResult(answer_text_key=None)


async def _next(context: InteractionActionContext) -> InteractionActionResult:
    await next_form_step(context.callback, context.session, context.params)
    return InteractionActionResult(answer_text_key=None)


async def _back(context: InteractionActionContext) -> InteractionActionResult:
    await back_form_step(context.callback, context.session)
    return InteractionActionResult(answer_text_key=None)


async def _cancel(context: InteractionActionContext) -> InteractionActionResult:
    await cancel_form_session(context.callback, context.session)
    return InteractionActionResult(answer_text_key=None)


async def _submit(context: InteractionActionContext) -> InteractionActionResult:
    await submit_form_session(context.callback, context.session)
    return InteractionActionResult(answer_text_key=None)


async def _review_page(context: InteractionActionContext) -> InteractionActionResult:
    await show_form_review_page(context.callback, context.session, context.params)
    return InteractionActionResult(answer_text_key=None)


async def _input(context: InteractionInputContext) -> None:
    await handle_form_input(context.message, context.session)


def register_form_runtime_handlers() -> None:
    for action, handler in (
        ("form.select", _select),
        ("form.toggle", _toggle),
        ("form.next", _next),
        ("form.back", _back),
        ("form.cancel", _cancel),
        ("form.submit", _submit),
        ("form.review_page", _review_page),
    ):
        register_interaction_action(action, handler, replace=True)
    register_interaction_input_handler(
        owner_type="core",
        owner_id="core.forms",
        interaction_key="form",
        handler=_input,
        replace=True,
    )


register_form_runtime_handlers()


__all__ = ["register_form_runtime_handlers"]
