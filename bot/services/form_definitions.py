"""Declarative standalone form definitions, localization, and revision policy."""

from __future__ import annotations
from localization.runtime import ui_text
from bot.application.context import ExecutionContext
from bot.application.authorization import require_application_permission

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from bot.utils.numbers import decimal_text, normalize_integer
from typing import Any, Mapping

from bot.services.locale import installation_locale, locale_fallback_chain, normalize_locale
from database.requests import (
    clone_form_revision_record,
    create_form_record,
    delete_form_field_record,
    get_form,
    get_form_by_key,
    get_form_field,
    get_form_fields,
    get_form_revision,
    get_page,
    list_form_revisions,
    list_forms,
    publish_form_revision_record,
    set_form_status,
    update_form_revision_record,
    upsert_form_field_record,
)


FORM_FIELD_TYPES = frozenset(
    {
        "text",
        "textarea",
        "number",
        "date",
        "datetime",
        "single_choice",
        "multi_choice",
        "document",
        "photo",
        "video",
        "audio",
        "contact",
        "location",
        "confirmation",
    }
)
FORM_AUDIENCES = frozenset({"user", "admin", "both"})
FORM_VALIDATION_PATTERNS = frozenset(
    {"email", "phone", "username", "slug", "digits"}
)
FORM_MEDIA_TYPES = frozenset({"document", "photo", "video", "audio"})
MAX_FORM_FIELDS = 100
MAX_FORM_OPTIONS = 100

_FORM_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_OWNER_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_OPTION_VALUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


def normalize_form_key(value: object, *, field: str = "form_key") -> str:
    normalized = str(value or "").strip().casefold()
    if not _FORM_KEY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def _normalize_owner_id(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if not _OWNER_ID_RE.fullmatch(normalized):
        raise ValueError("invalid form owner_id")
    return normalized


def normalize_localized_text(
    value: object,
    *,
    field: str,
    max_length: int,
    required: bool = False,
    default_locale: str | None = None,
) -> str:
    """Serialize a bounded locale->plain-text map with normalized locale keys."""
    if isinstance(value, str):
        source: Mapping[object, object] = {default_locale or installation_locale(): value}
    elif isinstance(value, Mapping):
        source = value
    elif value is None and not required:
        source = {}
    else:
        raise TypeError(f"{field} must be a string or locale mapping")
    normalized: dict[str, str] = {}
    for raw_locale, raw_text in source.items():
        locale = normalize_locale(raw_locale)
        if locale is None:
            raise ValueError(f"{field} contains an invalid locale")
        if not isinstance(raw_text, str):
            raise TypeError(f"{field} values must be strings")
        text = raw_text.strip()
        if len(text) > max_length:
            raise ValueError(f"{field} exceeds {max_length} characters")
        if text:
            normalized[locale] = text
    if required and not normalized:
        raise ValueError(f"{field} must not be empty")
    return json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def decode_localized_text(value: object) -> dict[str, str]:
    try:
        payload = json.loads(value) if isinstance(value, str) else dict(value or {})
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        str(key): str(text)
        for key, text in payload.items()
        if isinstance(key, str) and isinstance(text, str) and text
    }


def resolve_localized_text(
    value: object,
    locale: object | None,
    *,
    fallback: str = "",
) -> str:
    values = decode_localized_text(value)
    for candidate in locale_fallback_chain(
        locale,
        fallback_locale=installation_locale(),
    ):
        if candidate in values:
            return values[candidate]
    if values:
        return values[sorted(values)[0]]
    return fallback


def _bounded_int(
    value: object | None,
    *,
    field: str,
    minimum: int = 0,
    maximum: int = 1_000_000,
) -> int | None:
    if value is None or value == "":
        return None
    normalized = normalize_integer(value, field=field)
    if normalized < minimum or normalized > maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}")
    return normalized


