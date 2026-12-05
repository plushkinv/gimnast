"""Before-render enrichment for generic page placeholders."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from bot.extensions.runtime_context import current_execution

from bot.utils.page_dynamic_data import (
    build_user_profile_context_values,
)
from bot.utils.page_templates import OWNED_DATA_ROOTS, template_data_paths


_PLACEHOLDER_RE = re.compile(r"%[^%\s]+%")
_PROFILE_NAMES = {
    "%user_name%",
    "%user_display_name%",
    "%user_username%",
    "%user_registered_at%",
    "%user_telegram_id%",
}

_PROFILE_CONTEXT_KEYS = {
    "%user_name%": ("user_display_name", "user_name"),
    "%user_display_name%": ("user_display_name", "user_name"),
    "%user_username%": ("user_username", "username"),
    "%user_registered_at%": ("user_registered_at",),
    "%user_telegram_id%": ("user_telegram_id", "telegram_id"),
}


def _placeholder_names(page_data: Mapping[str, Any]) -> set[str]:
    sources = [page_data.get("text")]
    for button in page_data.get("buttons") or []:
        if isinstance(button, Mapping):
            sources.extend((button.get("label"), button.get("action_value")))
    return {
        match.group(0).casefold()
        for source in sources
        if isinstance(source, str)
        for match in _PLACEHOLDER_RE.finditer(source)
    }


def _owned_data_paths(page_data: Mapping[str, Any]) -> set[str]:
    paths: set[str] = set()

    def inspect_value(value: Any) -> None:
        if isinstance(value, str):
            paths.update(template_data_paths(value))
            if value.startswith("$data."):
                paths.add(value[1:])
        elif isinstance(value, Mapping):
            for nested in value.values():
                inspect_value(nested)
        elif isinstance(value, (list, tuple)):
            for nested in value:
                inspect_value(nested)

    inspect_value(page_data.get("text"))
    for button in page_data.get("buttons") or ():
        if isinstance(button, Mapping):
            inspect_value(button)
            paths.update(str(button[key]) for key in ("repeat", "when", "unless") if key in button)
    return {
        path.removeprefix("data.") for path in paths
        if path.removeprefix("data.").split(".", 1)[0] in OWNED_DATA_ROOTS
    }


def _enrich_owned_data(enriched: dict[str, Any], paths: set[str], execution: Any) -> None:
    """Resolve only declared fields; display JSON cannot choose another identity."""
    from bot.application.forms import read_form_answers
    from bot.utils.datetime_format import format_datetime_for_display

    data = dict(enriched.get("data") or {})
    roots = {path.split(".", 1)[0] for path in paths}
    data.update({root: {} for root in roots})
    enriched["data"] = data
    if execution is None:
        return
    if "actor" in roots and execution.actor_id is not None:
        profile = build_user_profile_context_values(
            actor_id=execution.actor_id, timezone_name=execution.timezone,
        ).get("data", {}).get("profile", {})
        data["actor"] = {**profile, "locale": execution.locale, "timezone": execution.timezone}
    if "chat" in roots:
        metadata = execution.source_metadata
        data["chat"] = {key: metadata.get(key) for key in ("chat_id", "thread_id")}
        data["chat"]["resource_id"] = execution.resource_id
    if execution.actor_id is None:
        return
    fields = {path.split(".")[1] for path in paths if path.startswith("form_answer.")}
    if not fields:
        return
    if enriched.get("form_session_id"):
        selector = {"form_session_id": enriched["form_session_id"]}
    elif enriched.get("workflow_run_id") and enriched.get("form_step_key"):
        selector = {"workflow_run_id": enriched["workflow_run_id"], "workflow_step_key": enriched["form_step_key"]}
    else:
        return
    try:
        answers = read_form_answers(sorted(fields), execution=execution, **selector)
    except PermissionError:
        answers = {}
    data["form_answer"] = {
        key: format_datetime_for_display(answer.value, timezone_name=execution.timezone, fallback="")
        if answer.answer_kind == "datetime" else answer.value
        for key, answer in answers.items()
    }


def enrich_page_placeholder_context_sync(
    page_key: str,
    page_data: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    text_replacements: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(page_data, Mapping):
        raise ValueError("page_data must be a mapping")
    if context is not None and not isinstance(context, Mapping):
        raise ValueError("context must be a mapping or None")
    if text_replacements is not None and not isinstance(text_replacements, Mapping):
        raise ValueError("text_replacements must be a mapping or None")
    enriched = dict(context or {})
    owned_paths = _owned_data_paths(page_data)
    if owned_paths:
        _enrich_owned_data(enriched, owned_paths, current_execution())
    placeholders = _placeholder_names(page_data)
    explicit = {
        str(key).casefold() for key in (text_replacements or {}) if isinstance(key, str)
    }
    missing_profile = {
        name
        for name in (_PROFILE_NAMES & placeholders) - explicit
        if not any(enriched.get(key) is not None for key in _PROFILE_CONTEXT_KEYS[name])
    }
    if missing_profile:
        execution = current_execution()
        if execution is None or execution.actor_id is None:
            return enriched
        for key, value in build_user_profile_context_values(
            actor_id=execution.actor_id,
            timezone_name=execution.timezone,
        ).items():
            enriched.setdefault(key, value)
    return enriched


async def enrich_page_placeholder_context(
    page_key: str,
    page_data: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    text_replacements: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return enrich_page_placeholder_context_sync(
        page_key, page_data, context, text_replacements
    )


__all__ = ["enrich_page_placeholder_context", "enrich_page_placeholder_context_sync"]
