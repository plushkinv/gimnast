"""Telegram delivery implementation for workflow presentation requests."""
from __future__ import annotations

import uuid
import json
from dataclasses import dataclass, replace
from typing import Any, Mapping

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.types import CallbackQuery, FSInputFile
from bot.application.ports import DeliveryError
from bot.services.workflow_actions import WorkflowActionContext, WorkflowActionResult, normalize_workflow_action_config
from bot.services.domain_events import EventDeliveryContext
from bot.services.form_definitions import get_form_definition_by_key, resolve_localized_text
from bot.services.interactions import build_interaction_render_context, start_interaction
from bot.services.temp_files import resolve_temp_relative_path
from bot.utils.text import send_media_or_text


@dataclass(frozen=True)
class TelegramWorkflowContext(WorkflowActionContext):
    bot: Any = None
    target: Any = None


@dataclass(frozen=True)
class TelegramEventDeliveryContext(EventDeliveryContext):
    bot: Any = None
    target: Any = None

def _text(value: object, locale: str, fallback: str = "") -> str:
    return resolve_localized_text(value, locale, fallback=fallback)


def _delivery_context(context: WorkflowActionContext) -> dict[str, Any]:
    return {
        "telegram_id": context.run.get("actor_telegram_id"),
        "workflow_title": _text(
            context.run.get("title_json"),
            context.locale,
            fallback=str(context.run.get("workflow_key") or "workflow"),
        ),
        "workflow_run_id": context.run["run_id"],
        "workflow_status": context.run.get("status"),
        "workflow_error": "",
        "correlation_id": context.run.get("correlation_id"),
        "form_step_key": context.config.get("form_step_key"),
        "data": {"workflow": {"run_id": context.run["run_id"], "key": context.run.get("workflow_key"),
                              "status": context.run.get("status")}, "subject": dict(context.subject)},
    }


async def _send_page(
    context: WorkflowActionContext,
    page_key: str,
    *,
    page_context: Mapping[str, Any] | None = None,
    force_new: bool = True,
    generated_file: Any = None,
) -> Any:
    runtime_context = {**_delivery_context(context), **dict(page_context or {})}
    delivery_metadata = {
        **dict(context.execution.source_metadata),
        "chat_id": context.run.get("chat_id"),
        "thread_id": int(context.run.get("thread_id") or 0),
    }
    if context.target is None:
        delivery_metadata.pop("message_id", None)
    delivery_execution = replace(context.execution, source_metadata=delivery_metadata)
    if context.target is None and (context.bot is None or context.run.get("chat_id") is None):
        raise RuntimeError("workflow page delivery has no Telegram target")
    from bot.utils.page_renderer import (
        PreparedPageRender,
        deliver_page_prepare_outcome,
        prepare_page_render,
    )
    from bot.services.interactions import bind_interaction_render

    prepared = await prepare_page_render(
        context.target if context.target is not None else context.bot,
        page_key,
        context=runtime_context,
        locale=context.locale,
        execution=delivery_execution,
        media_policy="runtime" if generated_file is not None else "page",
        runtime_media=generated_file, runtime_media_type="document" if generated_file is not None else None,
    )
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
        raise RuntimeError("workflow page could not be materialized")
    if context.target is not None:
        delivery = await deliver_page_prepare_outcome(
            context.target,
            prepared,
            execution=delivery_execution,
            force_new=force_new,
            fallback_context=runtime_context,
        )
        if delivery.status != "ready" or delivery.message is None:
            raise DeliveryError("workflow_page_delivery_unconfirmed", retryable=False)
        return delivery.message
    message = await send_media_or_text(
        context.bot,
        chat_id=int(context.run["chat_id"]),
        message_thread_id=int(context.run.get("thread_id") or 0) or None,
        text=prepared.text,
        media=prepared.media,
        media_type=prepared.media_type,
        reply_markup=prepared.reply_markup,
    )
    if message is None or getattr(message, "message_id", None) is None:
        raise DeliveryError("workflow_page_delivery_unconfirmed", retryable=False)
    if (
        prepared.interaction_session_id
        and prepared.interaction_session_version
        and getattr(message, "message_id", None) is not None
    ):
        bind_interaction_render(
            session_id=prepared.interaction_session_id,
            session_version=prepared.interaction_session_version,
            message_id=int(message.message_id),
            tokens=prepared.action_ref_tokens,
        )
    return message


