"""Compact standard/individual installation state for Yadreno Admin."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from bot.version import BOT_RELEASE, parse_bot_release
from database.db_backup import create_bot_database_backup
from database.requests import (
    get_setting,
    set_setting,
    set_settings,
    set_yadreno_admin_core_changes_enabled,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]

CORE_CHANGES_ALLOWED_SETTING = "yadreno_admin_core_changes_enabled"
INSTALLATION_MODE_SETTING = "yadreno_admin_installation_mode"
BASE_COMMIT_SETTING = "yadreno_admin_base_commit"
BASE_RELEASE_SETTING = "yadreno_admin_base_release"
LAST_VALIDATION_STATUS_SETTING = "yadreno_admin_installation_validation_status"
LAST_VALIDATION_AT_SETTING = "yadreno_admin_installation_validation_at"
INDIVIDUAL_CHECKPOINT_SETTING = "yadreno_admin_individual_checkpoint"
INDIVIDUAL_CHECKPOINT_REF = "refs/yaa-individual-base"

_COMMIT_RE = re.compile(r"^[0-9a-f]{40,64}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(
    project_root: Path,
    args: list[str],
    *,
    timeout: int = 10,
) -> tuple[int, str]:
    binary = shutil.which("git")
    if not binary:
        return 127, ""
    environment = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        environment.pop(name, None)
    try:
        completed = subprocess.run(
            [binary, *args],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 126, ""
    return completed.returncode, completed.stdout.rstrip("\r\n")


def _git_value(project_root: Path, args: list[str]) -> str | None:
    code, output = _git(project_root, args)
    value = output.strip()
    return value if code == 0 and value else None


def _release_for_commit(project_root: Path, commit: str | None) -> str:
    if not commit:
        return "unknown"
    subject = _git_value(project_root, ["show", "-s", "--format=%s", commit]) or ""
    return parse_bot_release(subject) or "unknown"


def _stored_mode() -> str | None:
    value = str(get_setting(INSTALLATION_MODE_SETTING, "") or "").strip().casefold()
    if value == "standard":
        return "standard"
    if value:
        return "individual"
    return None


def is_core_changes_allowed() -> bool:
    """Return whether the next customization task may retain core changes."""
    return str(get_setting(CORE_CHANGES_ALLOWED_SETTING, "0") or "0") == "1"


def set_core_changes_allowed(enabled: bool) -> bool:
    """Change only future core-change permission, never the permanent build mode."""
    set_yadreno_admin_core_changes_enabled(bool(enabled))
    return bool(enabled)


def get_individual_checkpoint() -> dict[str, Any] | None:
    """Read factual rollback metadata; it is not a semantic task history."""
    raw = str(get_setting(INDIVIDUAL_CHECKPOINT_SETTING, "") or "")
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return None
    return payload


def record_individual_checkpoint(checkpoint: Mapping[str, Any]) -> dict[str, Any]:
    """Persist one verified pre-change checkpoint without request/user history."""
    payload = {
        "version": 1,
        "base_commit": str(checkpoint.get("base_commit") or ""),
        "base_release": str(checkpoint.get("base_release") or "unknown"),
        "baseline_head": str(checkpoint.get("baseline_head") or ""),
        "baseline_oid": str(checkpoint.get("baseline_oid") or ""),
        "baseline_tree": str(checkpoint.get("baseline_tree") or ""),
        "checkpoint_ref": str(checkpoint.get("checkpoint_ref") or ""),
        "database_backup": str(checkpoint.get("database_backup") or ""),
        "extensions_backup": str(checkpoint.get("extensions_backup") or ""),
        "prepared_at": str(checkpoint.get("prepared_at") or _utc_now()),
    }
    if not _COMMIT_RE.fullmatch(payload["base_commit"]):
        raise ValueError("individual checkpoint base_commit is invalid")
    if not _COMMIT_RE.fullmatch(payload["baseline_oid"]):
        raise ValueError("individual checkpoint baseline_oid is invalid")
    if not _COMMIT_RE.fullmatch(payload["baseline_head"]):
        raise ValueError("individual checkpoint baseline_head is invalid")
    if not _COMMIT_RE.fullmatch(payload["baseline_tree"]):
        raise ValueError("individual checkpoint baseline_tree is invalid")
    if payload["checkpoint_ref"] != INDIVIDUAL_CHECKPOINT_REF:
        raise ValueError("individual checkpoint ref is invalid")
    if not payload["database_backup"]:
        raise ValueError("individual checkpoint database backup is missing")
    set_setting(
        INDIVIDUAL_CHECKPOINT_SETTING,
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
    )
    return payload


def create_individual_installation_backup(
    project_root: str | Path | None = None,
) -> dict[str, str | None]:
    """Create and verify the DB plus optional ignored-extension backup bundle."""
    root = Path(project_root or PROJECT_ROOT).resolve()
    database_backup = create_bot_database_backup()
    database_path = (root / database_backup).resolve()
    try:
        database_path.relative_to(root)
    except ValueError as exc:
        raise RuntimeError("individual database backup escaped project root") from exc
    if not database_path.is_file() or database_path.stat().st_size <= 0:
        raise RuntimeError("individual database backup is missing or empty")
    try:
        with sqlite3.connect(f"file:{database_path.as_posix()}?mode=ro", uri=True) as db:
            quick_check = db.execute("PRAGMA quick_check").fetchone()
            foreign_key_errors = db.execute("PRAGMA foreign_key_check").fetchall()
    except sqlite3.Error as exc:
        raise RuntimeError(f"individual database backup validation failed: {exc}") from exc
    if not quick_check or quick_check[0] != "ok" or foreign_key_errors:
        raise RuntimeError("individual database backup integrity check failed")

    raw_extensions_root = root / "custom_extensions"
    if raw_extensions_root.is_symlink():
        raise RuntimeError("custom_extensions must not be a symbolic link")
    extensions_root = raw_extensions_root.resolve()
    try:
        extensions_root.relative_to(root)
    except ValueError as exc:
        raise RuntimeError("custom_extensions escaped project root") from exc
    if not extensions_root.is_dir() or not any(extensions_root.iterdir()):
        return {
            "database_backup": database_backup,
            "extensions_backup": None,
        }
    raw_backup_root = root / "backup"
    if raw_backup_root.is_symlink():
        raise RuntimeError("backup directory must not be a symbolic link")
    backup_root = raw_backup_root.resolve()
    try:
        backup_root.relative_to(root)
    except ValueError as exc:
        raise RuntimeError("individual backup directory escaped project root") from exc
    backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive = (
        backup_root
        / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}"
        "__individual__custom_extensions.zip"
    ).resolve()
    try:
        archive.relative_to(backup_root)
    except ValueError as exc:
        raise RuntimeError("individual extension backup path is invalid") from exc

    expected_entries: list[str] = []
    try:
        with zipfile.ZipFile(
            archive,
            mode="x",
            compression=zipfile.ZIP_DEFLATED,
        ) as bundle:
            for path in sorted(extensions_root.rglob("*")):
                if path.is_symlink():
                    raise RuntimeError(
                        f"custom extension backup rejects symbolic link: {path}"
                    )
                resolved = path.resolve()
                try:
                    relative = resolved.relative_to(extensions_root)
                except ValueError as exc:
                    raise RuntimeError(
                        "custom extension backup path escaped its root"
                    ) from exc
                if resolved.is_dir():
                    continue
                if not resolved.is_file():
                    raise RuntimeError(
                        f"custom extension backup rejects irregular file: {path}"
                    )
                archive_name = (
                    Path("custom_extensions") / relative
                ).as_posix()
                bundle.write(resolved, arcname=archive_name)
                expected_entries.append(archive_name)
        if not archive.is_file() or archive.stat().st_size <= 0:
            raise RuntimeError("custom extension backup is missing or empty")
        with zipfile.ZipFile(archive, mode="r") as bundle:
            archive_entries = bundle.namelist()
            if (
                bundle.testzip() is not None
                or not archive_entries
                or archive_entries != expected_entries
            ):
                raise RuntimeError("custom extension backup validation failed")
    except Exception:
        archive.unlink(missing_ok=True)
        raise
    return {
        "database_backup": database_backup,
        "extensions_backup": archive.relative_to(root).as_posix(),
    }


def mark_installation_individual(
    *,
    base_commit: str,
    base_release: str,
    validation_status: str = "pending_private_inspection",
    validation_at: str | None = None,
) -> None:
    """Permanently mark an installation after a real Git-visible core change."""
    normalized_commit = str(base_commit or "").strip().casefold()
    if not _COMMIT_RE.fullmatch(normalized_commit):
        raise ValueError("individual build base_commit is invalid")
    existing_base = str(get_setting(BASE_COMMIT_SETTING, "") or "").strip().casefold()
    existing_release = str(get_setting(BASE_RELEASE_SETTING, "") or "").strip()
    set_settings(
        {
            INSTALLATION_MODE_SETTING: "individual",
            BASE_COMMIT_SETTING: (
                existing_base if _COMMIT_RE.fullmatch(existing_base) else normalized_commit
            ),
            BASE_RELEASE_SETTING: existing_release or str(base_release or "unknown"),
            LAST_VALIDATION_STATUS_SETTING: str(validation_status),
            LAST_VALIDATION_AT_SETTING: validation_at or _utc_now(),
        }
    )


def record_installation_validation(status: str, *, at: str | None = None) -> None:
    """Record the latest factual validation marker, not a task summary."""
    normalized = str(status or "").strip()
    if not normalized or len(normalized) > 128:
        raise ValueError("installation validation status is invalid")
    set_settings(
        {
            LAST_VALIDATION_STATUS_SETTING: normalized,
            LAST_VALIDATION_AT_SETTING: at or _utc_now(),
        }
    )


def _checkpoint_ready(project_root: Path) -> bool:
    checkpoint = get_individual_checkpoint()
    if not checkpoint:
        return False
    backup = str(checkpoint.get("database_backup") or "")
    if not backup:
        return False
    raw_backup_path = project_root / backup
    if raw_backup_path.is_symlink():
        return False
    backup_path = raw_backup_path.resolve()
    try:
        backup_path.relative_to(project_root)
    except ValueError:
        return False
    if not backup_path.is_file() or backup_path.stat().st_size <= 0:
        return False
    try:
        with sqlite3.connect(f"file:{backup_path.as_posix()}?mode=ro", uri=True) as db:
            quick_check = db.execute("PRAGMA quick_check").fetchone()
            foreign_key_errors = db.execute("PRAGMA foreign_key_check").fetchall()
    except sqlite3.Error:
        return False
    if not quick_check or quick_check[0] != "ok" or foreign_key_errors:
        return False
    extensions_backup = str(checkpoint.get("extensions_backup") or "")
    if extensions_backup:
        raw_archive_path = project_root / extensions_backup
        if raw_archive_path.is_symlink():
            return False
        archive_path = raw_archive_path.resolve()
        try:
            archive_path.relative_to(project_root)
        except ValueError:
            return False
        if not archive_path.is_file() or archive_path.stat().st_size <= 0:
            return False
        try:
            with zipfile.ZipFile(archive_path, mode="r") as bundle:
                if bundle.testzip() is not None or not bundle.namelist():
                    return False
        except (OSError, zipfile.BadZipFile):
            return False
    ref = _git_value(project_root, ["rev-parse", "--verify", INDIVIDUAL_CHECKPOINT_REF])
    return ref == checkpoint.get("baseline_oid")


def get_installation_build_status(
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return the bounded status allowed in the ordinary administrator UI."""
    root = Path(project_root or PROJECT_ROOT).resolve()
    head = _git_value(root, ["rev-parse", "--verify", "HEAD"])
    subject = _git_value(root, ["show", "-s", "--format=%s", "HEAD"]) or ""
    status_code, status_output = _git(
        root,
        ["status", "--porcelain=v1", "--untracked-files=normal"],
    )
    status_lines = [line for line in status_output.splitlines() if len(line) >= 3]
    tracked_dirty = any(line[:2] != "??" for line in status_lines)
    untracked_count = sum(line[:2] == "??" for line in status_lines)

    stored_base = str(get_setting(BASE_COMMIT_SETTING, "") or "").strip().casefold()
    base_commit = stored_base if _COMMIT_RE.fullmatch(stored_base) else head
    stored_release = str(get_setting(BASE_RELEASE_SETTING, "") or "").strip()
    base_release = stored_release or _release_for_commit(root, base_commit)
    current_release = parse_bot_release(subject) or BOT_RELEASE or "unknown"

    head_differs = bool(head and base_commit and head != base_commit)
    user_commit_count = 0
    user_commit_count_known = bool(head and base_commit)
    if head_differs:
        ancestor_code, _ = _git(
            root,
            ["merge-base", "--is-ancestor", str(base_commit), str(head)],
        )
        if ancestor_code == 0:
            count = _git_value(root, ["rev-list", "--count", f"{base_commit}..{head}"])
            if count and count.isdigit():
                user_commit_count = int(count)
            else:
                user_commit_count_known = False
        else:
            user_commit_count_known = False

    git_visible_changed = bool(status_lines) or status_code != 0 or head_differs
    tracked_core_changed = tracked_dirty or head_differs
    stored_mode = _stored_mode()
    mode = "individual" if stored_mode == "individual" or git_visible_changed else "standard"
    return {
        "available": bool(head and status_code == 0),
        "release": current_release,
        "commit": head,
        "short_commit": head[:12] if head else None,
        "mode": mode,
        "stored_mode": stored_mode,
        "base_release": base_release,
        "base_commit": base_commit,
        "short_base_commit": base_commit[:12] if base_commit else None,
        "core_changes_allowed": is_core_changes_allowed(),
        "tracked_core_changed": tracked_core_changed,
        "git_visible_changed": git_visible_changed,
        "worktree_dirty": bool(status_lines) or status_code != 0,
        "untracked_count": untracked_count,
        "user_commit_count": user_commit_count,
        "user_commit_count_known": user_commit_count_known,
        "rollback_ready": _checkpoint_ready(root),
        "last_validation": {
            "status": str(get_setting(LAST_VALIDATION_STATUS_SETTING, "") or "") or None,
            "at": str(get_setting(LAST_VALIDATION_AT_SETTING, "") or "") or None,
        },
    }


