"""Durable standalone form execution on top of the interaction runtime."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, replace
from typing import Any, Literal, Mapping, Sequence

from aiogram.types import CallbackQuery, Message
from bot.application.context import ExecutionContext
from bot.adapters.telegram.context import build_telegram_execution_context
from bot.application.forms import FormRuntimeError, FormValidationError, ValidatedFormAnswer, validate_form_answer, _normalize_choice, _required_error

from bot.adapters.telegram.authorization import actor_has_permission
from bot.services.form_definitions import (
    hydrate_form_field,
    hydrate_form_revision,
    resolve_localized_text,
)
from bot.services.domain_events import process_domain_event
from bot.services.interactions import (
    ConflictPolicy,
    InteractionConflict,
    build_interaction_render_context,
    finish_interaction,
    get_expected_input_session,
    get_session,
    go_back,
    interaction_scope_key,
    start_interaction,
    transition_interaction,
)
from bot.adapters.telegram.locale import resolve_telegram_locale_context as resolve_locale_context
from bot.utils.text import get_message_text_for_storage
from database.requests import (
    ConfigurationChangedError,
    get_form,
    get_form_fields,
    get_form_revision,
    get_form_session_by_interaction,
    get_order_record,
    get_order_item_record,
    get_user_by_telegram_id,
    list_form_answers,
    list_scope_interaction_sessions,
    sync_form_session_statuses,
)


logger = logging.getLogger(__name__)

FORM_INTERACTION_OWNER = "core.forms"
FORM_INTERACTION_KEY = "form"
FORM_SESSION_TTL_SECONDS = 7 * 24 * 60 * 60

@dataclass(frozen=True)
class FormStartResult:
    outcome: str
    interaction: Mapping[str, Any] | None
    form_session: Mapping[str, Any] | None

    @property
    def ready(self) -> bool:
        return self.outcome in {"started", "continued", "replaced"}


def _decode_json(value: object, fallback: Any) -> Any:
    try:
        return json.loads(value) if isinstance(value, str) else value
    except (TypeError, json.JSONDecodeError):
        return fallback


def _json_dump(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _target_language(target: CallbackQuery | Message | None) -> object | None:
    user = getattr(target, "from_user", None)
    return getattr(user, "language_code", None)


def _locale_and_timezone(
    session: Mapping[str, Any],
    target: CallbackQuery | Message | None = None,
) -> tuple[str, str]:
    resolved = resolve_locale_context(
        actor_telegram_id=int(session["actor_telegram_id"]),
        chat_id=int(session["chat_id"]),
        thread_id=int(session.get("thread_id") or 0),
        telegram_locale=_target_language(target),
    )
    return resolved.locale, resolved.timezone


def _field_actions(field: Mapping[str, Any], index: int) -> tuple[str, ...]:
    actions: list[str] = []
    field_type = str(field["field_type"])
    if field_type in {"single_choice", "confirmation"}:
        actions.append("form.select")
    elif field_type == "multi_choice":
        actions.extend(("form.toggle", "form.next"))
    if field_type != "multi_choice" and not bool(field.get("is_required")):
        actions.append("form.next")
    if index > 0 and bool(field.get("allow_back")):
        actions.append("form.back")
    if bool(field.get("allow_cancel")):
        actions.append("form.cancel")
    return tuple(actions)


def extract_form_input(message: Message) -> Any:
    """Translate Telegram payloads to the same values accepted by any adapter."""
    for kind in ("photo", "document", "video", "audio"):
        media = getattr(message, kind, None)
        if media:
            media = media[-1] if kind == "photo" else media
            return {"media_type": kind, "reference": {"provider": "telegram", "token": media.file_id, "unique_id": media.file_unique_id}, "file_name": getattr(media, "file_name", None), "mime_type": getattr(media, "mime_type", None), "file_size": getattr(media, "file_size", None)}
    if message.contact:
        contact = message.contact
        return {"phone_number": contact.phone_number, "first_name": contact.first_name, "last_name": contact.last_name, "source_reference": {"provider": "telegram", "id": contact.user_id}}
    if message.location:
        location = message.location
        return {"latitude": location.latitude, "longitude": location.longitude, "horizontal_accuracy": location.horizontal_accuracy}
    return get_message_text_for_storage(message, "plain")


def _expected_input(field: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": "form_field",
        "field_id": int(field["id"]),
        "field_key": str(field["field_key"]),
        "field_type": str(field["field_type"]),
    }


def _load_runtime(
    interaction_session_id: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    sync_form_session_statuses()
    interaction = get_session(str(interaction_session_id))
    domain = get_form_session_by_interaction(str(interaction_session_id))
    if interaction is None or domain is None:
        raise FormRuntimeError("form session is unavailable")
    revision_row = get_form_revision(int(domain["form_revision_id"]))
    if revision_row is None:
        raise FormRuntimeError("pinned form revision is unavailable")
    revision = hydrate_form_revision(revision_row)
    fields = [
        hydrate_form_field(row)
        for row in get_form_fields(int(domain["form_revision_id"]))
    ]
    if not fields:
        raise FormRuntimeError("pinned form revision has no fields")
    return interaction, domain, revision, fields


def _is_form_actor(
    target: CallbackQuery | Message,
    interaction: Mapping[str, Any],
    domain: Mapping[str, Any],
) -> bool:
    """Use persisted ownership; callback/input adapters bind chat and topic."""
    actor = getattr(target, "from_user", None)
    return (
        actor is not None
        and int(actor.id) == int(interaction["actor_telegram_id"])
        and int(actor.id) == int(domain["actor_telegram_id"])
        and int(interaction["actor_user_id"]) == int(domain["actor_user_id"])
    )


async def _authorize_form_access(
    target: CallbackQuery | Message,
    interaction: Mapping[str, Any],
    domain: Mapping[str, Any],
    *,
    force_new: bool = False,
) -> bool:
    if _is_form_actor(target, interaction, domain):
        from bot.application.forms import get_owned_form_session
        from bot.application.authorization import require_account_action

        execution = build_telegram_execution_context(target)
        try:
            get_owned_form_session(str(domain["form_session_id"]), execution=execution)
            if domain["started_by"] != "admin":
                require_account_action(execution, workflow_run_id=domain.get("workflow_run_id"))
            return True
        except PermissionError:
            pass
    from bot.utils.page_renderer import render_page

    await render_page(target, "form_unavailable", force_new=force_new)
    return False


def _current_index(interaction: Mapping[str, Any]) -> int:
    try:
        return max(int((interaction.get("data") or {}).get("field_index", 0)), 0)
    except (TypeError, ValueError):
        return 0


def _transition_to_index(
    interaction: Mapping[str, Any],
    fields: Sequence[Mapping[str, Any]],
    index: int,
    *,
    push_history: bool = True,
) -> dict[str, Any]:
    data = dict(interaction.get("data") or {})
    data["field_index"] = int(index)
    if index >= len(fields):
        return transition_interaction(
            str(interaction["session_id"]),
            expected_version=int(interaction["version"]),
            step="review",
            data=data,
            expected_input=None,
            allowed_actions=("form.submit", "form.back", "form.cancel", "form.review_page"),
            push_history=push_history,
        )
    field = fields[index]
    return transition_interaction(
        str(interaction["session_id"]),
        expected_version=int(interaction["version"]),
        step=f"field_{index}",
        data=data,
        expected_input=_expected_input(field),
        allowed_actions=_field_actions(field, index),
        push_history=push_history,
    )


def start_form_session(
    form_id: int,
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int = 0,
    started_by: Literal["user", "admin", "workflow", "event", "extension"] = "user",
    order_id: int | None = None,
    order_item_id: int | None = None,
    workflow_run_id: str | None = None,
    workflow_step_key: str | None = None,
    conflict_policy: ConflictPolicy = "reject",
    expected_replacement: str | None = None,
    allow_admin_preview: bool = False,
    pinned_revision_id: int | None = None,
    execution: ExecutionContext | None = None,
    form_session_id: str | None = None,
) -> FormStartResult:
    """Pin the active revision and acquire the scope's single input owner."""
    from bot.application.forms import prepare_form_session_start, start_form_session as start_domain_form
    from database.requests import bind_form_interaction

    request_id = f"form:{workflow_run_id}:{workflow_step_key}" if workflow_run_id else f"form:{uuid.uuid4().hex}"
    bound_execution = build_telegram_execution_context(telegram_id=actor_telegram_id, request_id=request_id)
    if execution is not None and execution.actor_id != bound_execution.actor_id:
        raise PermissionError("form delivery actor does not match the Telegram binding")
    execution = execution or bound_execution
    execution = replace(execution, source_metadata={**dict(execution.source_metadata), "chat_id": chat_id, "thread_id": thread_id})
    get_expected_input_session(actor_telegram_id=actor_telegram_id, chat_id=chat_id, thread_id=thread_id)
    sync_form_session_statuses()
    scope_key = interaction_scope_key(scope_type="user_in_chat_topic", actor_telegram_id=actor_telegram_id, chat_id=chat_id, thread_id=thread_id)
    session_id = form_session_id
    for candidate in list_scope_interaction_sessions(scope_key, statuses=("active", "waiting", "queued")):
        if candidate.get("owner_type") != "core" or candidate.get("owner_id") != FORM_INTERACTION_OWNER:
            continue
        candidate_revision = get_form_revision(int(candidate["revision"]))
        candidate_data = (get_session(str(candidate["session_id"])) or {}).get("data") or {}
        if candidate_revision is not None and (
            int(candidate_revision["form_id"]) == int(form_id)
            and candidate_data.get("order_id") == order_id
            and candidate_data.get("order_item_id") == order_item_id
            and candidate_data.get("workflow_run_id") == workflow_run_id
            and candidate_data.get("workflow_step_key") == workflow_step_key
            and (pinned_revision_id is None or int(candidate["revision"]) == pinned_revision_id)
            and (form_session_id is None or candidate_data.get('form_session_id') == form_session_id)
        ):
            # Recheck the original launch authority, including a missing-domain retry.
            session_id = str(candidate_data["form_session_id"])
            started_by = str(candidate_data.get("started_by") or started_by)
            pinned_revision_id = int(candidate["revision"])
            break
    try:
        prepared = prepare_form_session_start(
            form_id, execution=execution, started_by=started_by,
            pinned_revision_id=pinned_revision_id, allow_admin_preview=allow_admin_preview,
            order_id=order_id, order_item_id=order_item_id, workflow_run_id=workflow_run_id,
            workflow_step_key=workflow_step_key, form_session_id=session_id,
        )
    except PermissionError:
        return FormStartResult("forbidden", None, None)
    except (FormRuntimeError, ConfigurationChangedError):
        return FormStartResult("unavailable", None, None)
    if prepared.existing is not None and prepared.existing["status"] not in {"active", "queued"}:
        return FormStartResult("unavailable", None, prepared.existing)
    session_id, revision, fields = prepared.session_id, prepared.revision, prepared.fields
    try:
        started = start_interaction(
            actor_telegram_id=actor_telegram_id, chat_id=chat_id, thread_id=thread_id,
            owner_type="core", owner_id=FORM_INTERACTION_OWNER, interaction_key=FORM_INTERACTION_KEY,
            revision=int(revision["id"]), step="field_0",
            data={"form_session_id": session_id, "field_index": 0, "started_by": started_by, "order_id": order_id, "order_item_id": order_item_id, "workflow_run_id": workflow_run_id, "workflow_step_key": workflow_step_key},
            expected_input=_expected_input(fields[0]), allowed_actions=_field_actions(fields[0], 0),
            conflict_policy=conflict_policy, ttl_seconds=FORM_SESSION_TTL_SECONDS,
            continuation_key=f"form.{session_id}",
            expected_replacement=expected_replacement,
        )
    except ConfigurationChangedError:
        return FormStartResult("unavailable", None, prepared.existing)
    if started.outcome == "conflict" or started.session is None:
        return FormStartResult("conflict", started.session, None)
    persisted_data = started.session.get("data") or {}
    try:
        domain = start_domain_form(
            form_id, execution=execution, started_by=str(persisted_data.get("started_by") or started_by),
            pinned_revision_id=int(started.session["revision"]), allow_admin_preview=allow_admin_preview,
            order_id=persisted_data.get("order_id"), order_item_id=persisted_data.get("order_item_id"), workflow_run_id=persisted_data.get("workflow_run_id"),
            workflow_step_key=persisted_data.get("workflow_step_key"),
            form_session_id=str(persisted_data["form_session_id"]),
        )
        domain = bind_form_interaction(str(domain["form_session_id"]), str(started.session["session_id"]))
    except Exception as exc:
        if started.outcome in {"started", "queued", "replaced"}:
            # Never close an existing continuation when a retry loses a race.
            try:
                finish_interaction(str(started.session["session_id"]), expected_version=int(started.session["version"]), status="error")
                sync_form_session_statuses()
            except Exception as cleanup_error:
                logger.warning("Form input cleanup deferred: session_id=%s error=%s", started.session["session_id"], type(cleanup_error).__name__)
        if isinstance(exc, ConfigurationChangedError):
            return FormStartResult("unavailable", None, prepared.existing)
        raise
    if started.outcome == "replaced":
        sync_form_session_statuses()
    return FormStartResult(started.outcome, get_session(str(started.session["session_id"])), domain)

