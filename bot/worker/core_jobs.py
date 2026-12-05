"""Small replay-safe core jobs supplied by the stage-6 worker."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from bot.services.temp_files import (
    cleanup_expired_temp_files,
    temp_relative_path,
    write_temp_text,
)
from bot.worker.registry import register_core_job_handler
from database.requests import get_setting


def _unknown(payload: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = set(payload) - allowed
    if unknown:
        raise ValueError(f"unknown core job payload fields: {sorted(unknown)}")


def _cleanup_payload(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    _unknown(payload, {"retention_days"})
    value = payload.get("retention_days")
    if value is None:
        value = int(get_setting("tmp_retention_days", "7") or 7)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 365:
        raise ValueError("temporary retention must be between 1 and 365 days")
    return {"retention_days": int(value)}


async def _run_cleanup(context: Any) -> Mapping[str, Any]:
    await context.progress(5, "Scanning temporary artifacts")
    counts = await asyncio.to_thread(
        cleanup_expired_temp_files,
        retention_days=int(context.payload["retention_days"]),
    )
    await context.progress(100, "Temporary artifact cleanup completed")
    from database.requests import cleanup_file_records, expire_coupon_deliveries
    attachments = await asyncio.to_thread(cleanup_file_records)
    coupons = await asyncio.to_thread(expire_coupon_deliveries)
    return {"cleanup": counts, "unbound_attachments_removed": attachments, "coupons_expired": coupons}


def _text_file_payload(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    _unknown(payload, {"text", "prefix", "suffix"})
    text = str(payload.get("text") or "")
    if not text or len(text.encode("utf-8")) > 65_536:
        raise ValueError("generated text must contain 1..65536 UTF-8 bytes")
    prefix = str(payload.get("prefix") or "report")
    suffix = str(payload.get("suffix") or ".txt")
    return {"text": text, "prefix": prefix, "suffix": suffix}


async def _generate_text_file(context: Any) -> Mapping[str, Any]:
    await context.progress(10, "Generating text artifact")
    path = await asyncio.to_thread(
        write_temp_text,
        "core",
        context.payload["text"],
        prefix=context.payload["prefix"],
        suffix=context.payload["suffix"],
    )
    await context.progress(100, "Text artifact generated")
    return {
        "relative_path": temp_relative_path(path),
        "file_name": path.name,
        "media_type": "document",
    }


def register_core_jobs() -> None:
    from bot.application.interaction_delivery import prompt_payload, run_initial_prompt
    from bot.extensions.delivery import delivery_payload, run_user_delivery

    register_core_job_handler(
        "core.extension_delivery", run_user_delivery, payload_validator=delivery_payload,
        owner_id="core.extension_delivery", replay_safe=True,
        default_timeout_seconds=300, default_max_attempts=5, concurrency_limit=4, replace=True,
    )

    register_core_job_handler(
        "core.interaction_prompt", run_initial_prompt, payload_validator=prompt_payload,
        owner_id="core.interactions", replay_safe=True,
        default_timeout_seconds=45, default_max_attempts=3, concurrency_limit=4,
        replace=True,
    )
    register_core_job_handler(
        "core.temp_cleanup",
        _run_cleanup,
        payload_validator=_cleanup_payload,
        replay_safe=True,
        default_timeout_seconds=600,
        default_max_attempts=3,
        concurrency_limit=1,
        replace=True,
    )
    register_core_job_handler(
        "core.generate_text_file",
        _generate_text_file,
        payload_validator=_text_file_payload,
        replay_safe=True,
        default_timeout_seconds=120,
        default_max_attempts=3,
        concurrency_limit=4,
        replace=True,
    )


__all__ = ["register_core_jobs"]