def build_agent_installation_context(
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return current secret-free build facts for one Hub request."""
    status = get_installation_build_status(project_root)
    return {
        "release": status["release"],
        "commit": status["commit"],
        "mode": status["mode"],
        "base_release": status["base_release"],
        "base_commit": status["base_commit"],
        "core_changes_allowed": status["core_changes_allowed"],
        "tracked_core_changed": status["tracked_core_changed"],
        "git_visible_changed": status["git_visible_changed"],
        "user_commit_count": status["user_commit_count"],
        "user_commit_count_known": status["user_commit_count_known"],
        "rollback_ready": status["rollback_ready"],
        "last_validation": status["last_validation"],
        "private_inspection_required": bool(
            status["mode"] == "individual" or status["git_visible_changed"]
        ),
    }


__all__ = [
    "BASE_COMMIT_SETTING",
    "BASE_RELEASE_SETTING",
    "CORE_CHANGES_ALLOWED_SETTING",
    "INDIVIDUAL_CHECKPOINT_REF",
    "INDIVIDUAL_CHECKPOINT_SETTING",
    "INSTALLATION_MODE_SETTING",
    "LAST_VALIDATION_AT_SETTING",
    "LAST_VALIDATION_STATUS_SETTING",
    "build_agent_installation_context",
    "create_individual_installation_backup",
    "get_individual_checkpoint",
    "get_installation_build_status",
    "is_core_changes_allowed",
    "mark_installation_individual",
    "record_individual_checkpoint",
    "record_installation_validation",
    "set_core_changes_allowed",
]
