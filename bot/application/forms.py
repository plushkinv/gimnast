"""Account-owned form state, validation, and durable completion operations."""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from bot.application.context import ExecutionContext
from bot.services.authorization import actor_has_permission
from bot.services.form_definitions import decode_form_options, hydrate_form_field, hydrate_form_revision, resolve_localized_text
from bot.services.domain_events import create_domain_event
from bot.utils.numbers import decimal_text
from database.requests import ConfigurationChangedError, get_form, get_form_fields, get_form_revision, get_form_session, get_order_record, get_order_item_record, get_user_by_id, create_form_session_record, upsert_form_answer_record, list_form_answers, complete_form_session_record, set_form_session_status_record
MAX_FORM_MEDIA_BYTES = 20 * 1024 * 1024

_TEXT_PATTERN_RE = {
    "email": re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$"),
    "phone": re.compile(r"^\+?[0-9][0-9 ()-]{5,31}$"),
    "username": re.compile(r"^@?[A-Za-z0-9_]{3,32}$"),
    "slug": re.compile(r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$"),
    "digits": re.compile(r"^[0-9]+$"),
}


class FormRuntimeError(RuntimeError):
    """Base class for controlled form execution failures."""


class FormValidationError(FormRuntimeError):
    """A submitted value does not satisfy the pinned field contract."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ValidatedFormAnswer:
    answer_kind: str
    value: Any


def _required_error() -> FormValidationError:
    return FormValidationError("required", "A required value is missing.")


def _parse_datetime(value: str, timezone_name: str) -> datetime:
    source = value.strip()
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(source.replace("Z", "+00:00"))
    except ValueError:
        for pattern in ("%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S"):
            try:
                parsed = datetime.strptime(source, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        raise FormValidationError(
            "datetime", "The datetime value is invalid."
        )
    if parsed.tzinfo is None:
        zone = ZoneInfo(timezone_name)
        localized = parsed.replace(tzinfo=zone)
        if localized.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != parsed:
            raise FormValidationError("datetime", "The local datetime does not exist in this timezone.")
        parsed = localized
    return parsed.astimezone(timezone.utc)


def _choice_values(field: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        str(item["value"])
        for item in field.get("options") or decode_form_options(field.get("options_json"))
        if isinstance(item, Mapping) and item.get("value") is not None
    )


def _normalize_choice(
    field: Mapping[str, Any], value: object, *, locale: str
) -> str:
    source = str(value or "").strip()
    options = field.get("options") or decode_form_options(field.get("options_json"))
    for option in options:
        option_value = str(option.get("value") or "")
        label = resolve_localized_text(option.get("label"), locale)
        if source == option_value or (label and source.casefold() == label.casefold()):
            return option_value
    raise FormValidationError("choice", "The value is not an available choice.")


def _object_value(value: object, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _media_answer(field: Mapping[str, Any], value: object) -> ValidatedFormAnswer:
    if not isinstance(value, Mapping) or not isinstance(value.get("reference"), Mapping):
        raise FormValidationError("media", "An attachment reference is required")
    media_type = str(value.get("media_type") or "")
    if media_type not in tuple(field.get("allowed_media_types") or ()):
        raise FormValidationError("media_type", "Unsupported attachment type")
    size = value.get("file_size")
    if size is not None and (int(size) < 0 or int(size) > MAX_FORM_MEDIA_BYTES):
        raise FormValidationError("media_size", "Attachment exceeds its size limit")
    reference = dict(value["reference"])
    if not str(reference.get("provider") or "") or not str(reference.get("token") or ""):
        raise FormValidationError("media", "An attachment reference is required")
    normalized = {"media_type": media_type, "reference": reference, "file_name": str(value.get("file_name") or "")[:255], "mime_type": str(value.get("mime_type") or "")[:128], "file_size": int(size) if size is not None else None}
    if len(json.dumps(normalized, allow_nan=False).encode("utf-8")) > 8192:
        raise FormValidationError("media_reference_size", "Attachment reference exceeds its size limit")
    return ValidatedFormAnswer("media", normalized)

def validate_form_answer(
    field: Mapping[str, Any],
    value: object,
    *,
    locale: str = "ru",
    timezone_name: str = "UTC",
) -> ValidatedFormAnswer | None:
    """Validate and normalize one value without mutating form state."""
    field_type = str(field.get("field_type") or "")
    required = bool(field.get("is_required"))

    if field_type in {"text", "textarea"}:
        if value is not None and not isinstance(value, str):
            raise FormValidationError("text", "A text answer is required.")
        text = (value or "").strip()
        if not text:
            if required:
                raise _required_error()
            return None
        minimum = field.get("min_length")
        maximum = field.get("max_length")
        if minimum is not None and len(text) < int(minimum):
            raise FormValidationError("min_length", "The value is shorter than the minimum.")
        hard_maximum = min(int(maximum) if maximum is not None else 4096, 4096)
        if len(text) > hard_maximum:
            raise FormValidationError("max_length", "The value exceeds the maximum length.")
        pattern = field.get("validation_pattern")
        if pattern and not _TEXT_PATTERN_RE[str(pattern)].fullmatch(text):
            raise FormValidationError("pattern", "The value does not match the required pattern.")
        return ValidatedFormAnswer("text", text)

    if field_type == "number":
        source = str(value if value is not None else "").strip().replace(",", ".")
        if not source:
            if required:
                raise _required_error()
            return None
        try:
            number = Decimal(source)
        except InvalidOperation as exc:
            raise FormValidationError("number", "The value is not a number.") from exc
        if not number.is_finite():
            raise FormValidationError("number_nonfinite", "The number must be finite.")
        if field.get("min_value") is not None and number < Decimal(str(field["min_value"])):
            raise FormValidationError("min_value", "The number is below the minimum.")
        if field.get("max_value") is not None and number > Decimal(str(field["max_value"])):
            raise FormValidationError("max_value", "The number exceeds the maximum.")
        try:
            rendered = decimal_text(number)
        except ValueError as exc:
            raise FormValidationError("number_size", "The number exceeds the representation limit.") from exc
        return ValidatedFormAnswer("number", rendered)

    if field_type == "date":
        source = str(value or "").strip()
        if not source:
            if required:
                raise _required_error()
            return None
        parsed: date | None = None
        for parser in (
            lambda raw: date.fromisoformat(raw),
            lambda raw: datetime.strptime(raw, "%d.%m.%Y").date(),
        ):
            try:
                parsed = parser(source)
                break
            except ValueError:
                continue
        if parsed is None:
            raise FormValidationError("date", "The date value is invalid.")
        return ValidatedFormAnswer("date", parsed.isoformat())

    if field_type == "datetime":
        source = str(value or "").strip()
        if not source:
            if required:
                raise _required_error()
            return None
        parsed = _parse_datetime(source, timezone_name)
        return ValidatedFormAnswer(
            "datetime", parsed.isoformat().replace("+00:00", "Z")
        )

    if field_type == "single_choice":
        source = str(value or "").strip()
        if not source:
            if required:
                raise _required_error()
            return None
        return ValidatedFormAnswer(
            "choice", _normalize_choice(field, source, locale=locale)
        )

    if field_type == "multi_choice":
        if isinstance(value, str):
            raw_values: Sequence[object] = [
                item.strip() for item in value.split(",") if item.strip()
            ]
        elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
            raw_values = value
        elif value is None:
            raw_values = ()
        else:
            raise FormValidationError("choice", "The value must be a list of available choices.")
        normalized = tuple(
            dict.fromkeys(
                _normalize_choice(field, item, locale=locale) for item in raw_values
            )
        )
        if not normalized and required:
            raise _required_error()
        return ValidatedFormAnswer("choices", list(normalized)) if normalized else None

    if field_type in {"document", "photo", "video", "audio"}:
        return _media_answer(field, value)

    if field_type == "contact":
        contact = getattr(value, "contact", None)
        if contact is None and isinstance(value, Mapping):
            contact = value
        if contact is None:
            if not required and not str(value or "").strip():
                return None
            raise FormValidationError("contact", "A contact value is required.")
        phone = str(_object_value(contact, "phone_number") or "").strip()
        if not phone:
            raise FormValidationError("contact_phone", "The contact has no phone number.")
        return ValidatedFormAnswer(
            "contact",
            {
                "phone_number": phone[:64],
                "first_name": str(_object_value(contact, "first_name") or "")[:128],
                "last_name": str(_object_value(contact, "last_name") or "")[:128],
                "source_reference": _object_value(contact, "source_reference"),
            },
        )

    if field_type == "location":
        location = getattr(value, "location", None)
        if location is None and isinstance(value, Mapping):
            location = value
        if location is None:
            if not required and not str(value or "").strip():
                return None
            raise FormValidationError("location", "A location value is required.")
        try:
            latitude = float(_object_value(location, "latitude"))
            longitude = float(_object_value(location, "longitude"))
        except (TypeError, ValueError) as exc:
            raise FormValidationError("location_invalid", "The location value is malformed.") from exc
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise FormValidationError("location_range", "The coordinates are outside the allowed range.")
        return ValidatedFormAnswer(
            "location",
            {
                "latitude": latitude,
                "longitude": longitude,
                "horizontal_accuracy": _object_value(location, "horizontal_accuracy"),
            },
        )

    if field_type == "confirmation":
        if isinstance(value, bool):
            confirmed = value
        else:
            source = str(value or "").strip().casefold()
            if source in {"да", "yes", "true", "1", "подтверждаю"}:
                confirmed = True
            elif source in {"нет", "no", "false", "0"}:
                confirmed = False
            elif not source and not required:
                return None
            else:
                raise FormValidationError("confirmation", "A boolean confirmation is required.")
        if required and not confirmed:
            raise FormValidationError("confirmation_required", "Positive confirmation is required.")
        return ValidatedFormAnswer("confirmation", confirmed)

    raise FormRuntimeError("unsupported pinned form field type")


def prepare_form(form_id: int, *, execution: ExecutionContext, started_by: str = "user", pinned_revision_id: int | None = None, allow_admin_preview: bool = False, workflow_run_id: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    actor_id = execution.require_actor()
    if started_by not in {"user", "admin", "workflow", "event", "extension"}:
        raise ValueError("unsupported form launch source")
    account = get_user_by_id(actor_id)
    if account is None:
        raise PermissionError("form account unavailable")
    if started_by != "admin":
        from bot.application.authorization import require_account_action

        require_account_action(execution, workflow_run_id=workflow_run_id)
    form = get_form(int(form_id))
    revision_id = pinned_revision_id or (form or {}).get("active_revision_id")
    if form is None or revision_id is None or form.get("status") != "active":
        raise FormRuntimeError("form unavailable")
    if int(revision_id) != int(form.get("active_revision_id") or 0):
        raise ConfigurationChangedError("form configuration changed")
    revision = get_form_revision(int(revision_id))
    if revision is None or int(revision["form_id"]) != int(form_id) or revision["status"] != "published":
        raise FormRuntimeError("form revision unavailable")
    if started_by == "admin":
        if not actor_has_permission(actor_id, "core.forms.view"):
            raise PermissionError("form access denied")
        if revision["audience"] not in {"admin", "both"} and not (allow_admin_preview and actor_has_permission(actor_id, "core.forms.manage")):
            raise PermissionError("form audience denied")
    elif revision["audience"] not in {"user", "both"}:
        raise PermissionError("form audience denied")
    fields = [hydrate_form_field(row) for row in get_form_fields(int(revision_id))]
    if not fields:
        raise FormRuntimeError("form has no fields")
    return hydrate_form_revision(revision), fields


@dataclass(frozen=True)
class PreparedFormSessionStart:
    session_id: str
    revision: Mapping[str, Any]
    fields: Sequence[Mapping[str, Any]]
    existing: Mapping[str, Any] | None


def prepare_form_session_start(form_id: int, *, execution: ExecutionContext, started_by: str = "user", pinned_revision_id: int | None = None, allow_admin_preview: bool = False, order_id: int | None = None, order_item_id: int | None = None, workflow_run_id: str | None = None, workflow_step_key: str | None = None, form_session_id: str | None = None) -> PreparedFormSessionStart:
    """Validate ownership and resolve the pin before a transport acquires input."""
    from database.requests import sync_form_session_statuses

    sync_form_session_statuses()
    if (workflow_run_id is None) != (workflow_step_key is None):
        raise ValueError("workflow form linkage requires both identifiers")
    if (order_id is None) != (order_item_id is None):
        raise ValueError("Order form requires an Order and item")
    session_id = form_session_id or (
        uuid.uuid5(uuid.NAMESPACE_URL, f"gimnast:order-item-form:{order_item_id}").hex if order_item_id is not None else None
    ) or (
        uuid.uuid5(uuid.NAMESPACE_URL, f"gimnast:form:{workflow_run_id}:{workflow_step_key}").hex
        if workflow_run_id else uuid.uuid4().hex
    )
    existing = get_form_session(session_id)
    if existing is not None:
        if (
            existing["actor_user_id"] != execution.require_actor()
            or int(existing["form_id"]) != int(form_id)
            or existing["started_by"] != started_by
            or existing.get("order_id") != order_id
            or existing.get("order_item_id") != order_item_id
            or existing.get("workflow_run_id") != workflow_run_id
            or existing.get("workflow_step_key") != workflow_step_key
            or (pinned_revision_id is not None and int(existing["form_revision_id"]) != pinned_revision_id)
        ):
            raise ValueError("form identity belongs to another request")
        # Historical identity is retained, but an obsolete definition cannot run.
        pinned_revision_id = int(existing["form_revision_id"])
    revision, fields = prepare_form(
        form_id, execution=execution, started_by=started_by,
        pinned_revision_id=pinned_revision_id, allow_admin_preview=allow_admin_preview,
        workflow_run_id=workflow_run_id,
    )
    if workflow_run_id is not None:
        from database.requests import get_workflow_run, get_workflow_step_run

        run = get_workflow_run(workflow_run_id)
        if run is None or run.get("actor_user_id") != execution.actor_id:
            raise PermissionError("workflow form owner mismatch")
        if run["status"] in {"completed", "failed", "canceled"}:
            if run.get("last_error_code") == "configuration_changed":
                raise ConfigurationChangedError("workflow configuration changed")
            raise FormRuntimeError("workflow form run is terminal")
        if get_workflow_step_run(workflow_run_id, workflow_step_key) is None:
            raise FormRuntimeError("workflow form step is unavailable")
    if existing is None and order_id is not None:
        order = get_order_item_record(int(order_item_id))
        order_revision = get_form_revision(int(order.get("pre_payment_form_revision_id") or 0)) if order else None
        if order is None or order["order_id"] != order_id or int(order["user_id"]) != execution.actor_id or order["checkout_status"] != "awaiting_form" or order_revision is None or int(order_revision["form_id"]) != int(form_id):
            raise PermissionError("order form contract mismatch")
    return PreparedFormSessionStart(session_id, revision, fields, existing)


def start_form_session(form_id: int, *, execution: ExecutionContext, started_by: str = "user", pinned_revision_id: int | None = None, allow_admin_preview: bool = False, order_id: int | None = None, order_item_id: int | None = None, workflow_run_id: str | None = None, workflow_step_key: str | None = None, form_session_id: str | None = None) -> dict[str, Any]:
    prepared = prepare_form_session_start(
        form_id, execution=execution, started_by=started_by,
        pinned_revision_id=pinned_revision_id, allow_admin_preview=allow_admin_preview,
        order_id=order_id, order_item_id=order_item_id, workflow_run_id=workflow_run_id,
        workflow_step_key=workflow_step_key, form_session_id=form_session_id,
    )
    if prepared.existing is not None:
        return dict(prepared.existing)
    return create_form_session_record({"form_session_id": prepared.session_id, "form_id": int(form_id), "form_revision_id": int(prepared.revision["id"]), "actor_user_id": execution.actor_id, "execution_json": json.dumps(execution.to_record(), allow_nan=False), "started_by": started_by, "order_id": order_id, "order_item_id": order_item_id, "workflow_run_id": workflow_run_id, "workflow_step_key": workflow_step_key, "status": "active"})


def _owned_form_session(form_session_id: str, execution: ExecutionContext) -> dict[str, Any]:
    session = get_form_session(form_session_id)
    if session is None or int(session["actor_user_id"]) != execution.require_actor():
        raise PermissionError("form session is unavailable")
    return session


def get_owned_form_session(form_session_id: str, *, execution: ExecutionContext) -> dict[str, Any]:
    session = _owned_form_session(form_session_id, execution)
    account = get_user_by_id(execution.actor_id)
    if account is None:
        raise PermissionError("form account unavailable")
    if session["started_by"] == "admin":
        if not actor_has_permission(execution.actor_id, "core.forms.view") or (
            session["audience"] == "user"
            and not actor_has_permission(execution.actor_id, "core.forms.manage")
        ):
            raise PermissionError("form access revoked")
    elif session["audience"] not in {"user", "both"}:
        raise PermissionError("form access revoked")
    return session


def read_form_answers(
    field_keys: Sequence[str], *, execution: ExecutionContext,
    form_session_id: str | None = None, workflow_run_id: str | None = None,
    workflow_step_key: str | None = None,
) -> dict[str, ValidatedFormAnswer]:
    """Read selected completed values for the owner, without exposing persistence rows."""
    from bot.services.form_definitions import MAX_FORM_FIELDS, normalize_form_key

    if isinstance(field_keys, (str, bytes)) or not isinstance(field_keys, Sequence):
        raise TypeError("form answer fields must be an array")
    if not 1 <= len(field_keys) <= MAX_FORM_FIELDS:
        raise ValueError("form answer selection must contain 1..100 fields")
    selected = {normalize_form_key(key, field="field_key") for key in field_keys}
    if form_session_id is not None:
        if workflow_run_id is not None or workflow_step_key is not None:
            raise ValueError("select one form session or one workflow step")
    else:
        if not workflow_run_id or not workflow_step_key:
            raise ValueError("a form session or workflow run and step are required")
        from database.requests import get_workflow_run

        run = get_workflow_run(workflow_run_id)
        if run is None or run["actor_user_id"] != execution.require_actor():
            raise PermissionError("form answer workflow is unavailable")
        completed = json.loads(run["context_json"]).get("completed_forms", {})
        form_session_id = completed.get(workflow_step_key)
        if not form_session_id:
            return {}
    session = get_owned_form_session(form_session_id, execution=execution)
    if session["status"] != "completed":
        return {}
    if workflow_run_id is not None and (
        session.get("workflow_run_id") != workflow_run_id
        or session.get("workflow_step_key") != workflow_step_key
    ):
        raise PermissionError("form answer step does not match its workflow")
    return {
        row["field_key"]: ValidatedFormAnswer(row["answer_kind"], json.loads(row["value_json"]))
        for row in list_form_answers(form_session_id) if row["field_key"] in selected
    }


def save_form_answer(form_session_id: str, field_key: str, value: Any, *, execution: ExecutionContext, expected_version: int, expected_interaction_version: int | None = None) -> dict[str, Any] | None:
    session = get_owned_form_session(form_session_id, execution=execution)
    if session["started_by"] != "admin":
        from bot.application.authorization import require_account_action

        require_account_action(execution, workflow_run_id=session.get("workflow_run_id"))
    fields = [hydrate_form_field(row) for row in get_form_fields(int(session["form_revision_id"]))]
    field = next((item for item in fields if item["field_key"] == field_key), None)
    if field is None:
        raise FormRuntimeError("field is outside the pinned revision")
    # Multiple selection may temporarily be empty while the account edits it.
    validation_field = {**field, "is_required": False} if field["field_type"] == "multi_choice" else field
    answer = validate_form_answer(validation_field, value, locale=execution.locale, timezone_name=execution.timezone)
    if answer is None and field["field_type"] == "multi_choice":
        answer = ValidatedFormAnswer("choices", [])
    if answer is None:
        return None
    return upsert_form_answer_record({"form_session_id": form_session_id, "form_field_id": int(field["id"]), "field_key": field_key, "answer_kind": answer.answer_kind, "value_json": json.dumps(answer.value, ensure_ascii=False, allow_nan=False), "expected_form_version": expected_version, "detach_interaction": execution.source != "telegram", "expected_interaction_version": expected_interaction_version, "input_message_id": execution.source_metadata.get("message_id") if execution.source == "telegram" and execution.source_metadata.get("event_type") == "message" else None})


def complete_form_session(form_session_id: str, *, execution: ExecutionContext, expected_version: int) -> tuple[dict[str, Any], bool]:
    session = get_owned_form_session(form_session_id, execution=execution)
    if session["started_by"] != "admin" and session["status"] != "completed":
        from bot.application.authorization import require_account_action

        require_account_action(execution, workflow_run_id=session.get("workflow_run_id"))
    answers = {row["field_key"]: json.loads(row["value_json"]) for row in list_form_answers(form_session_id)}
    for field in get_form_fields(int(session["form_revision_id"])):
        if field["is_required"] and answers.get(field["field_key"]) in (None, "", []):
            raise FormValidationError("required", "Required form answers are missing")
    event_id = uuid.uuid5(uuid.NAMESPACE_URL, f"gimnast:form.completed:{form_session_id}").hex
    event = create_domain_event(
        "form.completed", source_type="form",
        actor={"kind": "user", "user_id": execution.actor_id},
        chat=ExecutionContext.from_record(json.loads(str(session["execution_json"]))).event_metadata(),
        subject={"type": "form_session", "key": form_session_id,
                 "form_session_id": form_session_id, "status": "completed"},
        payload={
            "form_session_id": form_session_id, "form_id": session["form_id"],
            "form_key": session["form_key"], "form_revision_id": session["form_revision_id"],
            "order_id": session.get("order_id"), "order_item_id": session.get("order_item_id"), "workflow_run_id": session.get("workflow_run_id"),
            "workflow_step_key": session.get("workflow_step_key"),
        },
        correlation_id=execution.correlation_id,
        idempotency_key=f"form.completed:{form_session_id}", event_id=event_id,
    )
    completed, is_new = complete_form_session_record(
        form_session_id, expected_version=expected_version, completion_event_id=event_id,
        completion_event_record=event.to_record(), detach_interaction=execution.source != "telegram")
    if completed.get("order_id") is not None:
        from database.requests import complete_order_form_record

        # The durable completion event retries this idempotent transition after a crash.
        complete_order_form_record(int(completed["order_id"]), form_session_id=form_session_id)
    return completed, is_new


def cancel_form_session(form_session_id: str, *, execution: ExecutionContext, expected_version: int) -> dict[str, Any] | None:
    # Ownership permits cleanup even after input access or an admin role is lost.
    _owned_form_session(form_session_id, execution)
    result = set_form_session_status_record(form_session_id, status="canceled", expected_version=expected_version)
    if result is None:
        current = _owned_form_session(form_session_id, execution)
        if current["status"] != "canceled":
            raise FormRuntimeError("form session changed concurrently")
        result = current
    from database.requests import sync_form_session_statuses

    sync_form_session_statuses()
    return result