async def continue_form_session(form_session_id: str, *, execution: ExecutionContext, target):
    """Attach an existing owned domain form to the caller's Telegram input scope."""
    from bot.application.forms import get_owned_form_session
    from bot.application.api import BusinessAPI
    from database.requests import get_user_by_id, get_form_revision

    BusinessAPI(execution).form(form_session_id)
    domain = get_owned_form_session(form_session_id, execution=execution)
    account = get_user_by_id(execution.require_actor())
    if not account or not account.get('telegram_id') or target is None:
        raise PermissionError('Telegram form continuation requires its bound account')
    revision = get_form_revision(domain['form_revision_id'])
    message = getattr(target, 'message', target)
    result = start_form_session(revision['form_id'], actor_telegram_id=account['telegram_id'],
        chat_id=message.chat.id, thread_id=getattr(message, 'message_thread_id', None) or 0,
        started_by=domain['started_by'], order_id=domain.get('order_id'), order_item_id=domain.get('order_item_id'),
        workflow_run_id=domain.get('workflow_run_id'), workflow_step_key=domain.get('workflow_step_key'),
        pinned_revision_id=domain['form_revision_id'], form_session_id=form_session_id, execution=execution,
        allow_admin_preview=domain['started_by']=='admin')
    if result.interaction and result.outcome != 'conflict':
        await render_form_session(target, result.interaction['session_id'], resume=True)
    return result


