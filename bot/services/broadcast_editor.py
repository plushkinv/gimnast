"""Durable staged editor used by the contextual Yadreno Admin skill."""

from __future__ import annotations
from localization.runtime import ui_text

import copy
import hashlib
import json
import secrets
import time
from typing import Any, Callable, Optional

from bot.application.context import ExecutionContext
from bot.services.authorization import actor_has_permission, require_permission
from bot.services.broadcast_content import (
    BROADCAST_KIND_MESSAGE,
    BROADCAST_KIND_POLL,
    normalize_broadcast_content,
)
from bot.services.broadcast_audience import (
    broadcast_audience_state,
)
from bot.services.broadcast_validation import (
    BroadcastValidationError,
    validate_broadcast_message,
    validate_generated_poll,
)
from database.requests import (
    apply_broadcast_editor_stage,
    compare_and_swap_broadcast_stage,
    count_users_for_typed_broadcast,
    delete_broadcast_confirmation,
    delete_broadcast_editor_stage,
    get_broadcast_audience_contract,
    get_broadcast_confirmation_raw,
    get_broadcast_editor_snapshot,
    get_setting,
    get_users_for_broadcast,
    get_users_for_typed_broadcast,
    normalize_audience_contract,
    pop_broadcast_confirmation_raw,
    recipient_ids_hash,
    save_broadcast_draft_snapshot,
    set_broadcast_confirmation_raw,
)

BROADCAST_STAGE_TTL_SECONDS = 24 * 60 * 60
BROADCAST_CONFIRM_TTL_SECONDS = 10 * 60
BROADCAST_STAGE_SCHEMA_VERSION = 4

DEFAULT_BROADCAST_STYLE_PROFILE: dict[str, Any] = {
    "schema_version": 1,
    "tone": "friendly_professional",
    "address": "polite_you",
    "emoji_level": "medium",
    "length": "compact",
    "headline": "emoji_bold",
    "paragraphs": "short",
    "cta": "direct_calm",
    "use_lists": True,
    "custom_instructions": "",
}

_STYLE_ENUMS = {
    "tone": frozenset({
        "friendly_professional",
        "professional",
        "friendly",
        "empathetic",
        "formal",
        "informal",
    }),
    "address": frozenset({"polite_you", "informal_you", "neutral"}),
    "emoji_level": frozenset({"none", "low", "medium", "high"}),
    "length": frozenset({"compact", "standard", "detailed"}),
    "headline": frozenset({"none", "bold", "emoji_bold"}),
    "paragraphs": frozenset({"short", "standard"}),
    "cta": frozenset({"direct_calm", "direct", "soft", "none"}),
}
_STYLE_KEYS = frozenset(DEFAULT_BROADCAST_STYLE_PROFILE)


class BroadcastEditorError(ValueError):
    """Raised for invalid stage actions or stale local state."""


def _editor_actor(execution: ExecutionContext) -> int:
    """Keep normal broadcast access and the established assistant admission."""
    actor_id = execution.require_actor()
    if not actor_has_permission(actor_id, "core.marketing.broadcast"):
        require_permission(actor_id, "core.admin.access")
    return actor_id


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def validate_style_profile(data: Any, *, partial: bool = False) -> dict[str, Any]:
    """Validate a complete style profile or an agent-authored patch."""
    if not isinstance(data, dict):
        raise BroadcastEditorError(ui_text('runtime.d7ec1ad71527'))
    unknown = set(data) - _STYLE_KEYS
    if unknown:
        raise BroadcastEditorError(ui_text('runtime.25e5efa8eb0e') + ", ".join(sorted(unknown)))
    profile = dict(data) if partial else {**DEFAULT_BROADCAST_STYLE_PROFILE, **data}
    for key, allowed in _STYLE_ENUMS.items():
        if key in profile and profile[key] not in allowed:
            raise BroadcastEditorError(ui_text('runtime.dc6658c61eae', p0=f'{key}'))
    if "schema_version" in profile and profile["schema_version"] != 1:
        raise BroadcastEditorError(ui_text('runtime.62b6c21724bc'))
    if "use_lists" in profile and not isinstance(profile["use_lists"], bool):
        raise BroadcastEditorError(ui_text('runtime.0dad7118d050'))
    if "custom_instructions" in profile:
        instructions = profile["custom_instructions"]
        if not isinstance(instructions, str):
            raise BroadcastEditorError(ui_text('runtime.0cfab6ebcbf5'))
        if len(instructions) > 1000:
            raise BroadcastEditorError(ui_text('runtime.074d30f18f94'))
    return profile


