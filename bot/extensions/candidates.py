"""Validation, activation, health acceptance, and rollback for extensions."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from bot.application import python_environment
from bot.utils.custom_extensions import validate_custom_extension_candidate
from database import connection as db_connection
from database.db_backup import backup_bot_database_to
from database.requests import (
    get_extension_installation,
    list_extension_installations,
    set_extension_installation_status,
    upsert_extension_installation,
)

from .manifest import (
    ExtensionSource,
    load_extension_source,
    version_satisfies,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CUSTOM_EXTENSIONS_DIR = PROJECT_ROOT / "custom_extensions"
CANDIDATES_DIR = CUSTOM_EXTENSIONS_DIR / ".candidates"
SNAPSHOT_ROOT = PROJECT_ROOT / "backup" / "extension_candidates"
OPERATION_LOCK = SNAPSHOT_ROOT / ".operation.lock"
SNAPSHOT_DATABASE = "gimnast.db"
SNAPSHOT_MANIFEST = "manifest.json"
MAX_SNAPSHOTS_PER_EXTENSION = 3
_SNAPSHOT_RE = re.compile(
    r"^[0-9]{8}T[0-9]{12}Z_"
    r"(?P<extension_id>[a-z][a-z0-9_]{0,47})_[0-9a-f]{8}$"
)


@dataclass(frozen=True)
class ExtensionCandidateReport:
    ok: bool
    extension_id: str
    version: str
    fingerprint: str
    source_kind: str
    checks: Mapping[str, Any]
    error_code: str = ""
    error_detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_extension_candidate(
    candidate_path: str | Path,
    *,
    run_tests: bool = True,
    timeout_seconds: int = 180,
    allow_live_requests: bool = False,
) -> ExtensionCandidateReport:
    """Run the mandatory candidate pipeline without touching the live DB."""
    if type(allow_live_requests) is not bool:
        raise TypeError("allow_live_requests must be bool")
    path = Path(candidate_path).resolve()
    checks: dict[str, Any] = {"live_requests_authorized": allow_live_requests}
    source: ExtensionSource | None = None
    try:
        source = load_extension_source(path)
        static = validate_custom_extension_candidate(path)
        checks["manifest_and_source"] = static
        if not static.get("ok"):
            raise ValueError(str(static.get("error") or "candidate source is invalid"))
        checks["dependencies"] = _check_extension_dependencies(source)
        checks["system_capabilities"] = _check_system_capabilities(source)
        if not allow_live_requests:
            return ExtensionCandidateReport(
                False, source.manifest.extension_id, source.manifest.version,
                source.fingerprint, source.kind, checks,
                error_code="candidate_execution_not_authorized",
                error_detail="Static checks completed; executing trusted candidate code requires explicit live-check authorization",
            )

        checks["python_dependencies"] = _check_python_dependencies(source)
        checks['runtime_fingerprint'] = hashlib.sha256(json.dumps({
            'source': source.fingerprint, 'python': checks['python_dependencies']['environment']['fingerprint'],
        }, sort_keys=True).encode()).hexdigest()
        SNAPSHOT_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f".validate-{source.manifest.extension_id}-",
            dir=SNAPSHOT_ROOT,
        ) as raw_temp:
            temp = Path(raw_temp).resolve()
            _ensure_inside(temp, SNAPSHOT_ROOT)
            isolated_root = temp / "custom_extensions"
            isolated_root.mkdir()
            isolated_source = isolated_root / source.path.name
            _copy_candidate_source(source, isolated_source)
            if source.kind == "file":
                sidecar = source.path.with_suffix(".manifest.json")
                if sidecar.is_file():
                    shutil.copy2(sidecar, isolated_root / sidecar.name)
            for dependency_source in _active_dependency_sources(source):
                dependency_target = isolated_root / dependency_source.path.name
                _copy_source(dependency_source.path, dependency_target)
                if dependency_source.kind == "file":
                    sidecar = dependency_source.path.with_suffix(".manifest.json")
                    if sidecar.is_file():
                        shutil.copy2(sidecar, isolated_root / sidecar.name)
            candidate_database = temp / "candidate.db"
            live_database = Path(db_connection.DB_PATH).resolve()
            if live_database.is_file():
                backup_bot_database_to(
                    candidate_database,
                    backup_root=SNAPSHOT_ROOT,
                )
            else:
                sqlite3.connect(candidate_database).close()
            result_path = temp / "result.json"
            args = [
                python_environment.selected_python(PROJECT_ROOT, checks["python_dependencies"]["environment"]),
                "-m",
                "bot.extensions.candidate_runner",
                "--candidate-root",
                str(isolated_root),
                "--database",
                str(candidate_database),
                "--extension-id",
                source.manifest.extension_id,
                "--result",
                str(result_path),
            ]
            if not run_tests:
                args.append("--skip-tests")
            if allow_live_requests:
                args.append("--allow-live-requests")
            environment = dict(os.environ)
            environment["PYTHONPATH"] = str(PROJECT_ROOT)
            completed = subprocess.run(
                args,
                cwd=PROJECT_ROOT,
                env=environment,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=max(10, min(int(timeout_seconds), 600)),
            )
            if not result_path.is_file():
                raise RuntimeError(
                    f"candidate runner did not produce a result (exit {completed.returncode})"
                )
            runtime = json.loads(result_path.read_text(encoding="utf-8"))
            checks["isolated_runtime"] = runtime
            if completed.returncode != 0 or not runtime.get("ok"):
                raise RuntimeError(
                    str(runtime.get("message") or runtime.get("error_detail") or "candidate runtime failed")
                )
            checks["database"] = _check_database(candidate_database)
        return ExtensionCandidateReport(
            True,
            source.manifest.extension_id,
            source.manifest.version,
            source.fingerprint,
            source.kind,
            checks,
        )
    except subprocess.TimeoutExpired:
        code = "candidate_timeout"
        detail = "candidate validation timed out"
    except Exception as exc:
        code = "candidate_validation_failed"
        detail = str(exc).strip() or type(exc).__name__
    return ExtensionCandidateReport(
        False,
        source.manifest.extension_id if source else "",
        source.manifest.version if source else "",
        source.fingerprint if source else "",
        source.kind if source else "",
        checks,
        code,
        detail[:1200],
    )


def install_extension_candidate(
    candidate_path: str | Path, *, run_tests: bool = True, allow_live_requests: bool = False,
) -> dict[str, Any]:
    """Schedule one candidate through the detached maintenance service."""
    from bot.services.customization_maintenance import schedule_customization_maintenance
    path = _candidate_path(candidate_path)
    if type(run_tests) is not bool or type(allow_live_requests) is not bool:
        raise TypeError("candidate validation flags must be bool")
    source = load_extension_source(path)
    return schedule_customization_maintenance("candidate", {
        "candidate_path": str(path), "run_tests": run_tests, "allow_live_requests": allow_live_requests,
        "expected_fingerprint": source.fingerprint,
    })


def _install_extension_candidate_offline(
    candidate_path: str | Path,
    *,
    run_tests: bool = True,
    allow_live_requests: bool = False,
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Validate, back up, and atomically stage a candidate for restart."""
    path = _candidate_path(candidate_path)
    if expected_fingerprint and load_extension_source(path).fingerprint != expected_fingerprint:
        raise ValueError("candidate changed after maintenance was scheduled")
    report = validate_extension_candidate(
        path, run_tests=run_tests, allow_live_requests=allow_live_requests,
    )
    if not report.ok:
        return {"ok": False, "report": report.to_dict()}
    if expected_fingerprint and report.fingerprint != expected_fingerprint:
        return {"ok": False, "error_code": "candidate_changed_after_scheduling", "report": report.to_dict()}
    return _stage_validated_candidate(path, report, allow_live_requests=allow_live_requests)