async def _execute_presentation(context: WorkflowActionContext) -> WorkflowActionResult:
    """Execute one validated built-in action through bounded core facades."""
    action = str(context.step["action_type"])
    config = normalize_workflow_action_config(action, context.config)
    if action == "show_page":
        await _send_page(
            context,
            str(config["page_key"]),
            force_new=bool(config["force_new"]),
        )
        return WorkflowActionResult(result={"delivered": True, "page_key": config["page_key"]}, context_patch={"ui_delivered": True})
    if action == "send_generated_file":
        from aiogram.types import BufferedInputFile
        from bot.application.workflow_files import retain_workflow_file
        from database.file_storage import read_file_content

        stored = await retain_workflow_file(context)
        await _send_page(
            context, str(config["page_key"]), generated_file=BufferedInputFile(read_file_content(stored), filename=stored['file_name']),
            page_context={"data": {**_delivery_context(context)["data"], "file": {"name": stored['file_name']}}},
        )
        return WorkflowActionResult(result={"delivered": True, "file_id": stored['file_id'], "file_name": stored['file_name']}, context_patch={"ui_delivered": True})
    if action == "start_form":
        from bot.adapters.telegram.forms import render_form_session, start_form_session

        definition = get_form_definition_by_key(str(config["form_key"]))
        if definition is None:
            return WorkflowActionResult(status="terminal_failed", error_code="form_unavailable", error_detail="Configured form is unavailable.")
        actor_id = context.run.get("actor_telegram_id")
        chat_id = context.run.get("chat_id")
        if actor_id is None or chat_id is None:
            return WorkflowActionResult(status="terminal_failed", error_code="form_target_missing", error_detail="Workflow form requires an actor and chat.")
        started = start_form_session(
            int(definition["id"]),
            actor_telegram_id=int(actor_id),
            chat_id=int(chat_id),
            thread_id=int(context.run.get("thread_id") or 0),
            started_by="workflow",
            conflict_policy=str(config["conflict_policy"]),
            workflow_run_id=str(context.run["run_id"]),
            workflow_step_key=str(context.step["step_key"]),
            pinned_revision_id=int(context.context["active_form_session"]["form_revision_id"]),
            execution=context.execution,
        )
        if started.outcome == "conflict" or started.interaction is None or started.form_session is None:
            return WorkflowActionResult(status="retryable_failed", error_code="interaction_conflict", error_detail="Another interaction owns the Telegram scope.", retry_delay_seconds=5)
        if started.outcome in {"started", "replaced"} or (
            started.outcome == "continued" and not started.interaction.get("current_message_id")
        ):
            await render_form_session(
                context.target, str(started.interaction["session_id"]),
                execution=context.execution, bot=context.bot,
            )
        return WorkflowActionResult(
            status="awaiting_user",
            result={"form_session_id": started.form_session["form_session_id"], "interaction_session_id": started.interaction["session_id"], "queued": started.outcome == "queued"},
            interaction_session_id=str(started.interaction["session_id"]),
        )
    if action == "notify_admin":
        from bot.adapters.telegram.authorization import permission_recipients
        from bot.adapters.telegram.locale import recipient_execution_context
        from bot.extensions.runtime_context import extension_execution_context

        if context.bot is None:
            raise RuntimeError("workflow administrator notification has no Telegram bot")
        bot = context.bot
        delivered: list[int] = []
        failures: list[int] = []
        for recipient in permission_recipients(str(config["permission_key"])):
            try:
                execution = recipient_execution_context(context.execution, int(recipient))
                recipient_context = TelegramWorkflowContext(
                    **{
                        **context.__dict__,
                        "run": {**dict(context.run), "chat_id": int(recipient), "actor_telegram_id": int(recipient), "thread_id": 0},
                        "target": None, "execution": execution, "locale": execution.locale,
                    }
                )
                with extension_execution_context(execution, bot=bot, surface="telegram"):
                    await _send_page(recipient_context, str(config["page_key"]))
                delivered.append(int(recipient))
            except Exception:
                failures.append(int(recipient))
        if failures and not delivered:
            return WorkflowActionResult(status="retryable_failed", error_code="admin_delivery_failed", error_detail="No administrator notification was delivered.", retry_delay_seconds=10)
        return WorkflowActionResult(result={"delivered_recipients": delivered, "failed_recipients": failures})
    if action == "await_admin":
        return WorkflowActionResult(status="awaiting_admin", result={"permission_key": config["permission_key"]})
    if action == "await_user":
        actor_id = context.run.get("actor_telegram_id")
        chat_id = context.run.get("chat_id")
        if actor_id is None or chat_id is None:
            return WorkflowActionResult(status="terminal_failed", error_code="user_target_missing", error_detail="User wait requires an actor and chat.")
        started = start_interaction(
            actor_telegram_id=int(actor_id),
            chat_id=int(chat_id),
            thread_id=int(context.run.get("thread_id") or 0),
            owner_type="core",
            owner_id="core.workflows",
            interaction_key="workflow",
            revision=int(context.run["workflow_revision_id"]),
            step=f"wait_{str(context.step['step_key'])[:110]}",
            data={"workflow_run_id": context.run["run_id"], "step_key": context.step["step_key"], "input_key": config["input_key"], "input_kind": config["input_kind"]},
            expected_input={"kind": config["input_kind"], "workflow_run_id": context.run["run_id"], "step_key": context.step["step_key"]},
            allowed_actions=("workflow.cancel",),
            conflict_policy=str(config["conflict_policy"]),
            continuation_key=(
                "wf."
                + uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"gimnast:workflow-input:{context.run['run_id']}:{context.step['step_key']}",
                ).hex
            ),
        )
        if started.outcome == "conflict" or started.session is None:
            return WorkflowActionResult(status="retryable_failed", error_code="interaction_conflict", error_detail="Another interaction owns the Telegram scope.", retry_delay_seconds=5)
        if context.run['status'] == 'awaiting_user':
            from database.requests import bind_waiting_workflow_interaction
            from bot.services.interactions import finish_interaction
            try:
                bind_waiting_workflow_interaction(context.run['run_id'], context.step['step_key'], started.session['session_id'],
                    actor_id=context.execution.require_actor(), expected_run_version=context.run['version'],
                    expected_step_version=context.step_run['version'])
            except Exception:
                if started.outcome in {'started', 'queued', 'replaced'}:
                    finish_interaction(started.session['session_id'], expected_version=started.session['version'], status='canceled')
                raise
        if started.outcome != "queued" and started.session.get("current_message_id") is None:
            from bot.application.interaction_delivery import deliver_initial_prompt

            await deliver_initial_prompt(str(started.session["session_id"]))
        return WorkflowActionResult(
            status="awaiting_user",
            result={"interaction_session_id": started.session["session_id"], "input_key": config["input_key"], "input_kind": config["input_kind"], "queued": started.outcome == "queued"},
            interaction_session_id=str(started.session["session_id"]),
        )
    raise ValueError("unsupported workflow presentation action")


