"""Reference-only cancellation notices built from trusted persisted execution."""

from __future__ import annotations

import json
import uuid
from typing import Any, Mapping

from bot.application.context import ExecutionContext
from bot.services.domain_events import create_domain_event


def configuration_change_event(
    kind: str, record: Mapping[str, Any], current_revision_id: int
) -> dict[str, Any]:
    if kind == "form":
        identity_key, definition_key, revision_key = "form_session_id", "form_id", "form_revision_id"
        subject_type = "form_session"
        execution_record = json.loads(record["execution_json"])
    elif kind == "workflow":
        identity_key, definition_key, revision_key = "workflow_run_id", "workflow_id", "workflow_revision_id"
        subject_type = "workflow_run"
        execution_record = json.loads(record["actor_json"])["execution"]
    else:
        raise ValueError("unsupported configuration notice kind")
    execution = ExecutionContext.from_record(execution_record)
    identity = str(record["form_session_id"] if kind == "form" else record["run_id"])
    if execution.actor_id != record["actor_user_id"]:
        raise ValueError("configuration notice execution owner mismatch")
    event_type = f"{kind}.configuration_changed"
    idempotency = f"{event_type}:{identity}:{int(current_revision_id)}"
    return create_domain_event(
        event_type,
        source_type=kind,
        actor={"kind": "user" if execution.actor_id else "system", "user_id": execution.actor_id},
        chat=execution.event_metadata(),
        subject={"type": subject_type, "key": identity, identity_key: identity, "status": "canceled"},
        payload={
            identity_key: identity,
            definition_key: int(record[definition_key]),
            "previous_revision_id": int(record[revision_key]),
            "current_revision_id": int(current_revision_id),
            "reason": "configuration_changed",
        },
        correlation_id=execution.correlation_id,
        idempotency_key=idempotency,
        event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"gimnast:{idempotency}").hex,
    ).to_record()