def _stage_validated_candidate(path, report: ExtensionCandidateReport, *, allow_live_requests: bool):
    """Activate a previously checked immutable input during stopped maintenance."""
    if not report.ok:
        raise ValueError('candidate validation is not successful')
    with extension_operation_lock():
        _require_no_pending_activation()
        source = load_extension_source(path)
        if (
            source.manifest.extension_id != report.extension_id
            or source.manifest.version != report.version
            or source.kind != report.source_kind
            or source.fingerprint != report.fingerprint
        ):
            return {
                "ok": False,
                "error_code": "candidate_changed_after_validation",
                "report": report.to_dict(),
            }
        _check_extension_dependencies(source)
        if _environment_requirements(source) != report.checks['python_dependencies']['requirements']:
            return {'ok': False, 'error_code': 'dependency_set_changed_after_validation'}
        python_environment.verify_environment(PROJECT_ROOT, report.checks['python_dependencies']['environment'])
        snapshot_id = _create_snapshot(
            source.manifest.extension_id, source, allow_live_requests=allow_live_requests,
            candidate_environment=report.checks['python_dependencies']['environment'],
        )
        try:
            _promote_source(source)
            promoted = _load_active_extension_source(
                source.manifest.extension_id
            )
            if promoted.fingerprint != report.fingerprint:
                raise RuntimeError(
                    "extension candidate changed while it was being promoted"
                )
            python_environment.activate_environment(PROJECT_ROOT, report.checks["python_dependencies"]["environment"])
            previous = get_extension_installation(source.manifest.extension_id)
            upsert_extension_installation(
                source.manifest.extension_id,
                display_name=source.manifest.display_name,
                version=source.manifest.version,
                source_kind=source.kind,
                entry_point=source.manifest.entry,
                manifest=source.manifest.to_dict(),
                status="pending",
                active_fingerprint=source.fingerprint,
                candidate_fingerprint=source.fingerprint,
                rollback_snapshot=snapshot_id,
                schema_version=source.manifest.schema_version,
                health_status="unknown",
                restart_required=True,
            )
        except Exception:
            _restore_snapshot(
                source.manifest.extension_id,
                snapshot_id,
                restore_database=False,
            )
            _cleanup_snapshots(source.manifest.extension_id)
            raise
        _cleanup_snapshots(source.manifest.extension_id)
    return {
        "ok": True,
        "extension_id": source.manifest.extension_id,
        "version": source.manifest.version,
        "fingerprint": source.fingerprint,
        "snapshot_id": snapshot_id,
        "restart_required": True,
        "operation": "update" if previous else "install",
        "report": report.to_dict(),
    }


update_extension_candidate = install_extension_candidate


async def accept_or_rollback_pending_extensions(
    load_result: Any,
) -> dict[str, Any]:
    """Accept healthy startup candidates or restore their code and database."""
    try:
        lock = await _acquire_extension_operation_lock()
    except TimeoutError:
        pending = [
            str(item["extension_id"])
            for item in list_extension_installations()
            if item.get("status") == "pending"
        ]
        return {
            "accepted": [],
            "rolled_back": [],
            "externally_changed": [],
            "errors": {key: "lifecycle_busy" for key in pending or ["startup"]},
            "loader_failures": dict(getattr(load_result, "failed", {}) or {}),
            "reload_required": False,
        }
    try:
        return await _accept_or_rollback_pending_extensions_locked(load_result)
    finally:
        lock.__exit__(None, None, None)


async def initialize_extensions_on_startup() -> tuple[Any, dict[str, Any]]:
    """Initialize schema and extensions before either runtime starts writing."""
    from bot.utils.custom_extensions import (
        load_custom_extensions,
        reset_custom_extensions_runtime,
    )
    from database.migrations import run_migrations

    # The loader writes lifecycle and extension schema state. Taking the shared
    # lifecycle lock only after loading would let those writes race a full-DB
    # rollback performed by the other starting process.
    lock = await _acquire_extension_operation_lock()
    try:
        run_migrations()
        activation: dict[str, Any] | None = None
        restored_snapshots: set[tuple[str, str]] = set()
        reloaded_without_rollback = False
        while True:
            blocked = [
                str(item["extension_id"])
                for item in list_extension_installations()
                if item.get("status") == "rollback_required"
            ]
            if blocked:
                raise RuntimeError(
                    "Pending extension activation could not be recovered safely: "
                    + ", ".join(sorted(blocked))
                )
            load_result = load_custom_extensions()
            current = await _accept_or_rollback_pending_extensions_locked(
                load_result, restored_snapshots=restored_snapshots
            )
            if current["errors"]:
                raise RuntimeError(
                    "Pending extension activation could not be recovered safely: "
                    + ", ".join(sorted(current["errors"]))
                )
            if activation is None:
                activation = current
            else:
                for key in ("accepted", "rolled_back", "externally_changed"):
                    activation[key].extend(
                        item for item in current[key] if item not in activation[key]
                    )
                activation["loader_failures"].update(current["loader_failures"])
            if not current["reload_required"]:
                from bot.services.customization_maintenance import verify_customization_startup
                verify_customization_startup(load_result, project_root=PROJECT_ROOT)
                return load_result, activation
            activation["reload_required"] = True
            if not current["rolled_back"] and reloaded_without_rollback:
                raise RuntimeError("Extension source remained inconsistent after reload")
            reloaded_without_rollback = not current["rolled_back"]
            reset_custom_extensions_runtime()
            python_environment.require_current_runtime(PROJECT_ROOT)
            run_migrations()
    finally:
        lock.__exit__(None, None, None)


