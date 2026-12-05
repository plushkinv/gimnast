"""Isolated-process smoke and supplied-test runner for extension candidates."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any


async def _smoke(extension_id: str, *, allow_live_requests: bool) -> dict[str, Any]:
    from bot.application.context import ExecutionContext
    from bot.extensions.registry import (
        dispatch_telegram_event,
        get_active_manifest,
        run_health_check,
    )

    manifest = get_active_manifest(extension_id)
    if manifest is None:
        raise RuntimeError("candidate manifest was not activated")
    telegram: dict[str, Any] = {}
    for event_type in sorted(manifest.telegram_subscriptions):
        results = await dispatch_telegram_event(
            event_type,
            {
                "event_type": event_type,
                "synthetic": True,
                "update_id": 1,
                "runtime_snapshot": {
                    "actor": {"kind": "system", "telegram_id": None},
                    "chat": {
                        "chat_id": None,
                        "chat_type": "unknown",
                        "thread_id": 0,
                        "managed_resource_id": None,
                    },
                    "permissions": [],
                    "correlation_id": "candidate-smoke",
                    "idempotency_key": f"candidate:{extension_id}:{event_type}",
                },
            },
            execution=ExecutionContext(
                actor_id=None, source="system", request_id=f"candidate:{extension_id}:{event_type}",
                correlation_id="candidate-smoke",
            ),
        )
        telegram[event_type] = results
        if any(not item.get("ok") for item in results):
            raise RuntimeError(f"synthetic Telegram event failed: {event_type}")
    health = await run_health_check(extension_id, allow_live_requests=allow_live_requests)
    if health.get("status") == "failed":
        raise RuntimeError("candidate healthcheck failed")
    return {"telegram": telegram, "health": health}


def run(
    candidate_root: Path,
    database_path: Path,
    extension_id: str,
    *,
    run_tests: bool,
    allow_live_requests: bool = False,
) -> dict[str, Any]:
    from bot.extensions.http import candidate_http_policy
    from bot.services import temp_files

    if not allow_live_requests:
        raise PermissionError("executing trusted candidate code requires explicit live-check authorization")

    # The runner also supports direct calls from core tests. Restore process
    # paths afterwards instead of leaking candidate policy to another check.
    from database import connection as db_connection

    previous_database = db_connection.DB_PATH
    previous_tmp = temp_files.TMP_ROOT
    db_connection.DB_PATH = database_path
    temp_files.TMP_ROOT = database_path.parent / "tmp"
    try:
        with candidate_http_policy(allow_live_requests=allow_live_requests):
            return _run_candidate(
                candidate_root, extension_id, run_tests=run_tests,
                allow_live_requests=allow_live_requests,
            )
    finally:
        temp_files.TMP_ROOT = previous_tmp
        db_connection.DB_PATH = previous_database


def _run_candidate(
    candidate_root: Path, extension_id: str, *, run_tests: bool, allow_live_requests: bool,
) -> dict[str, Any]:
    from database import connection as db_connection
    from database.migrations import run_migrations

    schema_version = run_migrations()
    from bot.extensions.manifest import load_extension_source

    entries = [
        item
        for item in candidate_root.iterdir()
        if not item.name.startswith(("_", "."))
        and ((item.is_file() and item.suffix == ".py") or item.is_dir())
    ]
    sources = [load_extension_source(item) for item in entries]
    matching = [
        item for item in sources if item.manifest.extension_id == extension_id
    ]
    if len(matching) != 1:
        raise RuntimeError("isolated candidate root must contain the target extension")
    source = matching[0]
    from bot.utils.custom_extensions import load_custom_extensions
    from database.requests import get_extension_installation, set_extension_installation_status

    if get_extension_installation(extension_id) is not None:
        # Only the copied target is enabled for its mandatory checks.
        set_extension_installation_status(extension_id, "enabled", restart_required=False)

    loaded = load_custom_extensions(candidate_root, enabled=True)
    if source.manifest.extension_id not in loaded.loaded or loaded.failed:
        raise RuntimeError(
            "candidate loader failed: "
            + json.dumps(loaded.failed, ensure_ascii=False, sort_keys=True)
        )
    with db_connection.get_db() as conn:
        row = conn.execute(
            "SELECT version FROM extension_schema_versions WHERE extension_id = ?",
            (source.manifest.extension_id,),
        ).fetchone()
        extension_schema_version = int(row["version"]) if row else 0
    if extension_schema_version != source.manifest.schema_version:
        raise RuntimeError(
            "candidate extension schema version does not match its manifest"
        )
    smoke = asyncio.run(_smoke(
        source.manifest.extension_id, allow_live_requests=allow_live_requests,
    ))
    tests: dict[str, Any] = {"status": "not_supplied", "exit_code": None}
    tests_path = source.path / "tests" if source.path.is_dir() else None
    if run_tests and tests_path is not None and tests_path.is_dir():
        # Candidate tests must not inherit unrelated globally installed pytest
        # plugins. They run inside a dedicated process and explicitly load no
        # third-party plugins unless the candidate requests them itself.
        os.environ.setdefault("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
        try:
            import pytest
        except ImportError as exc:
            raise RuntimeError("pytest is required for supplied extension tests") from exc
        exit_code = int(
            pytest.main(
                [
                    str(tests_path),
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "--disable-warnings",
                ]
            )
        )
        tests = {"status": "passed" if exit_code == 0 else "failed", "exit_code": exit_code}
        if exit_code != 0:
            raise RuntimeError(f"supplied extension tests failed with exit code {exit_code}")
    from bot.extensions.application_contract import describe_application
    return {
        "ok": True,
        "extension_id": source.manifest.extension_id,
        "version": source.manifest.version,
        "fingerprint": source.fingerprint,
        "core_schema_version": schema_version,
        "extension_schema_version": extension_schema_version,
        "loader": {
            "loaded": list(loaded.loaded),
            "failed": dict(loaded.failed),
        },
        "smoke": smoke,
        "tests": tests,
        "application": describe_application(source.manifest.extension_id),
    }


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate one gimnast extension candidate")
    parser.add_argument("--candidate-root", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--extension-id", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--allow-live-requests", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _arguments()
    result_path = Path(args.result).resolve()
    try:
        result = run(
            Path(args.candidate_root).resolve(),
            Path(args.database).resolve(),
            str(args.extension_id),
            run_tests=not bool(args.skip_tests),
            allow_live_requests=bool(args.allow_live_requests),
        )
    except Exception as exc:
        result = {
            "ok": False,
            "error_code": "candidate_runtime_failed",
            "error_detail": type(exc).__name__,
            "message": "candidate runtime failed safely",
        }
    result_path.write_text(
        json.dumps(result, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