def load_broadcast_style_profile(raw: Optional[str] = None) -> dict[str, Any]:
    """Load a valid style profile, falling back after damaged JSON."""
    if raw is None:
        raw = get_setting("broadcast_style_profile")
    try:
        data = json.loads(raw) if raw else {}
        return validate_style_profile(data)
    except (TypeError, json.JSONDecodeError, BroadcastEditorError):
        return copy.deepcopy(DEFAULT_BROADCAST_STYLE_PROFILE)


def _parse_content(raw: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    try:
        return normalize_broadcast_content(json.loads(raw))
    except (TypeError, json.JSONDecodeError):
        return None


def _parse_audience(raw: Optional[str]) -> dict[str, Any]:
    try:
        return normalize_audience_contract(json.loads(raw)) if raw else get_broadcast_audience_contract()
    except (TypeError, ValueError, json.JSONDecodeError):
        return get_broadcast_audience_contract()


def _new_stage(snapshot: dict[str, Optional[str]]) -> dict[str, Any]:
    now = int(time.time())
    return {
        "schema_version": BROADCAST_STAGE_SCHEMA_VERSION,
        "generation": secrets.token_hex(16),
        "base_config_revision": _safe_int(snapshot.get("config_revision")),
        "stage_revision": 0,
        "created_at": now,
        "updated_at": now,
        "content": _parse_content(snapshot.get("content")),
        "audience": _parse_audience(snapshot.get("audience")),
        "default_style_patch": {},
        "one_off_style_override": {},
        "dirty_fields": [],
        "style_rewrite_required": False,
    }


def _parse_stage(raw: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    try:
        stage = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(stage, dict) or stage.get("schema_version") != 4:
        return None
    if not isinstance(stage.get("dirty_fields"), list):
        return None
    stage["schema_version"] = BROADCAST_STAGE_SCHEMA_VERSION
    stage["content"] = normalize_broadcast_content(stage.get("content"))
    try:
        stage["audience"] = normalize_audience_contract(stage.get("audience"))
        stage["default_style_patch"] = validate_style_profile(
            stage.get("default_style_patch") or {}, partial=True
        )
        stage["one_off_style_override"] = validate_style_profile(
            stage.get("one_off_style_override") or {}, partial=True
        )
    except BroadcastEditorError:
        return None
    stage["base_config_revision"] = _safe_int(stage.get("base_config_revision"))
    stage["stage_revision"] = _safe_int(stage.get("stage_revision"))
    stage["created_at"] = _safe_int(stage.get("created_at"))
    stage["updated_at"] = _safe_int(stage.get("updated_at"))
    stage["style_rewrite_required"] = bool(stage.get("style_rewrite_required"))
    stage["dirty_fields"] = sorted({str(item) for item in stage["dirty_fields"]})
    return stage


def ensure_broadcast_editor_stage(execution: ExecutionContext) -> tuple[dict[str, Any], dict[str, Optional[str]]]:
    """Return a durable non-expired stage, creating or rebasing when safe."""
    actor_id = _editor_actor(execution)
    for _attempt in range(5):
        snapshot = get_broadcast_editor_snapshot(actor_id)
        stage = _parse_stage(snapshot.get("stage"))
        now = int(time.time())
        expired = bool(stage and now - stage.get("updated_at", 0) >= BROADCAST_STAGE_TTL_SECONDS)
        clean_stale = bool(
            stage
            and not stage.get("dirty_fields")
            and stage.get("base_config_revision") != _safe_int(snapshot.get("config_revision"))
        )
        if stage is not None and not expired and not clean_stale:
            return stage, snapshot
        candidate = _new_stage(snapshot)
        raw = _json_dumps(candidate)
        changed, _current = compare_and_swap_broadcast_stage(actor_id, snapshot, raw)
        if changed:
            return candidate, {**snapshot, "stage": raw}
    raise BroadcastEditorError(ui_text('runtime.69c619e20884'))


def _effective_style(stage: dict[str, Any], snapshot: dict[str, Optional[str]]) -> dict[str, Any]:
    profile = load_broadcast_style_profile(snapshot.get("style"))
    profile.update(stage.get("default_style_patch") or {})
    profile.update(stage.get("one_off_style_override") or {})
    return validate_style_profile(profile)


def _validate_stage_content(content: Optional[dict[str, Any]]) -> None:
    if not content:
        raise BroadcastEditorError(ui_text('runtime.c233b77795de'))
    if content.get("kind") == BROADCAST_KIND_MESSAGE:
        validate_broadcast_message(
            content.get("text"),
            has_photo=bool(content.get("photo_file_id")),
        )
        return
    if content.get("kind") == BROADCAST_KIND_POLL:
        if content.get("poll_source") == "generated":
            validate_generated_poll(content)
            return
        if not content.get("draft_chat_id") or not content.get("draft_message_id"):
            raise BroadcastEditorError(ui_text('runtime.f837d4796d43'))
        return
    raise BroadcastEditorError(ui_text('runtime.e48fc6992da1'))


def _material_state(content: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not content:
        return {"kind": "none"}
    if content.get("kind") == BROADCAST_KIND_POLL:
        return {
            "kind": "poll",
            "question": str(content.get("question") or ""),
            "options": list(content.get("options") or []),
            "poll_type": str(content.get("poll_type") or "regular"),
            "is_anonymous": bool(content.get("is_anonymous", True)),
            "allows_multiple_answers": bool(content.get("allows_multiple_answers", False)),
            "generated": content.get("poll_source") == "generated",
        }
    return {
        "kind": "message",
        "text": str(content.get("text") or ""),
        "has_photo": bool(content.get("photo_file_id")),
        "photo_id": str(content['photo_file_id']).removeprefix('app-file:')
            if str(content.get('photo_file_id') or '').startswith('app-file:') else None,
    }


def _state_payload(
    execution: ExecutionContext,
    stage: dict[str, Any],
    snapshot: dict[str, Optional[str]],
    *,
    status: str = "ok",
    changed_fields: Optional[list[str]] = None,
) -> dict[str, Any]:
    current_config_revision = _safe_int(snapshot.get("config_revision"))
    config_conflict = stage.get("base_config_revision") != current_config_revision
    dirty_fields = list(stage.get("dirty_fields") or [])
    recipient_count = count_users_for_typed_broadcast(stage.get("audience"), execution=execution)
    validation_error = ""
    try:
        _validate_stage_content(stage.get("content"))
    except (BroadcastEditorError, BroadcastValidationError) as error:
        validation_error = str(error)
    effective_style = _effective_style(stage, snapshot)
    audience = broadcast_audience_state(recipient_count, stage.get("audience"))
    return {
        "status": status,
        "stage_revision": int(stage.get("stage_revision") or 0),
        "generation": str(stage['generation']),
        "base_config_revision": int(stage.get("base_config_revision") or 0),
        "config_revision": current_config_revision,
        "config_conflict": config_conflict,
        "changed_fields": changed_fields or [],
        "dirty_fields": dirty_fields,
        "material": _material_state(stage.get("content")),
        "audience": audience,
        "style": {
            "effective": effective_style,
            "default_patch": dict(stage.get("default_style_patch") or {}),
            "one_off_override": dict(stage.get("one_off_style_override") or {}),
            "rewrite_required": bool(stage.get("style_rewrite_required")),
        },
        "validation_error": validation_error,
        "ready_to_launch": bool(
            not validation_error
            and not config_conflict
            and not stage.get("style_rewrite_required")
            and recipient_count > 0
        ),
    }


def get_broadcast_editor_state(execution: ExecutionContext) -> dict[str, Any]:
    """Return compact aggregate state safe to send to the hub."""
    snapshot = get_broadcast_editor_snapshot(_editor_actor(execution))
    stage = _parse_stage(snapshot.get('stage'))
    payload = _state_payload(execution, stage or _new_stage(snapshot), snapshot)
    expired = bool(stage and int(time.time()) - stage['updated_at'] >= BROADCAST_STAGE_TTL_SECONDS)
    payload['stage_exists'] = stage is not None
    payload['stage_expired'] = expired
    payload['ready_to_launch'] = stage is not None and not expired and payload['ready_to_launch']
    return payload


def _conflict_payload(execution: ExecutionContext, status: str = "conflict") -> dict[str, Any]:
    stage, snapshot = ensure_broadcast_editor_stage(execution)
    return _state_payload(execution, stage, snapshot, status=status)


def _mutate_stage(
    execution: ExecutionContext,
    expected_stage_revision: int,
    mutator: Callable[[dict[str, Any]], list[str]],
    *, expected_generation: str | None = None, image_receipt=None,
) -> dict[str, Any]:
    actor_id = _editor_actor(execution)
    if image_receipt is None:
        stage, snapshot = ensure_broadcast_editor_stage(execution)
    else:
        snapshot = get_broadcast_editor_snapshot(actor_id)
        stage = _parse_stage(snapshot.get('stage'))
        if stage is None or int(time.time()) - stage['updated_at'] >= BROADCAST_STAGE_TTL_SECONDS:
            return {**get_broadcast_editor_state(execution), 'status': 'conflict'}
    if stage["stage_revision"] != int(expected_stage_revision) or (expected_generation is not None and stage['generation'] != expected_generation):
        return _state_payload(execution, stage, snapshot, status="conflict")
    if stage["base_config_revision"] != _safe_int(snapshot.get("config_revision")):
        return _state_payload(execution, stage, snapshot, status="config_conflict")

    updated = copy.deepcopy(stage)
    changed_fields = mutator(updated)
    updated["stage_revision"] = stage["stage_revision"] + 1
    updated["updated_at"] = int(time.time())
    receipt_args = {}
    if image_receipt is not None:
        result = _state_payload(execution, updated, snapshot, changed_fields=changed_fields)
        receipt_args['image_receipt'] = (*image_receipt, result)
    success, _current_raw = compare_and_swap_broadcast_stage(
        actor_id,
        snapshot,
        _json_dumps(updated),
        **receipt_args,
    )
    if not success:
        if image_receipt is not None:
            return {**get_broadcast_editor_state(execution), 'status': 'conflict'}
        return _conflict_payload(execution)
    if image_receipt is not None:
        return result
    refreshed = get_broadcast_editor_snapshot(actor_id)
    return _state_payload(execution, updated, refreshed, changed_fields=changed_fields)


def execute_broadcast_editor_action(execution: ExecutionContext, args: dict[str, Any]) -> str:
    """Execute one allowlisted local editor action and return compact JSON."""
    require_permission(execution.require_actor(), "core.admin.access")
    action = str(args.get("action") or "")
    try:
        if action == "get_state":
            payload = get_broadcast_editor_state(execution)
        else:
            if "expected_stage_revision" not in args:
                raise BroadcastEditorError(ui_text('runtime.c67a45848fbf'))
            expected = int(args["expected_stage_revision"])
            if action == "stage_message":
                payload = _stage_message(execution, expected, args)
            elif action == "stage_poll":
                payload = _stage_poll(execution, expected, args)
            elif action == "stage_style":
                payload = _stage_style(execution, expected, args)
            elif action == "stage_audience":
                payload = _stage_audience(execution, expected, args)
            else:
                raise BroadcastEditorError(ui_text('runtime.6bd0704e5de3'))
    except (BroadcastEditorError, BroadcastValidationError, TypeError, ValueError) as error:
        payload = {"status": "error", "error": str(error)}
    return _json_dumps(payload)


def stage_local_broadcast_photo(execution: ExecutionContext, photo_file_id: str) -> dict[str, Any]:
    """Stage a Telegram-owned photo locally without exposing its file id to the hub."""
    file_id = str(photo_file_id or "").strip()
    if not 1 <= len(file_id) <= 2048:
        raise BroadcastEditorError(ui_text('runtime.dd136e542658'))
    stage, _snapshot = ensure_broadcast_editor_stage(execution)

    def mutate(updated: dict[str, Any]) -> list[str]:
        current = updated.get("content") or {}
        current_text = (
            str(current.get("text") or "")
            if current.get("kind") == BROADCAST_KIND_MESSAGE
            else ""
        )
        updated["content"] = {
            "kind": BROADCAST_KIND_MESSAGE,
            "text": current_text,
            "photo_file_id": file_id,
        }
        dirty = set(updated.get("dirty_fields") or [])
        dirty.add("material")
        updated["dirty_fields"] = sorted(dirty)
        return ["material"]

    return _mutate_stage(execution, stage["stage_revision"], mutate)


def stage_broadcast_file(execution, *, file_id, expected_stage_revision, expected_generation,
                         message_text=None, image_receipt=None):
    """Attach a common owned file; stage CAS serializes claims with cleanup."""
    from database.db_files import get_file_record
    if file_id is not None:
        file = get_file_record(file_id)
        if not file or file['user_id'] != execution.require_actor() or file['media_type'] != 'photo':
            raise BroadcastEditorError('broadcast photo is unavailable')
    def mutate(stage):
        content = stage.get('content') or {}
        text = str(content.get('text') or '') if content.get('kind') == BROADCAST_KIND_MESSAGE else ''
        if message_text is not None:
            text = validate_broadcast_message(message_text, has_photo=bool(file_id))
            stage['style_rewrite_required'] = False
        stage['content'] = {'kind': BROADCAST_KIND_MESSAGE,
            'text': text,
            'photo_file_id': 'app-file:' + file_id if file_id else None}
        stage['dirty_fields'] = sorted(set(stage.get('dirty_fields') or []) | {'material'})
        return ['material']
    return _mutate_stage(execution, expected_stage_revision, mutate, expected_generation=expected_generation,
                         image_receipt=image_receipt)


def _stage_message(execution: ExecutionContext, expected: int, args: dict[str, Any]) -> dict[str, Any]:
    media_action = str(args.get("media_action") or "keep")
    if media_action not in {"keep", "remove"}:
        raise BroadcastEditorError(ui_text('runtime.8ea8edf4350c'))

    def mutate(stage: dict[str, Any]) -> list[str]:
        current = stage.get("content") or {}
        photo_file_id = (
            current.get("photo_file_id")
            if media_action == "keep" and current.get("kind") == BROADCAST_KIND_MESSAGE
            else None
        )
        text = validate_broadcast_message(
            args.get("message_text"),
            has_photo=bool(photo_file_id),
        )
        stage["content"] = {
            "kind": BROADCAST_KIND_MESSAGE,
            "text": text,
            "photo_file_id": photo_file_id,
        }
        dirty = set(stage.get("dirty_fields") or [])
        dirty.add("material")
        stage["dirty_fields"] = sorted(dirty)
        stage["style_rewrite_required"] = False
        return ["material"]

    return _mutate_stage(execution, expected, mutate, expected_generation=args.get('expected_generation'))


def _stage_poll(execution: ExecutionContext, expected: int, args: dict[str, Any]) -> dict[str, Any]:
    poll = validate_generated_poll(args.get("poll"))

    def mutate(stage: dict[str, Any]) -> list[str]:
        stage["content"] = poll
        dirty = set(stage.get("dirty_fields") or [])
        dirty.add("material")
        stage["dirty_fields"] = sorted(dirty)
        stage["style_rewrite_required"] = False
        return ["material"]

    return _mutate_stage(execution, expected, mutate, expected_generation=args.get('expected_generation'))


def _stage_style(execution: ExecutionContext, expected: int, args: dict[str, Any]) -> dict[str, Any]:
    scope = str(args.get("style_scope") or "")
    if scope not in {"default", "one_off"}:
        raise BroadcastEditorError(ui_text('runtime.cae5b8958bd9'))
    patch = validate_style_profile(args.get("style_patch"), partial=True)
    if not patch:
        raise BroadcastEditorError(ui_text('runtime.5bc71b4f0c85'))

    def mutate(stage: dict[str, Any]) -> list[str]:
        key = "default_style_patch" if scope == "default" else "one_off_style_override"
        stage[key] = {**stage.get(key, {}), **patch}
        dirty = set(stage.get("dirty_fields") or [])
        dirty.add("style" if scope == "default" else "style_override")
        stage["dirty_fields"] = sorted(dirty)
        if (stage.get("content") or {}).get("kind") == BROADCAST_KIND_MESSAGE:
            stage["style_rewrite_required"] = True
        return ["style"]

    return _mutate_stage(execution, expected, mutate, expected_generation=args.get('expected_generation'))


def _stage_audience(execution: ExecutionContext, expected: int, args: dict[str, Any]) -> dict[str, Any]:
    contract = normalize_audience_contract(args.get("audience"))

    def mutate(stage: dict[str, Any]) -> list[str]:
        stage["audience"] = contract
        dirty = set(stage.get("dirty_fields") or [])
        dirty.add("audience")
        stage["dirty_fields"] = sorted(dirty)
        return ["audience"]

    return _mutate_stage(execution, expected, mutate, expected_generation=args.get('expected_generation'))


def broadcast_stage_is_dirty(execution: ExecutionContext) -> bool:
    """Return whether an administrator has unapplied staged changes."""
    snapshot = get_broadcast_editor_snapshot(_editor_actor(execution))
    stage = _parse_stage(snapshot.get('stage')) or {}
    return bool(stage.get("dirty_fields"))


def discard_broadcast_editor_stage(execution: ExecutionContext) -> None:
    """Discard all unsaved editor changes and any pending confirmation."""
    actor_id = _editor_actor(execution)
    delete_broadcast_editor_stage(actor_id)
    delete_broadcast_confirmation(actor_id)


def save_broadcast_editor_stage(execution: ExecutionContext, *, expected_stage_revision=None, expected_generation=None) -> dict[str, Any]:
    """Atomically apply staged content and default style."""
    actor_id = _editor_actor(execution)
    stage, snapshot = ensure_broadcast_editor_stage(execution)
    if (expected_stage_revision is not None and stage['stage_revision'] != expected_stage_revision) or (expected_generation is not None and stage['generation'] != expected_generation):
        return _state_payload(execution, stage, snapshot, status='conflict')
    if stage["base_config_revision"] != _safe_int(snapshot.get("config_revision")):
        return _state_payload(execution, stage, snapshot, status="config_conflict")
    dirty_fields = set(stage.get("dirty_fields") or [])
    if not dirty_fields:
        return _state_payload(execution, stage, snapshot, status="saved")
    if stage.get("content") is not None or "material" in dirty_fields:
        try:
            _validate_stage_content(stage.get("content"))
        except (BroadcastEditorError, BroadcastValidationError) as error:
            return {"status": "error", "error": str(error)}
    if stage.get("style_rewrite_required"):
        return {
            "status": "error",
            "error": ui_text('runtime.731f92c16a7d'),
        }

    current_style = load_broadcast_style_profile(snapshot.get("style"))
    default_patch = dict(stage.get("default_style_patch") or {})
    raw_style = None
    if default_patch:
        current_style.update(default_patch)
        raw_style = _json_dumps(validate_style_profile(current_style))

    next_config_revision = stage["base_config_revision"] + 1
    saved_stage = copy.deepcopy(stage)
    saved_stage["stage_revision"] += 1
    saved_stage["base_config_revision"] = next_config_revision
    saved_stage["updated_at"] = int(time.time())
    saved_stage["dirty_fields"] = []
    saved_stage["default_style_patch"] = {}
    result = apply_broadcast_editor_stage(
        actor_id,
        expected_raw_stage=snapshot["stage"],
        expected_config_revision=stage["base_config_revision"],
        raw_content=_json_dumps(stage["content"]),
        raw_style=raw_style,
        raw_audience=_json_dumps(stage["audience"]),
        raw_saved_stage=_json_dumps(saved_stage),
    )
    if result.get("status") != "ok":
        return _conflict_payload(execution, str(result.get("status") or "conflict"))
    refreshed = get_broadcast_editor_snapshot(actor_id)
    save_broadcast_draft_snapshot(
        draft_id="working",
        content=stage["content"],
        style=_effective_style(saved_stage, refreshed),
        audience=stage["audience"],
        created_by_user_id=actor_id,
        status="ready",
    )
    return _state_payload(execution, saved_stage, refreshed, status="saved")


def broadcast_material_hash(content: dict[str, Any]) -> str:
    """Return a stable digest without exposing broadcast material in callbacks."""
    return hashlib.sha256(_json_dumps(content).encode("utf-8")).hexdigest()


def create_broadcast_confirmation(
    execution: ExecutionContext, *, expected_stage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a ten-minute one-time confirmation bound to current working state."""
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.marketing.broadcast")
    snapshot = get_broadcast_editor_snapshot(actor_id)
    content = _parse_content(snapshot.get("content"))
    _validate_stage_content(content)
    audience = _parse_audience(snapshot.get("audience"))
    if expected_stage is not None and (
        _safe_int(expected_stage.get("base_config_revision")) != _safe_int(snapshot.get("config_revision"))
        or broadcast_material_hash(expected_stage.get("content") or {}) != broadcast_material_hash(content or {})
        or normalize_audience_contract(expected_stage.get("audience")) != audience
    ):
        raise BroadcastEditorError(ui_text('runtime.a67a24759623'))
    recipient_ids = get_users_for_typed_broadcast(audience, execution=execution)
    recipient_count = len(recipient_ids)
    if recipient_count <= 0:
        raise BroadcastEditorError(
            ui_text('runtime.6285e94c6342')
        )
    now = int(time.time())
    confirmation = {
        "schema_version": 4,
        "token": secrets.token_urlsafe(18),
        "config_revision": _safe_int(snapshot.get("config_revision")),
        "material_hash": broadcast_material_hash(content or {}),
        "recipient_count": recipient_count,
        "audience_hash": broadcast_audience_state(
            recipient_count,
            audience,
        )["audience_hash"],
        "recipient_ids_hash": recipient_ids_hash(recipient_ids),
        "created_at": now,
        "expires_at": now + BROADCAST_CONFIRM_TTL_SECONDS,
    }
    set_broadcast_confirmation_raw(actor_id, _json_dumps(confirmation))
    return confirmation


def consume_valid_broadcast_confirmation(execution: ExecutionContext, token: str) -> Optional[dict[str, Any]]:
    """Validate all bound launch fields and consume the matching token once."""
    actor_id = execution.require_actor()
    require_permission(actor_id, "core.marketing.broadcast")
    raw = get_broadcast_confirmation_raw(actor_id)
    if not raw:
        return None
    try:
        confirmation = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        delete_broadcast_confirmation(actor_id)
        return None
    if (
        not isinstance(confirmation, dict)
        or confirmation.get("schema_version") != 4
        or confirmation.get("token") != token
    ):
        if isinstance(confirmation, dict) and confirmation.get("token") == token:
            delete_broadcast_confirmation(actor_id)
        return None
    if _safe_int(confirmation.get("expires_at")) <= int(time.time()):
        delete_broadcast_confirmation(actor_id)
        return None

    snapshot = get_broadcast_editor_snapshot(actor_id)
    content = _parse_content(snapshot.get("content"))
    recipient_ids = get_users_for_broadcast(execution=execution)
    current = {
        "config_revision": _safe_int(snapshot.get("config_revision")),
        "material_hash": broadcast_material_hash(content or {}),
        "recipient_count": len(recipient_ids),
        "audience_hash": broadcast_audience_state(
            len(recipient_ids),
            get_broadcast_audience_contract(),
        )["audience_hash"],
        "recipient_ids_hash": recipient_ids_hash(recipient_ids),
    }
    if current["recipient_count"] <= 0:
        delete_broadcast_confirmation(actor_id)
        return None
    if any(confirmation.get(key) != value for key, value in current.items()):
        delete_broadcast_confirmation(actor_id)
        return None
    consumed = pop_broadcast_confirmation_raw(actor_id, token)
    return confirmation if consumed else None