def _changed_loaded_extensions(load_result: Any) -> list[str]:
    """Detect a lifecycle transition that finished before the pending query."""
    from bot.extensions.registry import get_active_source

    changed: list[str] = []
    for extension_id in getattr(load_result, "loaded", ()) or ():
        source = get_active_source(extension_id)
        installation = get_extension_installation(extension_id)
        if source is None or installation is None:
            changed.append(extension_id)
            continue
        if (
            installation.get("status") not in {"enabled", "pending"}
            or installation.get("active_fingerprint") != source.fingerprint
        ):
            changed.append(extension_id)
            continue
        try:
            current_source = _load_active_extension_source(extension_id)
        except (OSError, RuntimeError, ValueError):
            changed.append(extension_id)
            continue
        if current_source.fingerprint != source.fingerprint:
            changed.append(extension_id)
    return changed


async def _accept_or_rollback_pending_extensions_locked(
    load_result: Any,
    *,
    restored_snapshots: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Resolve candidates while the caller holds the lifecycle lock."""
    from bot.extensions.registry import run_health_check

    loaded = set(getattr(load_result, "loaded", ()) or ())
    failures = dict(getattr(load_result, "failed", {}) or {})
    accepted: list[str] = []
    rolled_back: list[str] = []
    externally_changed = _changed_loaded_extensions(load_result)
    errors: dict[str, str] = {}
    for installation in list_extension_installations():
        if installation.get("status") != "pending":
            continue
        extension_id = str(installation["extension_id"])
        if extension_id in externally_changed:
            # This process cannot judge a newly promoted candidate using an
            # earlier source's in-memory health check. Reload it first.
            continue
        try:
            current = get_extension_installation(extension_id)
            if current is None or current.get("status") != "pending":
                # A changed record cannot be accepted using cached registrations.
                externally_changed.append(extension_id)
                continue
            snapshot_id = str(current.get("rollback_snapshot") or "")
            snapshot_manifest = _read_snapshot_manifest(extension_id, snapshot_id)
            previous = snapshot_manifest.get("previous_installation") or {}
            remains_disabled = previous.get("status") == "disabled"
            checked_fingerprint = str(snapshot_manifest.get("candidate_fingerprint") or "")
            candidate_matches = not checked_fingerprint or (
                checked_fingerprint == current.get("candidate_fingerprint")
            )
            expected_environment = snapshot_manifest.get('candidate_environment')
            if expected_environment is not None:
                candidate_matches = candidate_matches and python_environment.active_environment(PROJECT_ROOT) == expected_environment
                python_environment.verify_environment(PROJECT_ROOT, expected_environment)
            health = (
                await run_health_check(
                    extension_id,
                    allow_live_requests=snapshot_manifest.get("live_requests_authorized") is True,
                )
                if extension_id in loaded and candidate_matches
                else {
                    "status": "failed",
                    "detail": "loader did not activate the validated candidate",
                }
            )
            if (
                extension_id in loaded
                and health.get("status") in {"healthy", "degraded"}
            ):
                set_extension_installation_status(
                    extension_id,
                    "disabled" if remains_disabled else "enabled",
                    health_status=str(health["status"]),
                    restart_required=False,
                    candidate_fingerprint="",
                )
                accepted.append(extension_id)
                if remains_disabled:
                    # Reload before either runtime can dispatch this package.
                    externally_changed.append(extension_id)
                continue
            snapshot_key = (extension_id, snapshot_id)
            if restored_snapshots is not None and snapshot_key in restored_snapshots:
                raise RuntimeError("Extension rollback repeated the same snapshot")
            _rollback_extension_locked(
                extension_id,
                snapshot_id=snapshot_id,
                reason="candidate_startup_failed",
                installation=current,
            )
            rolled_back.append(extension_id)
            if restored_snapshots is not None:
                restored_snapshots.add(snapshot_key)
            # The full database snapshot may also change other installations.
            # No remaining health result is trustworthy until the caller reloads
            # sources and reads a new lifecycle batch.
            break
        except Exception as exc:
            errors[extension_id] = type(exc).__name__
            set_extension_installation_status(
                extension_id,
                "rollback_required",
                health_status="failed",
                error_code="automatic_rollback_failed",
                error_detail=type(exc).__name__,
                restart_required=True,
            )
            break
    return {
        "accepted": accepted,
        "rolled_back": rolled_back,
        "externally_changed": externally_changed,
        "errors": errors,
        "loader_failures": failures,
        "reload_required": bool(rolled_back or externally_changed),
    }


def rollback_extension(
    extension_id: str, *, snapshot_id: str | None = None, reason: str = "manual_rollback",
) -> dict[str, Any]:
    """Schedule recovery of an unfinished activation without touching live state."""
    from bot.services.customization_maintenance import schedule_customization_maintenance
    _require_pending_rollback(extension_id, snapshot_id)
    return schedule_customization_maintenance("rollback_pending", {
        "extension_id": extension_id, "snapshot_id": snapshot_id, "reason": reason,
    })


def _require_pending_rollback(extension_id: str, snapshot_id: str | None) -> None:
    installation = get_extension_installation(extension_id)
    if not installation or installation.get("status") not in {"pending", "rollback_required"}:
        raise ValueError("Only unfinished activations can restore a full-database extension snapshot")
    if snapshot_id and snapshot_id != installation.get("rollback_snapshot"):
        raise ValueError("unfinished activation must restore its own snapshot")


def _rollback_extension_offline(
    extension_id: str,
    *,
    snapshot_id: str | None = None,
    reason: str = "manual_rollback",
) -> dict[str, Any]:
    """Restore one verified extension+database snapshot."""
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(extension_id)
    with extension_operation_lock():
        installation = get_extension_installation(ext_id)
        _require_no_pending_activation(rollback_extension_id=ext_id)
        _require_pending_rollback(ext_id, snapshot_id)
        target_snapshot = str(
            snapshot_id or (installation or {}).get("rollback_snapshot") or ""
        )
        if (
            installation and installation.get("status") in {"pending", "rollback_required"}
            and target_snapshot != installation.get("rollback_snapshot")
        ):
            raise ValueError("unfinished activation must restore its own snapshot")
        manifest = _rollback_extension_locked(
            ext_id,
            snapshot_id=target_snapshot,
            reason=reason,
            installation=installation,
        )
    return {
        "ok": True,
        "extension_id": ext_id,
        "snapshot_id": target_snapshot,
        "restart_required": True,
        "snapshot": manifest,
    }


def _rollback_extension_locked(
    extension_id: str,
    *,
    snapshot_id: str,
    reason: str,
    installation: Mapping[str, Any] | None,
) -> dict[str, Any]:
    manifest = _restore_snapshot(
        extension_id,
        snapshot_id,
        restore_database=True,
    )
    from database.migrations import run_migrations

    run_migrations()
    restored = get_extension_installation(extension_id)
    if restored:
        set_extension_installation_status(
            extension_id,
            str(restored.get("status") or "enabled"),
            health_status="healthy",
            error_code=reason,
            error_detail="Candidate was rolled back to the verified snapshot.",
            restart_required=True,
        )
    elif installation:
        upsert_extension_installation(
            extension_id,
            display_name=str(installation["display_name"]),
            version=str(installation["version"]),
            source_kind=str(installation["source_kind"]),
            entry_point=str(installation["entry_point"]),
            manifest=installation.get("manifest") or {},
            status="failed",
            candidate_fingerprint=str(
                installation.get("candidate_fingerprint") or ""
            ),
            schema_version=int(installation.get("schema_version") or 0),
            health_status="failed",
            last_error_code=reason,
            last_error_detail="Candidate had no previous installed version.",
            restart_required=True,
        )
    return manifest


async def _acquire_extension_operation_lock(
    *,
    timeout_seconds: float = 30.0,
) -> Any:
    deadline = time.monotonic() + max(float(timeout_seconds), 0.1)
    while True:
        lock = extension_operation_lock()
        try:
            lock.__enter__()
        except RuntimeError as exc:
            if "another extension lifecycle operation" not in str(exc):
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    "extension lifecycle operation remained busy"
                ) from exc
            await asyncio.sleep(0.1)
            continue
        return lock


def _require_no_pending_activation(*, rollback_extension_id: str | None = None) -> None:
    unfinished = [
        str(item["extension_id"])
        for item in list_extension_installations()
        if item.get("status") in {"pending", "rollback_required"}
    ]
    if unfinished and unfinished != [rollback_extension_id]:
        raise RuntimeError(
            "extension activation must finish before another lifecycle change: "
            + ", ".join(sorted(unfinished))
        )


def enable_extension(extension_id: str) -> dict[str, Any]:
    from bot.services.customization_maintenance import schedule_customization_maintenance
    return schedule_customization_maintenance("enable", {"extension_id": extension_id})


def _enable_extension_offline(extension_id: str) -> dict[str, Any]:
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(extension_id)
    with extension_operation_lock():
        _require_no_pending_activation()
        source = _load_active_extension_source(ext_id)
        _check_extension_dependencies(source)
        environment = _check_python_dependencies(source)['environment']
        python_environment.activate_environment(PROJECT_ROOT, environment)
        state = set_extension_installation_status(
            ext_id,
            "enabled",
            health_status="unknown",
            restart_required=True,
        )
        if state is None:
            raise KeyError("extension installation is unavailable")
    return state


def disable_extension(extension_id: str) -> dict[str, Any]:
    from bot.services.customization_maintenance import schedule_customization_maintenance
    return schedule_customization_maintenance("disable", {"extension_id": extension_id})


def _disable_extension_offline(extension_id: str) -> dict[str, Any]:
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(extension_id)
    with extension_operation_lock():
        _require_no_pending_activation()
        _require_no_enabled_dependents(ext_id, operation="disable")
        state = set_extension_installation_status(
            ext_id,
            "disabled",
            health_status="unknown",
            restart_required=True,
        )
        if state is None:
            raise KeyError("extension installation is unavailable")
    return state


def uninstall_extension(extension_id: str) -> dict[str, Any]:
    from bot.services.customization_maintenance import schedule_customization_maintenance
    return schedule_customization_maintenance("uninstall", {"extension_id": extension_id})


def _uninstall_extension_offline(extension_id: str) -> dict[str, Any]:
    """Remove extension code after backup while retaining its namespaced data."""
    from database.db_extensions import normalize_extension_id

    ext_id = normalize_extension_id(extension_id)
    with extension_operation_lock():
        _require_no_pending_activation()
        installation = get_extension_installation(ext_id)
        if installation is None:
            raise KeyError("extension installation is unavailable")
        _require_no_enabled_dependents(ext_id, operation="uninstall")
        snapshot_id = _create_snapshot(ext_id, None)
        _uninstall_active_source(ext_id)
        state = set_extension_installation_status(
            ext_id,
            "uninstalled",
            health_status="unknown",
            error_code="uninstalled",
            error_detail="Extension code was removed; namespaced data was retained.",
            restart_required=True,
            candidate_fingerprint="",
            rollback_snapshot=snapshot_id,
        )
    return {
        "ok": True,
        "extension_id": ext_id,
        "snapshot_id": snapshot_id,
        "restart_required": True,
        "state": state,
    }


@contextmanager
def extension_operation_lock(*, stale_seconds: int = 1800) -> Iterator[None]:
    """Hold the lifecycle lock; POSIX ownership follows the open descriptor."""
    SNAPSHOT_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = _ensure_inside(OPERATION_LOCK, SNAPSHOT_ROOT)
    if os.name == "posix":
        import fcntl

        descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("another extension lifecycle operation is active") from exc
            # PID is diagnostic only. Reuse a legacy orphan file after the old
            # runtimes have stopped; never unlink the inode used by flock.
            os.ftruncate(descriptor, 0)
            os.write(descriptor, f"{os.getpid()}\n".encode("ascii"))
            yield
        finally:
            os.close(descriptor)
        return

    # Retain the historical fallback for development outside the POSIX runtime.
    if lock.exists() and time.time() - lock.stat().st_mtime > stale_seconds:
        lock.unlink(missing_ok=True)
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise RuntimeError("another extension lifecycle operation is active") from exc
    try:
        os.write(descriptor, f"{os.getpid()}\n".encode("ascii"))
        os.close(descriptor)
        descriptor = -1
        yield
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        lock.unlink(missing_ok=True)


def _check_extension_dependencies(source: ExtensionSource) -> dict[str, Any]:
    installed = {
        str(item["extension_id"]): item
        for item in list_extension_installations()
        if item.get("status") in {"enabled", "pending"}
    }
    checked: list[dict[str, Any]] = []
    for dependency in source.manifest.dependencies:
        target = installed.get(dependency.extension_id)
        if target is None:
            if dependency.optional:
                checked.append({"id": dependency.extension_id, "status": "optional_missing"})
                continue
            raise ValueError(f"missing extension dependency {dependency.extension_id}")
        version = str(target["version"])
        if not version_satisfies(version, dependency.version):
            raise ValueError(
                f"extension dependency {dependency.extension_id} {version} "
                f"does not satisfy {dependency.version}"
            )
        checked.append({"id": dependency.extension_id, "status": "compatible", "version": version})
    for dependent_id, dependent in installed.items():
        if dependent_id == source.manifest.extension_id:
            continue
        raw_dependencies = (dependent.get("manifest") or {}).get("dependencies") or []
        for raw in raw_dependencies:
            if not isinstance(raw, Mapping):
                continue
            if str(raw.get("id") or "").strip().casefold() != source.manifest.extension_id:
                continue
            constraint = str(raw.get("version") or "*").strip()
            if not version_satisfies(source.manifest.version, constraint):
                raise ValueError(
                    f"installed dependent {dependent_id} requires "
                    f"{source.manifest.extension_id} {constraint}"
                )
    return {"ok": True, "items": checked}


def _active_dependency_sources(source: ExtensionSource) -> list[ExtensionSource]:
    """Resolve the installed transitive code required by isolated validation."""
    resolved: dict[str, ExtensionSource] = {}
    visiting: set[str] = set()

    def visit(current: ExtensionSource) -> None:
        if current.manifest.extension_id in visiting:
            raise ValueError("extension dependency cycle")
        visiting.add(current.manifest.extension_id)
        for dependency in current.manifest.dependencies:
            if dependency.optional:
                continue
            try:
                target = _load_active_extension_source(dependency.extension_id)
            except RuntimeError:
                raise ValueError(
                    f"active extension dependency code is missing: {dependency.extension_id}"
                )
            if not version_satisfies(target.manifest.version, dependency.version):
                raise ValueError(
                    f"active extension dependency {dependency.extension_id} "
                    f"does not satisfy {dependency.version}"
                )
            if dependency.extension_id not in resolved:
                visit(target)
                resolved[dependency.extension_id] = target
        visiting.remove(current.manifest.extension_id)

    visit(source)
    resolved.pop(source.manifest.extension_id, None)
    return [resolved[key] for key in sorted(resolved)]


def _require_no_enabled_dependents(extension_id: str, *, operation: str) -> None:
    dependents: list[str] = []
    for installation in list_extension_installations():
        if installation.get("status") not in {"enabled", "pending"}:
            continue
        dependent_id = str(installation["extension_id"])
        if dependent_id == extension_id:
            continue
        raw_dependencies = (installation.get("manifest") or {}).get("dependencies") or []
        if any(
            isinstance(raw, Mapping)
            and not bool(raw.get("optional"))
            and str(raw.get("id") or "").strip().casefold() == extension_id
            for raw in raw_dependencies
        ):
            dependents.append(dependent_id)
    if dependents:
        raise RuntimeError(
            f"cannot {operation} extension {extension_id}; required by: "
            + ", ".join(sorted(dependents))
        )


def _load_active_extension_source(extension_id: str) -> ExtensionSource:
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    package = root / extension_id
    file_source = root / f"{extension_id}.py"
    paths = []
    if package.exists() and not (package / ".uninstalled").is_file():
        paths.append(package)
    if file_source.exists() or file_source.is_symlink():
        paths.append(file_source)
    if len(paths) != 1:
        raise RuntimeError("extension must have exactly one active source")
    return load_extension_source(paths[0])


def _environment_requirements(source=None):
    manifests = [source.manifest] if source is not None else []
    for installation in list_extension_installations():
        if installation['status'] not in {'enabled', 'pending'}:
            continue
        if source is not None and installation['extension_id'] == source.manifest.extension_id:
            continue
        manifests.append(_load_active_extension_source(installation['extension_id']).manifest)
    return python_environment.application_requirements(PROJECT_ROOT, manifests)


def _check_python_dependencies(source: ExtensionSource) -> dict[str, Any]:
    requirements = _environment_requirements(source)
    reference = python_environment.prepare_environment(PROJECT_ROOT, requirements)
    manifest = python_environment.verify_environment(PROJECT_ROOT, reference)
    return {'ok': True, 'environment': reference, 'requirements': requirements,
            'items': [{'name': name, 'version': version} for name, version in manifest['packages'].items()]}


def _check_system_capabilities(source: ExtensionSource) -> dict[str, Any]:
    checked: list[str] = []
    for capability in source.manifest.system_capabilities:
        command = capability.removeprefix("command.")
        if not command or shutil.which(command) is None:
            raise ValueError(f"missing system capability {capability}")
        checked.append(capability)
    return {"ok": True, "items": checked}


def _semver_compatible(value: str) -> str:
    match = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?", value)
    if match is None:
        raise ValueError("version is not comparable")
    return ".".join(str(int(item or 0)) for item in match.groups())


def _candidate_path(value: str | Path) -> Path:
    root = CANDIDATES_DIR.resolve()
    if CANDIDATES_DIR.is_symlink():
        raise RuntimeError("extension candidates directory must not be a symbolic link")
    unresolved = Path(value)
    if unresolved.is_symlink():
        raise ValueError("extension candidate is unavailable or unsafe")
    path = unresolved.resolve()
    _ensure_inside(path, root)
    if not path.exists():
        raise ValueError("extension candidate is unavailable or unsafe")
    return path


def _create_snapshot(
    extension_id: str, candidate: ExtensionSource | None, *, allow_live_requests: bool = False,
    candidate_environment: dict | None = None,
) -> str:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    snapshot_id = f"{timestamp}_{extension_id}_{uuid.uuid4().hex[:8]}"
    if not _SNAPSHOT_RE.fullmatch(snapshot_id):
        raise RuntimeError("generated extension snapshot id is invalid")
    snapshot = _snapshot_path(snapshot_id)
    snapshot.mkdir(mode=0o700, parents=True)
    database_path = Path(db_connection.DB_PATH).resolve()
    try:
        if database_path.is_file():
            backup_bot_database_to(
                snapshot / SNAPSHOT_DATABASE,
                backup_root=SNAPSHOT_ROOT,
            )
        extension_dir = snapshot / "extension"
        extension_dir.mkdir()
        active = _active_sources(extension_id)
        for path in active:
            _copy_source(path, extension_dir / path.name)
        checksums = {
            f"extension/{path.name}": _path_fingerprint(extension_dir / path.name)
            for path in active
        }
        if database_path.is_file():
            checksums[SNAPSHOT_DATABASE] = _path_fingerprint(
                snapshot / SNAPSHOT_DATABASE
            )
        python_environment.export_environment(PROJECT_ROOT, snapshot / "python")
        checksums["python"] = _path_fingerprint(snapshot / "python")
        payload = {
            "format_version": 2,
            "snapshot_id": snapshot_id,
            "extension_id": extension_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "database": SNAPSHOT_DATABASE if database_path.is_file() else None,
            "active_files": [path.name for path in active],
            "checksums": checksums,
            "previous_installation": get_extension_installation(extension_id),
            "candidate": candidate.manifest.to_dict() if candidate else None,
            "candidate_fingerprint": candidate.fingerprint if candidate else "",
            "candidate_environment": candidate_environment,
            "live_requests_authorized": allow_live_requests,
        }
        (snapshot / SNAPSHOT_MANIFEST).write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        return snapshot_id
    except Exception:
        shutil.rmtree(snapshot, ignore_errors=True)
        raise


def _active_extension_data(extension_id: str) -> Path | None:
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    package = root / extension_id
    data = package / "data"
    if CUSTOM_EXTENSIONS_DIR.is_symlink() or package.is_symlink() or data.is_symlink():
        raise ValueError("extension data must not be a symbolic link")
    if not data.exists():
        return None
    if not data.is_dir() or any(item.is_symlink() for item in data.rglob("*")):
        raise ValueError("extension data is unavailable or contains symbolic links")
    return data


def _copy_candidate_source(source: ExtensionSource, destination: Path) -> None:
    """Build the same effective package for validation and promotion."""
    _copy_source(source.path, destination)
    data = _active_extension_data(source.manifest.extension_id)
    if source.kind == "package" and data is not None:
        shutil.copytree(data, destination / "data", dirs_exist_ok=True)


def _promote_source(source: ExtensionSource) -> None:
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    if CUSTOM_EXTENSIONS_DIR.is_symlink():
        raise RuntimeError("custom_extensions must not be a symbolic link")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    stage_name = f".{source.manifest.extension_id}.candidate-{token}"
    if source.kind == "file":
        stage_name += ".py"
    stage = _ensure_inside(
        root / stage_name,
        root,
    )
    sidecar_stage: Path | None = None
    tombstone_stage: Path | None = None
    try:
        _copy_candidate_source(source, stage)
        if source.kind == "file":
            sidecar = source.path.with_suffix(".manifest.json")
            if sidecar.is_file():
                sidecar_stage = _ensure_inside(
                    root / f".{source.manifest.extension_id}.candidate-{token}.manifest.json",
                    root,
                )
                shutil.copy2(sidecar, sidecar_stage)
        active_data = _active_extension_data(source.manifest.extension_id)
        if source.kind == "file" and active_data is not None:
            tombstone_stage = _ensure_inside(
                root / f".{source.manifest.extension_id}.data-{token}",
                root,
            )
            tombstone_stage.mkdir(mode=0o700)
            shutil.copytree(active_data, tombstone_stage / "data")
            (tombstone_stage / ".uninstalled").write_text(
                "Persistent data retained during file-source activation.\n",
                encoding="utf-8",
            )
        target = _ensure_inside(
            root / (
                source.manifest.extension_id
                if source.kind == "package"
                else f"{source.manifest.extension_id}.py"
            ),
            root,
        )
        prepared = {target: stage}
        if sidecar_stage is not None:
            prepared[target.with_suffix(".manifest.json")] = sidecar_stage
        if tombstone_stage is not None:
            prepared[root / source.manifest.extension_id] = tombstone_stage
        _replace_active_sources(source.manifest.extension_id, prepared)
    finally:
        for pending in (stage, sidecar_stage, tombstone_stage):
            if pending is not None:
                _remove_path(pending)


def _uninstall_active_source(extension_id: str) -> None:
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    package = _ensure_inside(root / extension_id, root)
    data = package / "data"
    prepared: dict[Path, Path] = {}
    tombstone: Path | None = None
    try:
        if data.exists() and data.is_symlink():
            raise ValueError("extension data must not be a symbolic link")
        if data.is_dir() and not data.is_symlink():
            if any(item.is_symlink() for item in data.rglob("*")):
                raise ValueError("extension data contains symbolic links")
            tombstone = _ensure_inside(
                root / f".{extension_id}.uninstall-{uuid.uuid4().hex}",
                root,
            )
            tombstone.mkdir(mode=0o700)
            shutil.copytree(data, tombstone / "data")
            (tombstone / ".uninstalled").write_text(
                "Extension code removed; persistent data retained.\n",
                encoding="utf-8",
            )
            prepared[package] = tombstone
        _replace_active_sources(extension_id, prepared)
    finally:
        if tombstone is not None:
            _remove_path(tombstone)


def _replace_active_sources(
    extension_id: str,
    prepared: Mapping[Path, Path],
) -> None:
    """Transactionally swap active source paths, restoring them on local failure."""
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    targets = (
        _ensure_inside(root / extension_id, root),
        _ensure_inside(root / f"{extension_id}.py", root),
        _ensure_inside(root / f"{extension_id}.manifest.json", root),
    )
    normalized_prepared = {
        _ensure_inside(target, root): _ensure_inside(staged, root)
        for target, staged in prepared.items()
    }
    displaced: list[tuple[Path, Path]] = []
    installed: list[Path] = []
    token = uuid.uuid4().hex
    try:
        for index, target in enumerate(targets):
            if not target.exists():
                continue
            temporary = _ensure_inside(
                root / f".{extension_id}.displaced-{token}-{index}",
                root,
            )
            os.replace(target, temporary)
            displaced.append((target, temporary))
        for target, staged in normalized_prepared.items():
            os.replace(staged, target)
            installed.append(target)
    except Exception:
        for target in reversed(installed):
            _remove_path(target)
        for target, temporary in reversed(displaced):
            if temporary.exists():
                os.replace(temporary, target)
        raise
    else:
        for _, temporary in displaced:
            _remove_path(temporary)


def _remove_path(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _read_snapshot_manifest(extension_id: str, snapshot_id: str) -> dict[str, Any]:
    snapshot = _snapshot_path(snapshot_id)
    manifest_path = snapshot / SNAPSHOT_MANIFEST
    if not snapshot.is_dir() or not manifest_path.is_file():
        raise ValueError("extension rollback snapshot is unavailable")
    if manifest_path.stat().st_size > 512 * 1024:
        raise ValueError("extension rollback snapshot manifest is too large")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        manifest.get("format_version") != 2
        or manifest.get("snapshot_id") != snapshot_id
        or manifest.get("extension_id") != extension_id
    ):
        raise ValueError("extension rollback snapshot manifest is invalid")
    return manifest


def _verified_snapshot(
    extension_id: str,
    snapshot_id: str,
    *,
    restore_database: bool,
) -> tuple[dict[str, Any], Path, Path | None]:
    snapshot = _snapshot_path(snapshot_id)
    manifest = _read_snapshot_manifest(extension_id, snapshot_id)
    extension_dir = snapshot / "extension"
    active_files = manifest.get("active_files") or []
    if not isinstance(active_files, list) or len(active_files) > 3:
        raise ValueError("extension rollback file list is invalid")
    allowed_names = {
        extension_id,
        f"{extension_id}.py",
        f"{extension_id}.manifest.json",
    }
    if len(active_files) != len(set(active_files)):
        raise ValueError("extension rollback file list contains duplicates")
    checksums = manifest.get("checksums")
    if not isinstance(checksums, Mapping):
        raise ValueError("extension rollback checksums are missing")
    expected_checksum_keys = {"python", *(f"extension/{name}" for name in active_files)}
    if manifest.get("database"):
        expected_checksum_keys.add(SNAPSHOT_DATABASE)
    if set(checksums) != expected_checksum_keys:
        raise ValueError("extension rollback checksums are invalid")
    if _path_fingerprint(snapshot / 'python') != checksums['python']:
        raise ValueError('Python environment snapshot integrity check failed')
    for name in active_files:
        if (
            not isinstance(name, str)
            or Path(name).name != name
            or name not in allowed_names
        ):
            raise ValueError("extension rollback file list is invalid")
        source = _ensure_inside(extension_dir / name, extension_dir)
        if not source.exists() or source.is_symlink():
            raise ValueError("extension rollback source is unavailable")
        expected = str(checksums[f"extension/{name}"] or "")
        if not re.fullmatch(r"[0-9a-f]{64}", expected) or not hmac.compare_digest(
            _path_fingerprint(source), expected
        ):
            raise ValueError("extension rollback source checksum failed")
    previous_installation = manifest.get("previous_installation")
    if isinstance(previous_installation, Mapping) and previous_installation.get(
        "active_fingerprint"
    ):
        package_source = extension_dir / extension_id
        file_source = extension_dir / f"{extension_id}.py"
        semantic_source = (
            package_source
            if package_source.is_dir()
            and not (package_source / ".uninstalled").is_file()
            else file_source
        )
        restored_source = load_extension_source(semantic_source)
        if (
            restored_source.manifest.extension_id != extension_id
            or restored_source.fingerprint
            != str(previous_installation["active_fingerprint"])
        ):
            raise ValueError("extension rollback code fingerprint failed")
    source_database: Path | None = None
    if restore_database and manifest.get("database"):
        source_database = _ensure_inside(snapshot / SNAPSHOT_DATABASE, snapshot)
        expected = str(checksums[SNAPSHOT_DATABASE] or "")
        if not re.fullmatch(r"[0-9a-f]{64}", expected) or not hmac.compare_digest(
            _path_fingerprint(source_database), expected
        ):
            raise ValueError("extension rollback database checksum failed")
        _check_database(source_database)

    return manifest, extension_dir, source_database


def _restore_snapshot(
    extension_id: str, snapshot_id: str, *, restore_database: bool,
) -> dict[str, Any]:
    manifest, extension_dir, source_database = _verified_snapshot(
        extension_id, snapshot_id, restore_database=restore_database,
    )
    active_files = manifest.get("active_files") or []
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    rollback_prepared: dict[Path, Path] = {}
    current_prepared: dict[Path, Path] = {}
    database_temporary: Path | None = None
    database_sidecars: list[tuple[Path, Path]] = []
    code_replaced = False
    previous_environment = python_environment.active_environment(PROJECT_ROOT)
    try:
        for index, name in enumerate(active_files):
            source = _ensure_inside(extension_dir / name, extension_dir)
            staged = _ensure_inside(
                root / f".{extension_id}.rollback-{token}-{index}",
                root,
            )
            _copy_source(source, staged)
            rollback_prepared[_ensure_inside(root / name, root)] = staged
        for index, current in enumerate(_active_sources(extension_id)):
            staged = _ensure_inside(
                root / f".{extension_id}.current-{token}-{index}",
                root,
            )
            _copy_source(current, staged)
            current_prepared[_ensure_inside(root / current.name, root)] = staged
        if source_database is not None:
            destination = Path(db_connection.DB_PATH).resolve()
            destination.parent.mkdir(parents=True, exist_ok=True)
            database_temporary = destination.with_name(
                f".{destination.name}.extension-rollback-{token}.tmp"
            )
            from database.file_snapshots import copy_database_snapshot
            copy_database_snapshot(source_database, database_temporary)
            _check_database(database_temporary)

        python_environment.restore_environment(PROJECT_ROOT, _snapshot_path(snapshot_id) / "python")
        _replace_active_sources(extension_id, rollback_prepared)
        code_replaced = True
        if database_temporary is not None:
            destination = Path(db_connection.DB_PATH).resolve()
            for suffix in ("-wal", "-shm"):
                sidecar = destination.with_name(destination.name + suffix)
                if not sidecar.exists():
                    continue
                displaced = destination.with_name(
                    f".{destination.name}.extension-rollback-{token}{suffix}"
                )
                os.replace(sidecar, displaced)
                database_sidecars.append((sidecar, displaced))
            try:
                from database.file_snapshots import copy_snapshot_files, discard_snapshot_files
                copy_snapshot_files(database_temporary, destination)
                os.replace(database_temporary, destination)
                discard_snapshot_files(database_temporary)
            except Exception:
                for sidecar, displaced in reversed(database_sidecars):
                    if displaced.exists():
                        os.replace(displaced, sidecar)
                database_sidecars.clear()
                raise
            database_temporary = None
    except Exception:
        python_environment.activate_environment(PROJECT_ROOT, previous_environment)
        if code_replaced:
            try:
                _replace_active_sources(extension_id, current_prepared)
            except Exception as restore_exc:
                raise RuntimeError(
                    "extension rollback failed and current code could not be restored"
                ) from restore_exc
        raise
    finally:
        for staged in (
            *rollback_prepared.values(),
            *current_prepared.values(),
        ):
            _remove_path(staged)
        if database_temporary is not None:
            database_temporary.unlink(missing_ok=True)
        for _, displaced in database_sidecars:
            try:
                displaced.unlink(missing_ok=True)
            except OSError:
                pass
    return manifest


def prepare_extension_restore_candidate(extension_id: str, snapshot_id: str) -> dict[str, Any]:
    """Stage historical code for adaptation; never restore historical mutable data."""
    from database.db_extensions import normalize_extension_id
    from bot.services import update_rollback as maintenance

    ext_id = normalize_extension_id(extension_id)
    if CANDIDATES_DIR.is_symlink() or CUSTOM_EXTENSIONS_DIR.is_symlink():
        raise ValueError("extension candidates must not use symbolic links")
    CANDIDATES_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with extension_operation_lock():
        stage = Path(tempfile.mkdtemp(prefix=f"restore-{ext_id}-", dir=CANDIDATES_DIR))
        try:
            if _SNAPSHOT_RE.fullmatch(snapshot_id):
                manifest, source_root, _ = _verified_snapshot(ext_id, snapshot_id, restore_database=False)
                for name in manifest["active_files"]:
                    source = source_root / name
                    if source.is_dir():
                        shutil.copytree(source, stage / name, ignore=lambda directory, names: (
                            {"data"} if Path(directory) == source else set()
                        ))
                    else:
                        shutil.copy2(source, stage / name)
            else:
                point = maintenance.get_rollback_point(snapshot_id, project_root=PROJECT_ROOT)
                with zipfile.ZipFile(point.extension_archive_path) as bundle:
                    for member in bundle.infolist():
                        relative = Path(member.filename).relative_to("custom_extensions")
                        if relative.parts[0] not in {ext_id, f"{ext_id}.py", f"{ext_id}.manifest.json"}:
                            continue
                        if relative.parts[0] == ext_id and len(relative.parts) > 1 and relative.parts[1] == "data":
                            continue
                        target = _ensure_inside(stage / relative, stage)
                        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        with bundle.open(member) as reader, target.open("wb") as writer:
                            shutil.copyfileobj(reader, writer)
            package = stage / ext_id
            candidate_path = package if (package / "manifest.json").is_file() else stage / f"{ext_id}.py"
            source = load_extension_source(candidate_path)
            if source.manifest.extension_id != ext_id:
                raise ValueError("restored candidate identity differs from the requested extension")
            return {"ok": True, "extension_id": ext_id, "candidate_path": str(candidate_path),
                    "version": source.manifest.version, "snapshot_id": snapshot_id,
                    "applied": False, "requires_current_database_validation": True}
        except Exception:
            _remove_path(stage)
            raise


def _active_sources(extension_id: str) -> list[Path]:
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    candidates = [
        root / extension_id,
        root / f"{extension_id}.py",
        root / f"{extension_id}.manifest.json",
    ]
    return [path for path in candidates if path.exists() and not path.is_symlink()]


def _remove_active_sources(extension_id: str) -> None:
    root = CUSTOM_EXTENSIONS_DIR.resolve()
    for path in _active_sources(extension_id):
        target = _ensure_inside(path, root)
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)


def _copy_source(source: Path, destination: Path) -> None:
    if source.is_symlink():
        raise ValueError("extension source must not be a symbolic link")
    if source.is_dir():
        shutil.copytree(source, destination, symlinks=True)
        if any(path.is_symlink() for path in destination.rglob("*")):
            shutil.rmtree(destination, ignore_errors=True)
            raise ValueError("extension source contains symbolic links")
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _path_fingerprint(path: Path) -> str:
    """Hash one snapshot file/tree including relative names and mutable data."""
    root = path.resolve()
    if path.is_symlink() or not path.exists():
        raise ValueError("extension snapshot source is unavailable or unsafe")
    files = [path] if path.is_file() else sorted(path.rglob("*"))
    digest = hashlib.sha256()
    for item in files:
        if item.is_symlink():
            raise ValueError("extension snapshot source contains symbolic links")
        if not item.is_file():
            continue
        relative = item.name if path.is_file() else item.relative_to(path).as_posix()
        resolved = item.resolve()
        if path.is_dir() and root not in resolved.parents:
            raise ValueError("extension snapshot source escapes its root")
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        with item.open("rb") as stream:
            while True:
                block = stream.read(1024 * 1024)
                if not block:
                    break
                digest.update(block)
        digest.update(b"\0")
    return digest.hexdigest()


def _snapshot_path(snapshot_id: str) -> Path:
    if not _SNAPSHOT_RE.fullmatch(str(snapshot_id or "")):
        raise ValueError("extension rollback snapshot id is invalid")
    return _ensure_inside(SNAPSHOT_ROOT / snapshot_id, SNAPSHOT_ROOT)


def _cleanup_snapshots(extension_id: str) -> None:
    snapshots = sorted(
        (
            item
            for item in SNAPSHOT_ROOT.iterdir()
            if item.is_dir()
            and not item.is_symlink()
            and (match := _SNAPSHOT_RE.fullmatch(item.name)) is not None
            and match.group("extension_id") == extension_id
        ),
        key=lambda item: item.name,
        reverse=True,
    )
    for item in snapshots[MAX_SNAPSHOTS_PER_EXTENSION:]:
        target = _ensure_inside(item, SNAPSHOT_ROOT)
        shutil.rmtree(target)


def _check_database(path: Path) -> dict[str, Any]:
    connection = sqlite3.connect(path)
    try:
        quick = connection.execute("PRAGMA quick_check").fetchone()
        foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        connection.close()
    if not quick or quick[0] != "ok":
        raise RuntimeError("candidate database quick_check failed")
    if foreign_keys:
        raise RuntimeError("candidate database foreign_key_check failed")
    return {"quick_check": "ok", "foreign_key_errors": 0}


def _ensure_inside(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    parent = root.resolve()
    if resolved != parent and parent not in resolved.parents:
        raise ValueError("extension lifecycle path escapes its allowed root")
    return resolved


__all__ = [
    "CANDIDATES_DIR",
    "CUSTOM_EXTENSIONS_DIR",
    "ExtensionCandidateReport",
    "SNAPSHOT_ROOT",
    "accept_or_rollback_pending_extensions",
    "disable_extension",
    "enable_extension",
    "extension_operation_lock",
    "install_extension_candidate",
    "initialize_extensions_on_startup",
    "rollback_extension",
    "prepare_extension_restore_candidate",
    "uninstall_extension",
    "update_extension_candidate",
    "validate_extension_candidate",
]