def _strict_bool(value: object, *, field: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise TypeError(f"{field} must be bool")
    return value


def _decimal_text(value: object | None, *, field: str) -> str | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a decimal number") from exc
    if not number.is_finite():
        raise ValueError(f"{field} must be finite")
    try:
        return decimal_text(number)
    except ValueError as exc:
        raise ValueError(f"{field} is too large") from exc


def _normalize_options(value: object) -> str:
    if value is None or value == "":
        raw_options: list[Any] = []
    elif isinstance(value, list):
        raw_options = value
    else:
        raise TypeError("options must be an array")
    if len(raw_options) > MAX_FORM_OPTIONS:
        raise ValueError(f"options cannot contain more than {MAX_FORM_OPTIONS} items")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_options:
        if not isinstance(item, Mapping):
            raise TypeError("each option must be an object")
        raw_option_value = item.get("value")
        if not isinstance(raw_option_value, str):
            raise TypeError("form option value must be a string")
        option_value = raw_option_value.strip()
        if not _OPTION_VALUE_RE.fullmatch(option_value):
            raise ValueError("invalid form option value")
        if option_value in seen:
            raise ValueError(f"duplicate form option value: {option_value}")
        seen.add(option_value)
        normalized.append(
            {
                "value": option_value,
                "label": json.loads(
                    normalize_localized_text(
                        item.get("label"),
                        field="option label",
                        max_length=128,
                        required=True,
                    )
                ),
            }
        )
    return json.dumps(
        normalized,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def decode_form_options(value: object) -> list[dict[str, Any]]:
    try:
        payload = json.loads(value) if isinstance(value, str) else list(value or [])
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(payload, list):
        return []
    return [dict(item) for item in payload if isinstance(item, Mapping)]


def _normalize_media_types(value: object, field_type: str) -> str:
    if value is None or value == "":
        items = [field_type] if field_type in FORM_MEDIA_TYPES else []
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
    else:
        raise TypeError("allowed_media_types must be an array")
    normalized = tuple(
        dict.fromkeys(str(item).strip().casefold() for item in items)
    )
    if any(item not in FORM_MEDIA_TYPES for item in normalized):
        raise ValueError("unsupported allowed media type")
    if field_type not in FORM_MEDIA_TYPES and normalized:
        raise ValueError("allowed_media_types applies only to media fields")
    if field_type in FORM_MEDIA_TYPES and not normalized:
        raise ValueError("media field must accept at least one media type")
    return json.dumps(normalized, separators=(",", ":"))


def normalize_form_field_spec(
    spec: Mapping[str, Any],
    *,
    default_position: int,
) -> dict[str, Any]:
    if not isinstance(spec, Mapping):
        raise TypeError("form field specification must be an object")
    field_key = normalize_form_key(spec.get("field_key"), field="field_key")
    field_type = str(spec.get("field_type") or "").strip().casefold()
    if field_type not in FORM_FIELD_TYPES:
        raise ValueError("unsupported form field type")
    position = _bounded_int(
        spec.get("position", default_position),
        field="position",
        maximum=999,
    )
    min_length = _bounded_int(spec.get("min_length"), field="min_length", maximum=4096)
    max_length = _bounded_int(spec.get("max_length"), field="max_length", maximum=4096)
    if min_length is not None and max_length is not None and min_length > max_length:
        raise ValueError("min_length cannot exceed max_length")
    min_value = _decimal_text(spec.get("min_value"), field="min_value")
    max_value = _decimal_text(spec.get("max_value"), field="max_value")
    if (
        min_value is not None
        and max_value is not None
        and Decimal(min_value) > Decimal(max_value)
    ):
        raise ValueError("min_value cannot exceed max_value")
    pattern = str(spec.get("validation_pattern") or "").strip().casefold() or None
    if pattern is not None and pattern not in FORM_VALIDATION_PATTERNS:
        raise ValueError("unsupported validation pattern")
    options_json = _normalize_options(spec.get("options"))
    options = decode_form_options(options_json)
    if field_type in {"single_choice", "multi_choice"} and not options:
        raise ValueError("choice field must define options")
    if field_type not in {"single_choice", "multi_choice"} and options:
        raise ValueError("options apply only to choice fields")
    if field_type not in {"text", "textarea"} and (
        min_length is not None or max_length is not None or pattern is not None
    ):
        raise ValueError("length and validation pattern apply only to text fields")
    if field_type != "number" and (min_value is not None or max_value is not None):
        raise ValueError("numeric range applies only to number fields")
    return {
        "field_key": field_key,
        "field_type": field_type,
        "position": int(position or 0),
        "label_json": normalize_localized_text(
            spec.get("label"),
            field="field label",
            max_length=256,
            required=True,
        ),
        "help_text_json": normalize_localized_text(
            spec.get("help_text"),
            field="field help text",
            max_length=2048,
        ),
        "error_text_json": normalize_localized_text(
            spec.get("error_text"),
            field="field error text",
            max_length=1024,
        ),
        "is_required": int(
            _strict_bool(
                spec.get("is_required"), field="is_required", default=False
            )
        ),
        "min_length": min_length,
        "max_length": max_length,
        "min_value": min_value,
        "max_value": max_value,
        "options_json": options_json,
        "allowed_media_types_json": _normalize_media_types(
            spec.get("allowed_media_types"), field_type
        ),
        "validation_pattern": pattern,
        "allow_back": int(
            _strict_bool(spec.get("allow_back"), field="allow_back", default=True)
        ),
        "allow_cancel": int(
            _strict_bool(
                spec.get("allow_cancel"), field="allow_cancel", default=True
            )
        ),
    }


def hydrate_form_field(record: Mapping[str, Any]) -> dict[str, Any]:
    field = dict(record)
    field["label"] = decode_localized_text(field.get("label_json"))
    field["help_text"] = decode_localized_text(field.get("help_text_json"))
    field["error_text"] = decode_localized_text(field.get("error_text_json"))
    field["options"] = decode_form_options(field.get("options_json"))
    try:
        media = json.loads(field.get("allowed_media_types_json") or "[]")
    except (TypeError, json.JSONDecodeError):
        media = []
    field["allowed_media_types"] = tuple(media) if isinstance(media, list) else ()
    field["is_required"] = bool(field.get("is_required"))
    field["allow_back"] = bool(field.get("allow_back"))
    field["allow_cancel"] = bool(field.get("allow_cancel"))
    return field


def hydrate_form_revision(record: Mapping[str, Any]) -> dict[str, Any]:
    revision = dict(record)
    revision["title"] = decode_localized_text(revision.get("title_json"))
    revision["description"] = decode_localized_text(revision.get("description_json"))
    revision["completion_text"] = decode_localized_text(
        revision.get("completion_text_json")
    )
    revision["notify_admins"] = bool(revision.get("notify_admins"))
    return revision


def create_form(
    *,
    form_key: object,
    title: object,
    audience: object = "user",
    description: object | None = None,
    completion_text: object | None = None,
    completion_page_key: object | None = None,
    notify_admins: bool = False,
    execution: ExecutionContext,
    owner_type: str = "core",
    owner_id: str = "core.forms",
    is_system: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    require_application_permission(execution, "core.forms.manage")
    normalized_key = normalize_form_key(form_key)
    normalized_audience = str(audience or "user").strip().casefold()
    if normalized_audience not in FORM_AUDIENCES:
        raise ValueError("unsupported form audience")
    normalized_owner_type = str(owner_type or "core").strip().casefold()
    if normalized_owner_type not in {"core", "extension"}:
        raise ValueError("unsupported form owner type")
    if not isinstance(notify_admins, bool):
        raise TypeError("notify_admins must be bool")
    normalized_completion_page = (
        str(completion_page_key).strip() if completion_page_key else None
    )
    if normalized_completion_page and get_page(normalized_completion_page) is None:
        raise ValueError("completion page does not exist")
    form, revision = create_form_record(
        {
            "form_key": normalized_key,
            "owner_type": normalized_owner_type,
            "owner_id": _normalize_owner_id(owner_id),
            "is_system": bool(is_system),
            "created_by_user_id": execution.actor_id,
            "audience": normalized_audience,
            "title_json": normalize_localized_text(
                title, field="form title", max_length=256, required=True
            ),
            "description_json": normalize_localized_text(
                description, field="form description", max_length=4096
            ),
            "completion_text_json": normalize_localized_text(
                completion_text or ui_text('runtime.9da235dcdd0d'),
                field="form completion text",
                max_length=2048,
            ),
            "completion_page_key": normalized_completion_page,
            "notify_admins": bool(notify_admins),
        }
    )
    return form, hydrate_form_revision(revision)


def create_form_revision(
    form_id: int,
    *,
    execution: ExecutionContext,
    source_revision_id: int | None = None,
) -> dict[str, Any]:
    require_application_permission(execution, "core.forms.manage")
    return hydrate_form_revision(
        clone_form_revision_record(
            int(form_id),
            created_by_user_id=execution.actor_id,
            source_revision_id=source_revision_id,
        )
    )


def update_form_revision(
    revision_id: int,
    patch: Mapping[str, Any],
    *, execution: ExecutionContext,
) -> dict[str, Any]:
    require_application_permission(execution, "core.forms.manage")
    if not isinstance(patch, Mapping) or not patch:
        raise ValueError("form revision patch must be a non-empty object")
    unknown = sorted(
        set(patch)
        - {
            "audience",
            "title",
            "description",
            "completion_text",
            "completion_page_key",
            "notify_admins",
        }
    )
    if unknown:
        raise ValueError(f"unknown form revision fields: {unknown}")
    updates: dict[str, Any] = {}
    if "audience" in patch:
        audience = str(patch["audience"] or "").strip().casefold()
        if audience not in FORM_AUDIENCES:
            raise ValueError("unsupported form audience")
        updates["audience"] = audience
    for public_name, column, limit, required in (
        ("title", "title_json", 256, True),
        ("description", "description_json", 4096, False),
        ("completion_text", "completion_text_json", 2048, False),
    ):
        if public_name in patch:
            updates[column] = normalize_localized_text(
                patch[public_name],
                field=f"form {public_name}",
                max_length=limit,
                required=required,
            )
    if "completion_page_key" in patch:
        page_key = str(patch["completion_page_key"] or "").strip() or None
        if page_key and get_page(page_key) is None:
            raise ValueError("completion page does not exist")
        updates["completion_page_key"] = page_key
    if "notify_admins" in patch:
        if not isinstance(patch["notify_admins"], bool):
            raise TypeError("notify_admins must be bool")
        updates["notify_admins"] = int(patch["notify_admins"])
    updated = update_form_revision_record(int(revision_id), updates)
    if updated is None:
        raise ValueError("form revision is missing or immutable")
    return hydrate_form_revision(updated)


def save_form_field(
    revision_id: int,
    spec: Mapping[str, Any],
    *,
    execution: ExecutionContext,
    field_id: int | None = None,
) -> dict[str, Any]:
    require_application_permission(execution, "core.forms.manage")
    fields = get_form_fields(int(revision_id))
    if field_id is None and len(fields) >= MAX_FORM_FIELDS:
        raise ValueError(f"form cannot contain more than {MAX_FORM_FIELDS} fields")
    existing = None
    if field_id is not None:
        existing = get_form_field(int(field_id))
        if existing is None or int(existing["form_revision_id"]) != int(revision_id):
            raise KeyError("form field not found")
    else:
        requested_key = str(spec.get("field_key") or "").strip().casefold()
        existing = next(
            (row for row in fields if str(row["field_key"]) == requested_key),
            None,
        )
        if existing is not None:
            field_id = int(existing["id"])
    if existing is not None:
        base = hydrate_form_field(existing)
        merged: dict[str, Any] = {
            "field_key": base["field_key"],
            "field_type": base["field_type"],
            "position": base["position"],
            "label": base["label"],
            "help_text": base["help_text"],
            "error_text": base["error_text"],
            "is_required": base["is_required"],
            "min_length": base["min_length"],
            "max_length": base["max_length"],
            "min_value": base["min_value"],
            "max_value": base["max_value"],
            "options": base["options"],
            "allowed_media_types": base["allowed_media_types"],
            "validation_pattern": base["validation_pattern"],
            "allow_back": base["allow_back"],
            "allow_cancel": base["allow_cancel"],
        }
        merged.update(dict(spec))
        spec = merged
    default_position = max((int(row["position"]) for row in fields), default=-1) + 1
    normalized = normalize_form_field_spec(spec, default_position=default_position)
    return hydrate_form_field(
        upsert_form_field_record(
            int(revision_id),
            normalized,
            field_id=field_id,
        )
    )


def delete_form_field(field_id: int, *, execution: ExecutionContext) -> bool:
    require_application_permission(execution, "core.forms.manage")
    if not delete_form_field_record(int(field_id)):
        raise ValueError("form field is missing or belongs to an immutable revision")
    return True


def _revision_fingerprint(revision: Mapping[str, Any], fields: list[dict[str, Any]]) -> str:
    payload = {
        "audience": revision["audience"],
        "title_json": revision["title_json"],
        "description_json": revision["description_json"],
        "completion_text_json": revision["completion_text_json"],
        "completion_page_key": revision["completion_page_key"],
        "notify_admins": int(revision["notify_admins"]),
        "fields": [
            {key: row[key] for key in _FORM_FINGERPRINT_FIELD_KEYS}
            for row in fields
        ],
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


_FORM_FINGERPRINT_FIELD_KEYS = (
    "field_key",
    "field_type",
    "position",
    "label_json",
    "help_text_json",
    "error_text_json",
    "is_required",
    "min_length",
    "max_length",
    "min_value",
    "max_value",
    "options_json",
    "allowed_media_types_json",
    "validation_pattern",
    "allow_back",
    "allow_cancel",
)


def publish_form_revision(revision_id: int, *, execution: ExecutionContext) -> dict[str, Any]:
    from bot.application.configuration_events import configuration_change_event

    require_application_permission(execution, "core.forms.manage")
    revision = get_form_revision(int(revision_id))
    if revision is None:
        raise KeyError("form revision not found")
    fields = get_form_fields(int(revision_id))
    if not fields:
        raise ValueError("form revision must contain at least one field")
    positions = [int(field["position"]) for field in fields]
    if len(positions) != len(set(positions)):
        raise ValueError("form field positions must be unique")
    return hydrate_form_revision(
        publish_form_revision_record(
            int(revision_id),
            schema_fingerprint=_revision_fingerprint(revision, fields),
            expected_revision=revision,
            expected_fields=fields,
            cancellation_event_factory=lambda row, current: configuration_change_event("form", row, current),
        )
    )


def change_form_status(form_id: int, status: str, *, execution: ExecutionContext) -> bool:
    require_application_permission(execution, "core.forms.manage")
    normalized = str(status or "").strip().casefold()
    form = get_form(int(form_id))
    if form is None:
        raise KeyError("form not found")
    if normalized == "active" and form.get("active_revision_id") is None:
        raise ValueError("form cannot be active without a published revision")
    return set_form_status(int(form_id), normalized)


def get_form_definition(form_id: int) -> dict[str, Any] | None:
    form = get_form(int(form_id))
    if form is None:
        return None
    revisions = [hydrate_form_revision(row) for row in list_form_revisions(int(form_id))]
    for revision in revisions:
        revision["fields"] = [
            hydrate_form_field(row) for row in get_form_fields(int(revision["id"]))
        ]
    result = dict(form)
    result["revisions"] = revisions
    return result


def get_form_definition_by_key(form_key: str) -> dict[str, Any] | None:
    form = get_form_by_key(normalize_form_key(form_key))
    return get_form_definition(int(form["id"])) if form else None


def list_available_forms(
    *,
    audience: str,
    locale: object | None,
    offset: int = 0,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    rows, total = list_forms(
        status="active",
        audience=audience,
        offset=offset,
        limit=limit,
    )
    items = []
    for row in rows:
        item = dict(row)
        item["title"] = resolve_localized_text(
            item.get("active_title_json"), locale, fallback=item["form_key"]
        )
        items.append(item)
    return items, total


__all__ = [
    "FORM_AUDIENCES",
    "FORM_FIELD_TYPES",
    "FORM_MEDIA_TYPES",
    "FORM_VALIDATION_PATTERNS",
    "MAX_FORM_FIELDS",
    "MAX_FORM_OPTIONS",
    "change_form_status",
    "create_form",
    "create_form_revision",
    "decode_form_options",
    "decode_localized_text",
    "delete_form_field",
    "get_form_definition",
    "get_form_definition_by_key",
    "hydrate_form_field",
    "hydrate_form_revision",
    "list_available_forms",
    "normalize_form_field_spec",
    "normalize_form_key",
    "normalize_localized_text",
    "publish_form_revision",
    "resolve_localized_text",
    "save_form_field",
    "update_form_revision",
]