def start_order_form_session(
    form_revision_id: int,
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int = 0,
    order_item_id: int,
    conflict_policy: ConflictPolicy = "reject",
    execution: ExecutionContext | None = None,
) -> FormStartResult:
    """Resolve the historical form identity, then start its current configuration."""
    revision = get_form_revision(int(form_revision_id))
    user = get_user_by_telegram_id(int(actor_telegram_id))
    order = get_order_item_record(int(order_item_id))
    if (
        revision is None
        or user is None
        or order is None
        or int(order["user_id"]) != int(user["id"])
        or order["checkout_status"] != "awaiting_form"
        or order.get("pre_payment_form_revision_id") is None
        or int(order["pre_payment_form_revision_id"]) != int(form_revision_id)
    ):
        return FormStartResult("unavailable", None, None)
    return start_form_session(
        int(revision["form_id"]),
        actor_telegram_id=int(actor_telegram_id),
        chat_id=int(chat_id),
        thread_id=max(int(thread_id), 0),
        started_by="user",
        order_id=int(order["order_id"]),
        order_item_id=order_item_id,
        conflict_policy=conflict_policy,
        execution=execution,
    )


def find_open_form_session(
    *,
    actor_telegram_id: int,
    chat_id: int,
    thread_id: int = 0,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    # This read also performs interaction expiry/queue maintenance for the scope.
    get_expected_input_session(
        actor_telegram_id=int(actor_telegram_id),
        chat_id=int(chat_id),
        thread_id=max(int(thread_id), 0),
    )
    sync_form_session_statuses()
    scope_key = interaction_scope_key(
        scope_type="user_in_chat_topic",
        actor_telegram_id=int(actor_telegram_id),
        chat_id=int(chat_id),
        thread_id=max(int(thread_id), 0),
    )
    rows = list_scope_interaction_sessions(
        scope_key,
        statuses=("active", "waiting", "queued"),
    )
    for row in sorted(rows, key=lambda item: item.get("status") == "queued"):
        if row.get("owner_type") != "core" or row.get("owner_id") != FORM_INTERACTION_OWNER:
            continue
        interaction = get_session(str(row["session_id"]))
        domain = get_form_session_by_interaction(str(row["session_id"]))
        if interaction and domain:
            return interaction, domain
    return None


def _answer_by_field(form_session_id: str) -> dict[str, dict[str, Any]]:
    return {
        str(row["field_key"]): {
            **row,
            "value": _decode_json(row.get("value_json"), None),
        }
        for row in list_form_answers(str(form_session_id))
    }


def _store_answer(
    domain: Mapping[str, Any],
    interaction: Mapping[str, Any],
    field: Mapping[str, Any],
    answer: ValidatedFormAnswer,
    *,
    execution,
) -> dict[str, Any]:
    from bot.application.forms import save_form_answer

    return save_form_answer(
        str(domain["form_session_id"]), str(field["field_key"]), answer.value,
        execution=execution, expected_version=int(domain["version"]),
        expected_interaction_version=int(interaction["version"]),
    )


def _field_error(field: Mapping[str, Any], locale: str, error: FormValidationError) -> dict[str, Any]:
    configured = resolve_localized_text(field.get("error_text"), locale)
    return {"authored": configured, "code": error.code,
            "kinds": {error.code: True}, "is_stock": not bool(configured)}


def _option_label(field: Mapping[str, Any], value: object, locale: str) -> str:
    for option in field.get("options") or ():
        if str(option.get("value")) == str(value):
            return resolve_localized_text(option.get("label"), locale, fallback=str(value))
    return str(value)


def _answers_data(
    fields: Sequence[Mapping[str, Any]],
    answers: Mapping[str, Mapping[str, Any]],
    locale: str,
    timezone_name: str = "UTC",
) -> list[dict[str, Any]]:
    from bot.utils.datetime_format import format_datetime_for_display

    result = []
    for field in fields:
        answer = answers.get(str(field["field_key"]))
        value = answer.get("value") if answer else None
        kind = str(field["field_type"])
        item = {"label": resolve_localized_text(field.get("label"), locale, fallback=str(field["field_key"])),
                "answered": answer is not None, "kinds": {kind: True}}
        if kind == "single_choice":
            item["value"] = _option_label(field, value, locale) if answer else ""
        elif kind == "multi_choice":
            item["value"] = ", ".join(_option_label(field, entry, locale) for entry in value or [])
        elif kind == "confirmation":
            item["confirmed"] = bool(value)
        elif kind == "datetime":
            item["value"] = format_datetime_for_display(value, fallback="", timezone_name=timezone_name)
        elif isinstance(value, Mapping):
            if kind == "contact":
                item["value"] = " ".join(str(value.get(key) or "") for key in ("first_name", "last_name", "phone_number"))
            elif kind == "location":
                item["value"] = f"{value.get('latitude')}, {value.get('longitude')}"
            else:
                item["value"] = value.get("file_name") or value.get("media_type") or ""
                reference = value.get("reference") or {}
                if reference.get("provider") == "core":
                    item["attachment_id"] = reference["token"]
        else:
            item["value"] = value if value is not None else ""
        result.append(item)
    return result

def _form_options_context(
    field: Mapping[str, Any],
    current: Mapping[str, Any] | None,
    locale: str,
) -> list[dict[str, Any]]:
    field_type = str(field["field_type"])
    if field_type == "confirmation":
        options = (
            {"value": True, "label": ""},
            {"value": False, "label": ""},
        )
    elif field_type in {"single_choice", "multi_choice"}:
        options = tuple(
            {
                "value": str(item["value"]),
                "label": resolve_localized_text(item.get("label"), locale, fallback=str(item["value"])),
            }
            for item in field.get("options") or ()
        )
    else:
        return []
    selected_value = current.get("value") if current else None
    selected_set = set(selected_value or ()) if isinstance(selected_value, list) else {selected_value}
    return [
        {
            "value": item["value"],
            "label": item["label"],
            "selected": item["value"] in selected_set,
            "confirmation": field_type == "confirmation",
            "confirmed": bool(item["value"]) if field_type == "confirmation" else False,
            "action": "form.toggle" if field_type == "multi_choice" else "form.select",
            "field_id": int(field["id"]),
        }
        for item in options
    ]


async def render_form_session(
    target: CallbackQuery | Message | None,
    interaction_session_id: str,
    *,
    error: Mapping[str, Any] | None = None,
    force_new: bool = False,
    execution: ExecutionContext | None = None,
    bot: Any = None,
    review_page: int = 0,
    resume: bool = False,
) -> None:
    """Deliver each pending question under its durable claim and attempt budget."""
    interaction, domain, _, _ = _load_runtime(interaction_session_id)
    if execution is not None and execution.actor_id != domain["actor_user_id"]:
        raise PermissionError("form presentation binding does not match its owner")
    if target is None and (execution is None or bot is None):
        raise FormRuntimeError("background form rendering requires execution and transport")
    if target is not None and not await _authorize_form_access(target, interaction, domain, force_new=force_new):
        return
    if resume:
        from bot.application.interaction_delivery import resume_form_prompt

        if target is None:
            raise FormRuntimeError("form resume requires an explicit participant request")
        resume_form_prompt(interaction_session_id, execution=build_telegram_execution_context(target))
    if interaction["status"] in {"active", "waiting"} and interaction.get("current_message_id") is None:
        from bot.application.interaction_delivery import deliver_initial_prompt
        from bot.application.ports import current_presentation, presentation_scope
        from bot.adapters.telegram.workflows import TelegramPresentation

        current = current_presentation()
        transport = bot or getattr(current, "bot", None) or getattr(target, "bot", None)
        with presentation_scope(TelegramPresentation(transport, target, form_error=(interaction_session_id, error))):
            await deliver_initial_prompt(interaction_session_id)
        return
    await _render_form_session(target, interaction_session_id, error=error, force_new=force_new, execution=execution, bot=bot, review_page=review_page)


async def _render_form_session(
    target: CallbackQuery | Message | None,
    interaction_session_id: str,
    *,
    error: Mapping[str, Any] | None = None,
    force_new: bool = False,
    execution: ExecutionContext | None = None,
    bot: Any = None,
    review_page: int = 0,
) -> None:
    """Render one owned form prompt, including a worker-created Telegram wait."""
    from bot.application.forms import get_owned_form_session
    from bot.services.interactions import bind_interaction_render
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render, render_page
    from bot.utils.text import send_media_or_text
    from database.requests import get_user_by_id

    interaction, domain, revision, fields = _load_runtime(interaction_session_id)
    if target is not None:
        if not await _authorize_form_access(target, interaction, domain, force_new=force_new):
            return
        execution = execution or build_telegram_execution_context(target)
    elif execution is None or bot is None:
        raise FormRuntimeError("background form rendering requires execution and transport")
    get_owned_form_session(str(domain["form_session_id"]), execution=execution)
    if domain["started_by"] != "admin":
        from bot.application.authorization import require_account_action

        require_account_action(execution, workflow_run_id=domain.get("workflow_run_id"))
    account = get_user_by_id(execution.actor_id)
    if (
        account is None
        or account.get("telegram_id") != int(interaction["actor_telegram_id"])
        or execution.actor_id != int(interaction["actor_user_id"])
    ):
        raise PermissionError("form presentation binding does not match its owner")
    metadata = {**dict(execution.source_metadata), "telegram_id": account["telegram_id"],
                "chat_id": int(interaction["chat_id"]), "thread_id": int(interaction.get("thread_id") or 0)}
    if target is None:
        metadata.pop("message_id", None)
    execution = replace(execution, source_metadata=metadata)
    locale = execution.locale
    title = resolve_localized_text(revision.get("title"), locale, fallback=str(domain["form_key"]))
    context: dict[str, Any] = {
        **build_interaction_render_context(interaction),
        "form_title": title,
        "data": {"form": {"title": title}, "error": dict(error or {})},
    }
    visibility: dict[str, bool] = {}
    index = _current_index(interaction)
    if domain.get("status") not in {"active", "queued"}:
        page_key = "form_unavailable"
    elif domain.get("status") == "queued" or interaction.get("status") == "queued":
        page_key = "form_conflict"
    elif interaction.get("step") == "review" or index >= len(fields):
        from bot.utils.user_pages import detail_pages

        page_key = "form_review"
        page = detail_pages(
            _answers_data(fields, _answer_by_field(str(domain["form_session_id"])), locale, execution.timezone),
            review_page,
        )
        context["data"].update({**page, "answers": page["items"], "form": {"title": title[:80]},
                               "attachments": [item for item in page["items"] if item.get("attachment_id")]})
        visibility["form_back"] = bool(interaction.get("history"))
    else:
        page_key = "form_prompt"
        field = fields[index]
        field_key = str(field["field_key"])
        field_type = str(field["field_type"])
        context["data"].update({
            "field": {"label": resolve_localized_text(field.get("label"), locale, fallback=field_key),
                      "help": resolve_localized_text(field.get("help_text"), locale),
                      "required": bool(field.get("is_required"))},
            "step": index + 1, "step_count": len(fields),
            "options": _form_options_context(field, _answer_by_field(str(domain["form_session_id"])).get(field_key), locale),
        })
        visibility = {
            "form_options": field_type in {"single_choice", "multi_choice", "confirmation"},
            "form_next": field_type == "multi_choice" or not bool(field.get("is_required")),
            "form_back": index > 0 and bool(field.get("allow_back")),
            "form_cancel": bool(field.get("allow_cancel")),
        }
    if target is not None:
        await render_page(target, page_key, context=context, visibility=visibility,
                          force_new=force_new, execution=execution)
        return
    prepared = await prepare_page_render(bot, page_key, context=context, visibility=visibility,
                                         execution=execution, locale=locale)
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
        raise FormRuntimeError("background form page could not be prepared")
    message = await send_media_or_text(
        bot, chat_id=int(interaction["chat_id"]),
        message_thread_id=int(interaction.get("thread_id") or 0) or None,
        text=prepared.text, media=prepared.media, media_type=prepared.media_type,
        reply_markup=prepared.reply_markup,
    )
    if prepared.interaction_session_id and prepared.interaction_session_version and getattr(message, "message_id", None) is not None:
        bind_interaction_render(session_id=prepared.interaction_session_id,
                                session_version=prepared.interaction_session_version,
                                message_id=int(message.message_id), tokens=prepared.action_ref_tokens)

async def _store_telegram_attachment(message, domain, field, value):
    import tempfile
    from bot.application.form_attachments import upload_form_attachment, attachment_answer
    from bot.application.forms import MAX_FORM_MEDIA_BYTES

    class BoundedWriter:
        def __init__(self, target):
            self.target, self.size = target, 0
        def write(self, data):
            self.size += len(data)
            if self.size > MAX_FORM_MEDIA_BYTES:
                raise FormValidationError("media_size", "Attachment exceeds its size limit")
            return self.target.write(data)
        def seek(self, *args):
            return self.target.seek(*args)
        def flush(self):
            return self.target.flush()

    execution = build_telegram_execution_context(message)
    defaults = {"photo": "image/jpeg", "video": "video/mp4", "audio": "audio/mpeg", "document": "application/octet-stream"}
    with tempfile.TemporaryFile(prefix="gimnast-telegram-form-") as staged:
        await message.bot.download(value["reference"]["token"], destination=BoundedWriter(staged))
        staged.seek(0)
        async def chunks():
            while chunk := staged.read(65536):
                yield chunk
        row = await upload_form_attachment(execution=execution, form_session_id=domain["form_session_id"],
            field_key=field["field_key"], expected_version=domain["version"], media_type=value["media_type"],
            mime_type=value.get("mime_type") or defaults[value["media_type"]], file_name=value.get("file_name") or "attachment", chunks=chunks())
    return ValidatedFormAnswer("media", attachment_answer(row["attachment_id"], execution=execution))


async def handle_form_input(message: Message, session: Mapping[str, Any]) -> None:
    interaction, domain, _revision, fields = _load_runtime(str(session["session_id"]))
    if not await _authorize_form_access(message, interaction, domain, force_new=True):
        return
    if session.get("current_message_id") is None or interaction.get("current_message_id") is None:
        from database.requests import record_ignored_interaction_message

        record_ignored_interaction_message(str(interaction["session_id"]),
            expected_version=int(interaction["version"]), message_id=int(message.message_id))
        await render_form_session(message, str(interaction["session_id"]), force_new=True)
        return
    if int(session.get("version") or 0) != int(interaction["version"]):
        await render_form_session(message, str(interaction["session_id"]), force_new=True)
        return
    if (
        message.message_id <= max(int(interaction["data"].get("last_input_message_id", 0)), int(interaction["current_message_id"]))
        and domain.get("last_answer_interaction_version") != interaction["version"]
    ):
        return
    if domain.get("status") != "active" or interaction.get("status") != "waiting":
        from bot.utils.page_renderer import render_page

        await render_page(message, "form_unavailable", force_new=True)
        return
    index = _current_index(interaction)
    if index >= len(fields):
        await render_form_session(message, str(interaction["session_id"]), force_new=True)
        return
    field = fields[index]
    expected = interaction.get("expected_input") or {}
    if int(expected.get("field_id") or 0) != int(field["id"]):
        raise FormRuntimeError("form input contract is stale")
    locale, timezone_name = _locale_and_timezone(interaction, message)
    try:
        answer = validate_form_answer(
            field,
            extract_form_input(message),
            locale=locale,
            timezone_name=timezone_name,
        )
        if answer is not None and answer.answer_kind == "media":
            try:
                answer = await _store_telegram_attachment(message, domain, field, answer.value)
            except ValueError:
                raise FormValidationError("media", "Attachment could not be stored") from None
    except FormValidationError as exc:
        await render_form_session(
            message,
            str(interaction["session_id"]),
            error=_field_error(field, locale, exc),
            force_new=True,
        )
        return
    if answer is not None:
        _store_answer(domain, interaction, field, answer, execution=build_telegram_execution_context(message))
    interaction = {**interaction, "data": {**interaction["data"], "last_input_message_id": int(message.message_id)}}
    try:
        updated = _transition_to_index(interaction, fields, index + 1)
    except InteractionConflict:
        updated = get_session(str(interaction["session_id"]))
        if updated is None:
            raise FormRuntimeError("form interaction disappeared during transition")
    await render_form_session(message, str(updated["session_id"]), force_new=True)


async def show_form_review_page(callback: CallbackQuery, session: Mapping[str, Any], params: Mapping[str, Any]) -> None:
    interaction, domain, _revision, _fields = _load_runtime(str(session["session_id"]))
    if (
        int(session["version"]) != int(interaction["version"])
        or interaction["step"] != "review" or domain["status"] != "active"
        or interaction["status"] not in {"active", "waiting"}
    ):
        raise FormRuntimeError("form review action is stale")
    page = params.get("page", 0)
    if type(page) is not int or page < 0:
        raise FormRuntimeError("form review page is invalid")
    await render_form_session(callback, str(interaction["session_id"]), review_page=page)


def _checked_action_runtime(
    session: Mapping[str, Any], params: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    interaction, domain, revision, fields = _load_runtime(str(session["session_id"]))
    if int(session.get("version") or 0) != int(interaction["version"]):
        raise FormRuntimeError("form action is stale")
    if domain.get("status") != "active" or interaction.get("status") not in {"active", "waiting"}:
        raise FormRuntimeError("form session is not active")
    index = _current_index(interaction)
    if index >= len(fields):
        raise FormRuntimeError("form field action is unavailable on review")
    field = fields[index]
    if int(params.get("field_id") or field["id"]) != int(field["id"]):
        raise FormRuntimeError("form field action is stale")
    return interaction, domain, revision, fields, field


async def select_form_option(
    callback: CallbackQuery,
    session: Mapping[str, Any],
    params: Mapping[str, Any],
) -> None:
    interaction, domain, _revision, fields, field = _checked_action_runtime(session, params)
    if not await _authorize_form_access(callback, interaction, domain):
        return
    field_type = str(field["field_type"])
    if field_type not in {"single_choice", "confirmation"}:
        raise FormRuntimeError("selection action does not match the current field")
    raw_value = params.get("value")
    if field_type == "confirmation" and not isinstance(raw_value, bool):
        raise FormRuntimeError("confirmation action value is invalid")
    locale, timezone_name = _locale_and_timezone(interaction, callback)
    try:
        answer = validate_form_answer(
            field, raw_value, locale=locale, timezone_name=timezone_name
        )
        if answer is None:
            raise _required_error()
    except FormValidationError as exc:
        await render_form_session(
            callback,
            str(interaction["session_id"]),
            error=_field_error(field, locale, exc),
        )
        return
    _store_answer(domain, interaction, field, answer, execution=build_telegram_execution_context(callback))
    try:
        updated = _transition_to_index(
            interaction, fields, _current_index(interaction) + 1
        )
    except InteractionConflict:
        updated = get_session(str(interaction["session_id"]))
        if updated is None:
            raise FormRuntimeError("form interaction disappeared during selection")
    await render_form_session(callback, str(updated["session_id"]))


async def toggle_form_option(
    callback: CallbackQuery,
    session: Mapping[str, Any],
    params: Mapping[str, Any],
) -> None:
    interaction, domain, _revision, fields, field = _checked_action_runtime(session, params)
    if not await _authorize_form_access(callback, interaction, domain):
        return
    if field.get("field_type") != "multi_choice":
        raise FormRuntimeError("toggle action does not match the current field")
    locale, timezone_name = _locale_and_timezone(interaction, callback)
    value = _normalize_choice(field, params.get("value"), locale=locale)
    existing = _answer_by_field(str(domain["form_session_id"])).get(str(field["field_key"]))
    selected = list(existing.get("value") or []) if existing else []
    selected = [item for item in selected if item != value] if value in selected else [*selected, value]
    answer = validate_form_answer(
        {**field, "is_required": False},
        selected,
        locale=locale,
        timezone_name=timezone_name,
    )
    if answer is not None:
        _store_answer(domain, interaction, field, answer, execution=build_telegram_execution_context(callback))
    else:
        _store_answer(
            domain,
            interaction,
            field,
            ValidatedFormAnswer("choices", []),
            execution=build_telegram_execution_context(callback),
        )
    try:
        updated = _transition_to_index(
            interaction,
            fields,
            _current_index(interaction),
            push_history=False,
        )
    except InteractionConflict:
        updated = get_session(str(interaction["session_id"]))
        if updated is None:
            raise FormRuntimeError("form interaction disappeared during selection")
    await render_form_session(callback, str(updated["session_id"]))


async def next_form_step(
    callback: CallbackQuery,
    session: Mapping[str, Any],
    params: Mapping[str, Any],
) -> None:
    interaction, domain, _revision, fields, field = _checked_action_runtime(session, params)
    if not await _authorize_form_access(callback, interaction, domain):
        return
    answers = _answer_by_field(str(domain["form_session_id"]))
    current = answers.get(str(field["field_key"]))
    if field.get("is_required") and (
        current is None or current.get("value") in (None, "", [])
    ):
        locale, _ = _locale_and_timezone(interaction, callback)
        await render_form_session(
            callback,
            str(interaction["session_id"]),
            error=_field_error(field, locale, _required_error()),
        )
        return
    updated = _transition_to_index(interaction, fields, _current_index(interaction) + 1)
    await render_form_session(callback, str(updated["session_id"]))


async def back_form_step(callback: CallbackQuery, session: Mapping[str, Any]) -> None:
    interaction, domain, _revision, _fields = _load_runtime(str(session["session_id"]))
    if not await _authorize_form_access(callback, interaction, domain):
        return
    if domain.get("status") != "active":
        raise FormRuntimeError("form session is not active")
    updated = go_back(
        str(interaction["session_id"]),
        expected_version=int(interaction["version"]),
    )
    await render_form_session(callback, str(updated["session_id"]))


async def cancel_form_session(
    callback: CallbackQuery | Message,
    session: Mapping[str, Any],
) -> None:
    from bot.utils.page_renderer import render_page

    interaction, domain, _revision, _fields = _load_runtime(str(session["session_id"]))
    if not _is_form_actor(callback, interaction, domain):
        await render_page(callback, "form_unavailable")
        return
    finished = finish_interaction(
        str(interaction["session_id"]),
        expected_version=int(interaction["version"]),
        status="canceled",
    )
    from bot.application.forms import cancel_form_session as cancel_domain_form

    cancel_domain_form(
        str(domain["form_session_id"]),
        execution=build_telegram_execution_context(callback),
        expected_version=int(domain["version"]),
    )
    await render_page(
        callback,
        "form_cancelled",
        context={"interaction_session_id": finished["session_id"]},
    )


async def submit_form_session(callback: CallbackQuery, session: Mapping[str, Any]) -> None:
    from bot.utils.page_renderer import render_page

    interaction, domain, revision, fields = _load_runtime(str(session["session_id"]))
    if not await _authorize_form_access(callback, interaction, domain):
        return
    if interaction.get("step") != "review":
        raise FormRuntimeError("form is not ready for submission")
    answers_by_key = _answer_by_field(str(domain["form_session_id"]))
    missing = [
        field
        for field in fields
        if field.get("is_required")
        and (
            str(field["field_key"]) not in answers_by_key
            or answers_by_key[str(field["field_key"])].get("value") in (None, "", [])
        )
    ]
    if missing:
        raise FormRuntimeError("required form answers are missing")
    from bot.application.forms import complete_form_session

    completed, is_new = complete_form_session(
        str(domain["form_session_id"]), execution=build_telegram_execution_context(callback),
        expected_version=int(domain["version"]),
    )
    try:
        finish_interaction(
            str(interaction["session_id"]),
            expected_version=int(interaction["version"]),
            status="completed",
        )
    except InteractionConflict:
        refreshed = get_session(str(interaction["session_id"]))
        if not refreshed or refreshed.get("status") != "completed":
            raise
    refreshed_domain = get_form_session_by_interaction(str(interaction["session_id"]))
    if refreshed_domain is None:
        raise FormRuntimeError("completed form session disappeared")
    order_id = refreshed_domain.get("order_id")
    if order_id is not None:
        from bot.services.orders import get_order_by_id_for_user
        from bot.adapters.telegram.commerce_views import commerce_page_context
        order = get_order_by_id_for_user(int(order_id), execution=build_telegram_execution_context(callback))
        if order is None:
            raise FormRuntimeError("Order-linked form completed without its Order")
        await render_page(callback, "order_checkout", context=commerce_page_context(execution=build_telegram_execution_context(callback), order=order))
    else:
        locale, _ = _locale_and_timezone(interaction, callback)
        completion = resolve_localized_text(
            revision.get("completion_text"), locale
        )
        page_key = str(revision.get("completion_page_key") or "form_completed")
        await render_page(
            callback,
            page_key,
            context={"form_session_id": domain["form_session_id"], "form_completion": completion,
                     "data": {"completion": completion}},
        )
    if is_new:
        try:
            await process_domain_event(
                "outbox",
                str(refreshed_domain["completion_event_id"]),
            )
        except Exception as exc:
            logger.warning(
                "Durable form completion delivery deferred: event_id=%s error=%s",
                refreshed_domain.get("completion_event_id"),
                type(exc).__name__,
            )


__all__ = [
    "FORM_INTERACTION_KEY",
    "FORM_INTERACTION_OWNER",
    "FORM_SESSION_TTL_SECONDS",
    "FormRuntimeError",
    "FormStartResult",
    "FormValidationError",
    "ValidatedFormAnswer",
    "back_form_step",
    "cancel_form_session",
    "find_open_form_session",
    "handle_form_input",
    "next_form_step",
    "render_form_session",
    "select_form_option",
    "start_form_session",
    "start_order_form_session",
    "submit_form_session",
    "toggle_form_option",
    "validate_form_answer",
]