async def continue_workflow_input(run_id, *, execution, bot, target=None):
    """Move a current account-owned wait to Telegram, retaining its business identity."""
    from bot.application.api import BusinessAPI
    from bot.services.workflow_runtime import get_runtime_workflow_run
    from database.requests import get_workflow_step_run
    from bot.application.ports import presentation_scope

    view = BusinessAPI(execution).workflow_run(run_id)
    if view.status != 'awaiting_user':
        raise ValueError('workflow is not waiting for input')
    if view.form_session_id:
        from bot.adapters.telegram.forms import continue_form_session
        return await continue_form_session(view.form_session_id, execution=execution, target=target)
    if view.input is None:
        raise ValueError('workflow has no transferable input')
    run = get_runtime_workflow_run(run_id)
    step = get_workflow_step_run(run_id, view.input.step_key)
    presentation = TelegramPresentation(bot, target)
    context = WorkflowActionContext(run=run, step=step, step_run=step,
        config=json.loads(step['action_config_json']), subject=run['subject'], context=run['context'],
        actor=run['actor'], chat=run['chat'], locale=execution.locale, execution=execution)
    with presentation_scope(presentation):
        return await presentation.execute_workflow_presentation(context)


class TelegramPresentation:
    async def manage_resource(self, operation, *, execution, reference=None, resource_id=None):
        from bot.integrations.telegram_reads import ControlledTelegramReads
        from bot.services.telegram_resources import bind_resource, verify_resource, parse_resource_reference
        reads = ControlledTelegramReads(self.bot)
        if operation == 'bind':
            return await bind_resource(reads, actor_id=execution.require_actor(), reference=parse_resource_reference(reference))
        if operation == 'verify':
            result = await verify_resource(reads, actor_id=execution.require_actor(), resource_id=resource_id)
            return result['resource']
        raise ValueError('Unsupported resource operation')

    async def own_membership(self, resource_id: int, *, execution: Any) -> Any:
        from bot.integrations.telegram_reads import ControlledTelegramReads

        return await ControlledTelegramReads(self.bot).own_membership(
            actor_id=execution.require_actor(), resource_id=resource_id,
        )

    def __init__(self, bot: Any, target: Any = None, *, form_error: tuple[str, Any] | None = None):
        self.bot = bot
        self.target = target
        self.form_error = form_error
        self._broadcast_tasks = set()

    def validate_broadcast_delivery(self, content, *, execution):
        from database.requests import get_user_by_id
        if content.get('poll_source') == 'generated' and not get_user_by_id(execution.require_actor()).get('telegram_id'):
            raise DeliveryError('telegram_required', retryable=False)

    def dispatch_broadcast(self, launch, *, execution):
        import asyncio
        from bot.adapters.telegram.broadcast import deliver_broadcast

        task = asyncio.create_task(deliver_broadcast(self.bot, execution=execution, launch=launch))
        self._broadcast_tasks.add(task)
        def completed(finished):
            self._broadcast_tasks.discard(finished)
            if not finished.cancelled():
                finished.exception()
        task.add_done_callback(completed)

    async def close_broadcasts(self):
        import asyncio
        tasks = tuple(self._broadcast_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _matching_target(self, telegram_id: int, chat_id: int, thread_id: int) -> Any:
        target = self.target
        message = getattr(target, "message", target)
        if (
            getattr(getattr(target, "from_user", None), "id", None) != telegram_id
            or getattr(getattr(message, "chat", None), "id", None) != chat_id
            or int(getattr(message, "message_thread_id", None) or 0) != thread_id
        ):
            return None
        return target

    async def deliver_interaction_prompt(self, session_id: str, *, execution: Any) -> None:
        from bot.services.interactions import get_session
        from database.requests import get_user_by_id, get_workflow_step_run
        from bot.services.workflow_runtime import get_runtime_workflow_run
        from bot.extensions.runtime_context import extension_execution_context

        session = get_session(session_id)
        if session is None or session["status"] not in {"active", "waiting"} or session.get("current_message_id") is not None:
            return
        account = get_user_by_id(execution.require_actor())
        if account is None or session["actor_user_id"] != execution.actor_id or account.get("telegram_id") != session["actor_telegram_id"]:
            raise DeliveryError("prompt_owner_mismatch", retryable=False)
        target = self._matching_target(session["actor_telegram_id"], session["chat_id"], int(session.get("thread_id") or 0))
        try:
            with extension_execution_context(execution, bot=self.bot, surface="telegram"):
                if session["owner_id"] == "core.forms":
                    from bot.adapters.telegram.forms import _render_form_session

                    error = self.form_error[1] if self.form_error and self.form_error[0] == session_id else None
                    await _render_form_session(
                        target, session_id, error=error,
                        force_new=not isinstance(target, CallbackQuery) or not bool(session["data"].get("prompt_generation")),
                        execution=execution, bot=self.bot,
                    )
                    return
                if session["owner_id"] != "core.workflows":
                    raise DeliveryError("prompt_owner_unavailable", retryable=False)
                from bot.application.authorization import require_account_action

                run = get_runtime_workflow_run(str(session["data"]["workflow_run_id"]))
                step_key = str(session["data"]["step_key"])
                step = get_workflow_step_run(str(session["data"]["workflow_run_id"]), step_key)
                if run is None or step is None or run["status"] not in {"running", "awaiting_user"} or run["current_step_key"] != step_key or step["action_type"] != "await_user":
                    return
                if run["trigger_type"] != "admin":
                    require_account_action(execution, workflow_run_id=str(run["run_id"]))
                config = normalize_workflow_action_config("await_user", json.loads(step["action_config_json"]))
                context = TelegramWorkflowContext(
                    run={**run, "actor_telegram_id": session["actor_telegram_id"], "chat_id": session["chat_id"], "thread_id": session.get("thread_id")},
                    step=step, step_run=step, config=config, subject=run["subject"],
                    context=run["context"], actor=run["actor"], chat=run["chat"],
                    locale=execution.locale, execution=execution, bot=self.bot, target=target,
                )
                await _send_page(context, str(config["page_key"]), page_context={
                    **build_interaction_render_context(session),
                })
        except DeliveryError as exc:
            if exc.code == "workflow_page_delivery_unconfirmed":
                raise DeliveryError(exc.code, retryable=True) from exc
            raise
        except (TelegramRetryAfter, TelegramNetworkError, TelegramServerError) as exc:
            raise DeliveryError("telegram_prompt_retryable", retryable=True, retry_after=getattr(exc, "retry_after", 0)) from exc
        except (TelegramBadRequest, TelegramForbiddenError, PermissionError, ValueError) as exc:
            raise DeliveryError("telegram_prompt_unavailable", retryable=False) from exc

    def extension_scope(self, execution: Any, *, surface: str) -> Any:
        from bot.extensions.runtime_context import extension_execution_context

        return extension_execution_context(execution, bot=self.bot, surface=surface)

    async def deliver_coupon(self, coupon: Any, *, execution: Any) -> Any:
        from bot.adapters.telegram.marketing import deliver_coupon

        with self.extension_scope(execution, surface="telegram"):
            return await deliver_coupon(self.bot, coupon, execution=execution)

    async def send_extension_user(self, extension_id: str, user_id: int, *, idempotency_key: str, content: Any) -> Any:
        from bot.extensions.telegram import ControlledExtensionTelegram

        return await ControlledExtensionTelegram(extension_id).send_user(
            user_id, idempotency_key=idempotency_key, **content,
        )

    async def deliver_event(self, context: EventDeliveryContext) -> Any:
        from bot.adapters.telegram.access import consume_access_notification_event
        from bot.adapters.telegram.configuration_notifications import consume_configuration_notification_event
        from bot.adapters.telegram.form_notifications import consume_form_notification_event
        from bot.adapters.telegram.marketing import consume_marketing_notification_event
        from bot.extensions.runtime_context import extension_execution_context

        delivery = TelegramEventDeliveryContext(**context.__dict__, bot=self.bot)
        with extension_execution_context(context.execution, bot=self.bot, surface="telegram"):
            if context.envelope.event_type == 'support.message_recorded':
                from bot.adapters.telegram.support import consume_support_notification

                return await consume_support_notification(delivery)
            if context.envelope.event_type == "payment.duplicate_received":
                from bot.adapters.telegram.payment_notifications import consume_payment_notification_event

                return await consume_payment_notification_event(delivery)
            if context.envelope.event_type == "form.completed":
                return await consume_form_notification_event(delivery)
            if context.envelope.event_type in {"form.configuration_changed", "workflow.configuration_changed"}:
                return await consume_configuration_notification_event(delivery)
            if context.envelope.event_type.startswith("access."):
                return await consume_access_notification_event(delivery)
            return await consume_marketing_notification_event(delivery)

    async def execute_workflow_presentation(self, context: WorkflowActionContext) -> WorkflowActionResult:
        from database.requests import get_user_by_id

        account = get_user_by_id(context.execution.actor_id) if context.execution.actor_id else None
        telegram_id = account.get("telegram_id") if account else None
        metadata = context.execution.source_metadata
        run = {
            **dict(context.run),
            "actor_telegram_id": telegram_id,
            "chat_id": metadata.get("chat_id") or telegram_id,
            "thread_id": metadata.get("thread_id") or 0,
        }
        # A request may drain another account's durable work; never edit its sender.
        target = self._matching_target(telegram_id, run["chat_id"], run["thread_id"])
        delivery = TelegramWorkflowContext(
            **{**context.__dict__, "run": run}, bot=self.bot, target=target
        )
        try:
            from bot.extensions.runtime_context import extension_execution_context
            from bot.application.ports import presentation_scope

            with presentation_scope(self), extension_execution_context(context.execution, bot=self.bot, surface="telegram"):
                return await _execute_presentation(delivery)
        except (TelegramRetryAfter, TelegramNetworkError, TelegramServerError) as exc:
            raise DeliveryError("telegram_retryable", retryable=True, retry_after=getattr(exc, "retry_after", 0)) from exc
        except (TelegramBadRequest, TelegramForbiddenError) as exc:
            raise DeliveryError("telegram_terminal", retryable=False) from exc
