"""Pre-update database snapshots and full update rollback orchestration.

Update and rollback execution depends only on the Python standard library. A
copy is stored inside every pre-update snapshot so rollback keeps running after
the Git worktree changes. Customization requests leave core code in place and
load their implementation from that installation.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import html
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence


from contextvars import ContextVar

_operation_root = ContextVar('operation_root', default=Path(__file__).resolve().parents[2])
# BEGIN GENERATED OPERATIONS CATALOG
_OPERATION_CATALOGS = {'ru': {'operations.b75044b0b24d': 'Версия {p0}',
        'operations.52fa009b1d86': 'Версия не определена',
        'operations.00737a1ee006': 'Нет подробностей.',
        'operations.4990813ca489': 'Каталог backup не должен быть символической ссылкой',
        'operations.996ecc76fc9c': 'Не удалось проверить tracked-файлы в backup',
        'operations.d1c9dc9ef742': 'Каталог backup содержит файлы под контролем Git; обновление отменено',
        'operations.82d189b90453': 'Каталог backup не игнорируется Git; обновление отменено',
        'operations.c62e61a6d5be': 'Локальные persistent-пути не игнорируются Git: ',
        'operations.eefb7b9a10bb': 'Не удалось проверить условия штатного обновления',
        'operations.1f49598c4cc9': 'Штатные обновления приостановлены до выполнения условия.',
        'operations.37bd9da241d0': '; всего={p0}',
        'operations.b127796c96d9': 'PRAGMA quick_check не пройден',
        'operations.350d39f71d00': 'PRAGMA foreign_key_check обнаружил нарушения: ',
        'operations.a46f80961d55': 'Обновление не началось: проверка базы данных не пройдена. {p0}. Диагностический snapshot: {p1}',
        'operations.3344cd3b18bf': 'Подготовленный snapshot обновления недоступен',
        'operations.b39144828e30': 'Snapshot не находится в состоянии prepared',
        'operations.6f1e33a25f36': 'В snapshot отсутствуют данные исходной версии',
        'operations.f0845ebdebb3': 'Текущий Git commit изменился после создания snapshot; обновление отменено',
        'operations.62cf21f0f336': 'В подготовленном snapshot отсутствует база данных',
        'operations.3126f54e728b': 'Каталоги backup и database находятся на разных файловых системах',
        'operations.96b6287cdef6': 'Некорректная секция database в snapshot',
        'operations.bbb9214d690d': 'Цель обновления не указана',
        'operations.129796d09e00': 'Целевой commit обновления недоступен: ',
        'operations.4b963a56d4db': 'Git вернул некорректный hash целевого commit',
        'operations.e8d81ea370f9': 'Целевая версия содержит tracked-файлы в локальных persistent-путях: ',
        'operations.47d6d853789d': 'Неподдерживаемая стратегия обновления: {p0}',
        'operations.368bd2ecba9b': 'Выбранная версия уже установлена',
        'operations.858d69b973cc': 'Есть локальные изменения tracked-файлов; безопасное обновление отменено',
        'operations.a51f60052bbc': 'Мягкое обновление не является fast-forward; используйте жёсткую перезапись',
        'operations.6bad1bbfa721': 'Не удалось включить foreign_keys для blocking update',
        'operations.6eda627891b0': 'Невозможно атомарно применить БД: backup и database на разных файловых системах',
        'operations.8a771ca35cfb': 'Невозможно атомарно восстановить БД: backup и database на разных файловых системах',
        'operations.a675f7011e83': 'Откат выполнен: {p0} ({p1}). База данных восстановлена на {p2}. Снимок custom_extensions восстановлен.',
        'operations.f41929864ed1': 'Откат не выполнен: {p0}. Выполняется восстановление.',
        'operations.cf080ddbe970': 'Откат не выполнен: {p0}. ',
        'operations.72b3a2b1d311': 'Исходные код и база данных автоматически восстановлены.',
        'operations.25d25db5803a': 'Автоматически восстановить исходное состояние не удалось.',
        'operations.9dc6b796c887': 'Исходные код и база данных восстановлены аварийным путём.',
        'operations.277b4aa7352f': 'Аварийное восстановление не удалось: {p0}',
        'operations.059845dd74ea': 'Новая версия установлена на диск. Проверяется запуск бота на commit {p0}. Snapshot: {p1}.',
        'operations.cdc1e418a032': 'Новая версия не подтвердила успешный запуск за 120 секунд',
        'operations.0194420d146e': 'Обновление успешно установлено: commit {p0}. Миграции и целостность базы данных проверены. Snapshot '
                                   'для ручного отката: {p1}.',
        'operations.55a90d417151': 'Обновление не установлено: {p0}. Выполняется автоматический откат.',
        'operations.3e0b82551bb4': 'Обновление не установлено: {p0}. Автоматически восстановлена {p1} ({p2}), данные сохранены. Snapshot: '
                                   '{p3}.',
        'operations.8cce4fa28db7': 'Обновление не установлено: {p0}. Автоматический откат завершился ошибкой: {p1}. Snapshot: {p2}.',
        'operations.64513d3572b3': 'Обновление не началось: {p0}. ',
        'operations.7c07afb06280': 'Текущая версия продолжает работать. ',
        'operations.4ba5c13b64e3': 'Не удалось подтвердить повторный запуск текущей версии. ',
        'operations.b04684cf27da': 'Доступных точек отката нет.',
        'operations.22e43f3adfdb': '\nДоступные точки отката:',
        'operations.d70bd74a46cb': '\nВыберите точку [1-{p0}]: ',
        'operations.ed6cb4471b0b': 'Некорректный выбор.',
        'operations.5b9fa23e8cc8': '\n'
                                   'ВНИМАНИЕ: база данных будет полностью восстановлена на момент {p0}.\n'
                                   'Все добавленные после этого пользователи, страницы, обращения, настройки и другие изменения базы '
                                   'данных будут потеряны.\n'
                                   'Локальные изменения Git-контролируемых файлов также будут перезаписаны.',
        'operations.1960901e66a3': '\nВведите ОТКАТИТЬ для подтверждения: ',
        'operations.81dd0d75b3c3': 'ОТКАТИТЬ',
        'operations.b4d451cacd72': 'Откат отменён.',
        'operations.efe256475e42': 'Ошибка: {p0}',
        'operations.7e86c0cb69fa': 'Критическая ошибка: {p0}'},
 'en': {'operations.b75044b0b24d': 'Version {p0}',
        'operations.52fa009b1d86': 'Unknown version',
        'operations.00737a1ee006': 'No details.',
        'operations.4990813ca489': 'The backup directory must not be a symbolic link',
        'operations.996ecc76fc9c': 'Could not check Git-tracked files in backup',
        'operations.d1c9dc9ef742': 'The backup directory contains Git-tracked files; update canceled',
        'operations.82d189b90453': 'The backup directory is not ignored by Git; update canceled',
        'operations.c62e61a6d5be': 'Local persistent paths are not ignored by Git: ',
        'operations.eefb7b9a10bb': 'Could not check the standard update conditions',
        'operations.1f49598c4cc9': 'Standard updates are paused until the required condition is met.',
        'operations.37bd9da241d0': '; total={p0}',
        'operations.b127796c96d9': 'PRAGMA quick_check failed',
        'operations.350d39f71d00': 'PRAGMA foreign_key_check found violations: ',
        'operations.a46f80961d55': 'Update did not start: database validation failed. {p0}. Diagnostic snapshot: {p1}',
        'operations.3344cd3b18bf': 'The prepared update snapshot is unavailable',
        'operations.b39144828e30': 'Snapshot is not in the prepared state',
        'operations.6f1e33a25f36': 'The snapshot has no source version information',
        'operations.f0845ebdebb3': 'The current Git commit changed after the snapshot was created; update canceled',
        'operations.62cf21f0f336': 'The prepared snapshot has no database',
        'operations.3126f54e728b': 'The backup and database directories are on different file systems',
        'operations.96b6287cdef6': 'Invalid database section in snapshot',
        'operations.bbb9214d690d': 'No update target specified',
        'operations.129796d09e00': 'The target update commit is unavailable: ',
        'operations.4b963a56d4db': 'Git returned an invalid target commit hash',
        'operations.e8d81ea370f9': 'The target version contains tracked files in local persistent paths: ',
        'operations.47d6d853789d': 'Unsupported update strategy: {p0}',
        'operations.368bd2ecba9b': 'The selected version is already installed',
        'operations.858d69b973cc': 'Tracked files have local changes; safe update canceled',
        'operations.a51f60052bbc': 'A soft update would not be a fast-forward; use a hard reset',
        'operations.6bad1bbfa721': 'Could not enable foreign_keys for the blocking update',
        'operations.6eda627891b0': 'Cannot apply the database atomically: backup and database are on different file systems',
        'operations.8a771ca35cfb': 'Cannot restore the database atomically: backup and database are on different file systems',
        'operations.a675f7011e83': 'Rollback completed: {p0} ({p1}). Database restored to {p2}. The custom_extensions snapshot was '
                                   'restored.',
        'operations.f41929864ed1': 'Rollback failed: {p0}. Recovery is in progress.',
        'operations.cf080ddbe970': 'Rollback failed: {p0}. ',
        'operations.72b3a2b1d311': 'The original code and database were restored automatically.',
        'operations.25d25db5803a': 'The original state could not be restored automatically.',
        'operations.9dc6b796c887': 'The original code and database were restored through emergency recovery.',
        'operations.277b4aa7352f': 'Emergency recovery failed: {p0}',
        'operations.059845dd74ea': 'The new version is on disk. Checking bot startup at commit {p0}. Snapshot: {p1}.',
        'operations.cdc1e418a032': 'The new version did not confirm successful startup within 120 seconds',
        'operations.0194420d146e': 'Update installed successfully: commit {p0}. Migrations and database integrity were checked. Manual '
                                   'rollback snapshot: {p1}.',
        'operations.55a90d417151': 'Update failed: {p0}. Automatic rollback is in progress.',
        'operations.3e0b82551bb4': 'Update failed: {p0}. Restored {p1} ({p2}) automatically; data was preserved. Snapshot: {p3}.',
        'operations.8cce4fa28db7': 'Update failed: {p0}. Automatic rollback failed: {p1}. Snapshot: {p2}.',
        'operations.64513d3572b3': 'Update did not start: {p0}. ',
        'operations.7c07afb06280': 'The current version is still running. ',
        'operations.4ba5c13b64e3': 'Could not confirm that the current version restarted. ',
        'operations.b04684cf27da': 'No rollback points available.',
        'operations.22e43f3adfdb': '\nAvailable rollback points:',
        'operations.d70bd74a46cb': '\nSelect a point [1-{p0}]: ',
        'operations.ed6cb4471b0b': 'Invalid selection.',
        'operations.5b9fa23e8cc8': '\n'
                                   'WARNING: the entire database will be restored to {p0}.\n'
                                   'All users, pages, support requests, settings and other database changes added after that time will be '
                                   'lost.\n'
                                   'Local changes to Git-tracked files will also be overwritten.',
        'operations.1960901e66a3': '\nType ROLLBACK to confirm: ',
        'operations.81dd0d75b3c3': 'ROLLBACK',
        'operations.b4d451cacd72': 'Rollback canceled.',
        'operations.efe256475e42': 'Error: {p0}',
        'operations.7e86c0cb69fa': 'Critical error: {p0}'}}
# END GENERATED OPERATIONS CATALOG


def operation_text(key: str, **values) -> str:
    """Use only stdlib and embedded catalogs, including detached recovery runners."""
    language = 'ru'
    path = _operation_root.get() / 'database/gimnast.db'
    if path.is_file():
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                row = db.execute("SELECT value FROM settings WHERE key='default_locale'").fetchone()
                if row: language = str(row[0]).split('-')[0]
        except sqlite3.Error:
            pass
    return _OPERATION_CATALOGS.get(language, _OPERATION_CATALOGS['en'])[key].format_map(values)


logger = logging.getLogger(__name__)

MANIFEST_FORMAT_VERSION = 1
PRE_UPDATE_DIRNAME = "pre_update"
MANIFEST_FILENAME = "manifest.json"
DATABASE_BACKUP_FILENAME = "gimnast.db"
EXTENSIONS_BACKUP_FILENAME = "custom_extensions.zip"
MIGRATION_CANDIDATE_FILENAME = "migration_candidate.db"
FAILED_MIGRATION_CANDIDATE_FILENAME = "migration_failed.db"
ROLLBACK_RUNNER_FILENAME = "rollback_runner.py"
SERVICE_RUNNER_FILENAME = "service_runner.py"
SERVICE_REQUEST_FILENAME = "service_request.json"
ROLLBACK_RESULT_FILENAME = "rollback_result.json"
UPDATE_RESULT_FILENAME = "update_result.json"
UPDATE_HEALTH_FILENAME = "update_health.json"
OPERATION_LOCK_FILENAME = ".operation.lock"
MAX_ROLLBACK_POINTS = 3
ROLLBACK_RETENTION_DAYS = 7
SERVICE_NAME = "gimnast"
WORKER_SERVICE_NAME = "gimnast-worker"
PERSISTENT_PATHS = (
    "backup/", "config.py", "database/gimnast.db", "database/gimnast.db-wal",
    "database/gimnast.db-shm", "database/gimnast.db.files/", "custom_extensions/", "ui_project/", "web_runtime/", "python_runtime/", "logs/", "venv/",
)
UPDATER_SERVICE_TEMPLATE = "gimnast-updater@"
SERVICE_REQUEST_FORMAT_VERSION = 1
UNKNOWN_RELEASE = "unknown"
UPDATE_STARTUP_TIMEOUT_SECONDS = 120
UPDATE_STABLE_SECONDS = 10
UPDATE_ACTIVATION_TIMEOUT_SECONDS = UPDATE_STARTUP_TIMEOUT_SECONDS + UPDATE_STABLE_SECONDS
UPDATE_WORKER_ACK_TIMEOUT_SECONDS = 45
DATABASE_CHECK_ERROR_LIMIT = 5
ORDERED_UPDATE_MODES = frozenset(
    {
        "admin_regular",
        "admin_blocking",
        "admin_force",
        "admin_force_blocking",
        "installer_update",
    }
)

ELIGIBLE_ROLLBACK_STATUSES = {"applied", "applied_with_errors"}
_RELEASE_PREFIX_RE = re.compile(
    r"^[!?]?\s*Версия\s+([0-9]+(?:\.[0-9]+)*)\b",
    flags=re.IGNORECASE,
)
_SNAPSHOT_ID_RE = re.compile(
    r"^[0-9]{8}T[0-9]{12}Z_[0-9a-f]{8}$",
    flags=re.IGNORECASE,
)


class UpdateRollbackError(RuntimeError):
    """Raised when a snapshot or rollback operation cannot complete safely."""


class DatabaseIntegrityError(UpdateRollbackError):
    """Raised when an SQLite database fails a required integrity check."""


@dataclass(frozen=True)
class PreparedUpdateSnapshot:
    """A verified database snapshot created immediately before an update."""

    snapshot_id: str
    snapshot_dir: Path
    manifest_path: Path
    source_commit: str
    source_release: str


@dataclass(frozen=True)
class RollbackPoint:
    """A validated rollback target exposed to the administrator or installer."""

    snapshot_id: str
    snapshot_dir: Path
    manifest_path: Path
    database_path: Path
    created_at: datetime
    source_release: str
    source_commit: str
    source_short_commit: str
    applied_commit: str
    applied_release: str
    update_mode: str
    extension_archive_path: Path

    @property
    def display_release(self) -> str:
        """Return a human-readable release label."""
        return (
            operation_text('operations.b75044b0b24d', p0=f'{self.source_release}')
            if self.source_release and self.source_release != UNKNOWN_RELEASE
            else operation_text('operations.52fa009b1d86')
        )


@dataclass(frozen=True)
class RollbackExecutionResult:
    """Final result of a rollback worker."""

    success: bool
    message: str
    recovered: bool = False


@dataclass(frozen=True)
class UpdateExecutionResult:
    """Final result of a managed update transaction."""

    success: bool
    message: str
    snapshot_id: str
    rolled_back: bool = False


@dataclass(frozen=True)
class SchedulingResult:
    """Scheduling outcome without stock presentation text.

    Successful updates reference a snapshot; rollbacks reference a systemd unit.
    Failure detail contains diagnostic output, while error_code selects UI copy.
    """

    success: bool
    reference: str = ""
    error_code: str = ""
    detail: str = ""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_datetime(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise UpdateRollbackError("Snapshot creation time is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise UpdateRollbackError("Snapshot creation time is invalid") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _bounded_detail(value: Any, *, limit: int = 1200) -> str:
    """Return a bounded single diagnostic suitable for journals and Telegram."""
    normalized = str(value or operation_text('operations.00737a1ee006')).strip()
    if len(normalized) <= limit:
        return normalized
    return normalized[: max(0, limit - 1)].rstrip() + "…"


def _repository_guard_is_active() -> bool:
    """Return the in-process Yadreno Admin repository-fence state."""
    try:
        from bot.services.yadreno_admin_core_guard import is_repository_guard_active
    except ImportError:
        return False
    return bool(is_repository_guard_active())


def _resolve_project_root(project_root: str | Path | None = None) -> Path:
    root = (
        Path(project_root)
        if project_root is not None
        else Path(__file__).resolve().parents[2]
    )
    root = root.resolve()
    _operation_root.set(root)
    if not (root / ".git").exists():
        raise UpdateRollbackError(f"Git repository is missing: {root}")
    return root


def _pre_update_root(project_root: Path) -> Path:
    return project_root / "backup" / PRE_UPDATE_DIRNAME


def _database_path(project_root: Path) -> Path:
    return project_root / "database" / DATABASE_BACKUP_FILENAME


def _ensure_inside(path: Path, parent: Path) -> Path:
    resolved_path = path.resolve()
    resolved_parent = parent.resolve()
    if resolved_path != resolved_parent and resolved_parent not in resolved_path.parents:
        raise UpdateRollbackError(f"Path escapes the allowed directory: {resolved_path}")
    return resolved_path


def _safe_snapshot_dir(project_root: Path, snapshot_id: str) -> Path:
    if not _SNAPSHOT_ID_RE.fullmatch(snapshot_id or ""):
        raise UpdateRollbackError("Invalid rollback snapshot identifier")
    raw_root = _pre_update_root(project_root)
    if raw_root.is_symlink():
        raise UpdateRollbackError("Pre-update backup root must not be a symbolic link")
    root = _ensure_inside(raw_root, project_root)
    return _ensure_inside(root / snapshot_id, root)


def _run_command(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(args),
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise UpdateRollbackError(f"Command is unavailable: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateRollbackError(
            f"Command timed out after {timeout} seconds: {' '.join(args)}"
        ) from exc


def _run_checked(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout: int = 120,
    stage: str,
) -> str:
    result = _run_command(args, cwd=cwd, timeout=timeout)
    if result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        raise UpdateRollbackError(
            f"{stage} failed (exit {result.returncode}): {output or 'no output'}"
        )
    return (result.stdout + result.stderr).strip()


def _git_output(
    project_root: Path,
    args: Sequence[str],
    *,
    timeout: int = 120,
    stage: str,
) -> str:
    return _run_checked(
        ["git", *args],
        cwd=project_root,
        timeout=timeout,
        stage=stage,
    )


def _validated_backup_root(project_root: Path) -> Path:
    """Return the canonical ignored backup directory or fail closed."""
    raw_root = project_root / "backup"
    if raw_root.is_symlink():
        raise UpdateRollbackError(operation_text('operations.4990813ca489'))
    raw_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_root = _ensure_inside(raw_root, project_root)

    tracked = _run_command(
        ["git", "ls-files", "--", "backup"],
        cwd=project_root,
        timeout=30,
    )
    if tracked.returncode != 0:
        raise UpdateRollbackError(operation_text('operations.996ecc76fc9c'))
    if tracked.stdout.strip():
        raise UpdateRollbackError(
            operation_text('operations.d1c9dc9ef742')
        )

    ignored = _run_command(
        ["git", "check-ignore", "-q", "--", "backup"],
        cwd=project_root,
        timeout=30,
    )
    if ignored.returncode != 0:
        raise UpdateRollbackError(
            operation_text('operations.82d189b90453')
        )
    return backup_root


def _validate_persistent_git_ignores(project_root: Path) -> None:
    """Require every installation-local persistent path to stay Git-ignored."""
    missing: list[str] = []
    for path in PERSISTENT_PATHS:
        ignored = _run_command(
            ["git", "-c", f"core.excludesFile={os.devnull}", "check-ignore", "-q", "--", path],
            cwd=project_root,
            timeout=30,
        )
        if ignored.returncode != 0:
            missing.append(path)
    if missing:
        raise UpdateRollbackError(
            operation_text('operations.c62e61a6d5be') + ", ".join(missing)
        )


def _current_commit(project_root: Path) -> str:
    commit = _git_output(
        project_root,
        ["rev-parse", "HEAD"],
        stage="Resolving current Git commit",
    ).splitlines()[0].strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40,64}", commit):
        raise UpdateRollbackError("Current Git commit has an invalid hash")
    return commit.lower()


def _current_branch(project_root: Path) -> str:
    result = _run_command(
        ["git", "branch", "--show-current"],
        cwd=project_root,
        timeout=30,
    )
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _commit_exists(project_root: Path, commit: str) -> bool:
    result = _run_command(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
        cwd=project_root,
        timeout=30,
    )
    return result.returncode == 0


def _commit_subject(project_root: Path, commit: str) -> str:
    result = _run_command(
        ["git", "show", "-s", "--format=%s", commit],
        cwd=project_root,
        timeout=30,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def _first_blocking_commit_between(
    project_root: Path,
    *,
    source_commit: str,
    target_commit: str,
) -> str | None:
    """Return the first marked commit in update order, if one exists."""
    output = _git_output(
        project_root,
        [
            "log",
            f"{source_commit}..{target_commit}",
            "--format=%H|%s",
            "--reverse",
        ],
        timeout=30,
        stage="Resolving blocking update order",
    )
    for line in output.splitlines():
        commit, separator, subject = line.partition("|")
        if not separator or not subject.strip().startswith("!"):
            continue
        commit = commit.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
            raise UpdateRollbackError("Blocking update has an invalid commit hash")
        return commit
    return None


def _plain_telegram_html(value: str) -> str:
    """Convert the small trusted blocking-message HTML subset for console output."""
    without_tags = re.sub(r"<[^>]+>", "", str(value or ""))
    return html.unescape(without_tags).strip()


def ensure_ordered_update_unblocked() -> None:
    """Fail closed while the installed blocking-update condition is unmet."""
    try:
        from bot.utils.update_block import (
            get_blocked_message,
            is_update_blocked,
            try_unblock,
        )
    except Exception as exc:
        raise UpdateRollbackError(
            operation_text('operations.eefb7b9a10bb')
        ) from exc

    try_unblock()
    if is_update_blocked():
        message = _plain_telegram_html(get_blocked_message())
        raise UpdateRollbackError(
            message or operation_text('operations.1f49598c4cc9')
        )


def _resolve_ordered_update_stage(
    project_root: Path,
    *,
    update_mode: str,
    source_commit: str,
    target_commit: str,
    block_updates: bool,
) -> tuple[str, bool]:
    """Apply the marked-release gate to ordered, non-emergency update modes."""
    if update_mode not in ORDERED_UPDATE_MODES:
        return target_commit, block_updates

    ensure_ordered_update_unblocked()
    blocking_commit = _first_blocking_commit_between(
        project_root,
        source_commit=source_commit,
        target_commit=target_commit,
    )
    if blocking_commit is None:
        return target_commit, block_updates

    logger.info(
        "Ordered update %s stops at blocking commit %s",
        update_mode,
        blocking_commit[:8],
    )
    return blocking_commit, True


def _release_from_subject(subject: str) -> str:
    match = _RELEASE_PREFIX_RE.match((subject or "").strip())
    return match.group(1) if match else UNKNOWN_RELEASE


def get_current_version_identity(
    project_root: str | Path | None = None,
) -> tuple[str, str, str]:
    """Return ``(release, full_commit, short_commit)`` for the live worktree."""
    root = _resolve_project_root(project_root)
    commit = _current_commit(root)
    release = _release_from_subject(_commit_subject(root, commit))
    return release, commit, commit[:8]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _format_foreign_key_errors(rows: Sequence[Sequence[Any]]) -> str:
    details: list[str] = []
    for row in list(rows)[:DATABASE_CHECK_ERROR_LIMIT]:
        values = list(row)
        table = values[0] if len(values) > 0 else "?"
        row_id = values[1] if len(values) > 1 else "?"
        parent = values[2] if len(values) > 2 else "?"
        foreign_key_id = values[3] if len(values) > 3 else "?"
        details.append(
            f"table={table}, rowid={row_id}, parent={parent}, fk={foreign_key_id}"
        )
    suffix = "" if len(rows) <= DATABASE_CHECK_ERROR_LIMIT else operation_text('operations.37bd9da241d0', p0=f'{len(rows)}')
    return "; ".join(details) + suffix


def _check_database_integrity(path: Path) -> None:
    """Validate SQLite structure and all declared foreign keys."""
    if not path.is_file() or path.stat().st_size <= 0:
        raise UpdateRollbackError(f"Database backup is missing or empty: {path}")
    connection: sqlite3.Connection | None = None
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, timeout=30, uri=True)
        quick_rows = connection.execute("PRAGMA quick_check").fetchall()
        foreign_key_rows = connection.execute("PRAGMA foreign_key_check").fetchall()
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'offer_stock'").fetchone():
            from database.db_inventory import validate_stock_integrity
            try:
                validate_stock_integrity(connection)
            except ValueError as exc:
                raise DatabaseIntegrityError("Stock integrity check failed") from exc
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'form_attachments'").fetchone():
            from database.db_form_attachments import validate_form_attachment_integrity

            try:
                validate_form_attachment_integrity(connection)
            except ValueError as exc:
                raise DatabaseIntegrityError("Form attachment integrity check failed") from exc
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'application_files'").fetchone():
            from database.db_files import validate_file_integrity
            try:
                validate_file_integrity(connection, database_path=path)
            except (OSError, ValueError) as exc:
                raise DatabaseIntegrityError('Application attachment integrity check failed') from exc
    except sqlite3.Error as exc:
        raise UpdateRollbackError(f"Cannot validate SQLite backup: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()
    if len(quick_rows) != 1 or quick_rows[0][0] != "ok":
        details = "; ".join(str(row[0]) for row in quick_rows[:DATABASE_CHECK_ERROR_LIMIT])
        raise DatabaseIntegrityError(
            operation_text('operations.b127796c96d9')
            + (f": {details}" if details else "")
        )
    if foreign_key_rows:
        raise DatabaseIntegrityError(
            operation_text('operations.350d39f71d00')
            + _format_foreign_key_errors(foreign_key_rows)
        )


def _copy_database(source_path: Path, destination_path: Path) -> None:
    """Copy SQLite plus immutable files without deciding schema validation policy."""
    if not source_path.is_file():
        raise UpdateRollbackError(f"Bot database is missing: {source_path}")
    from database.file_snapshots import copy_database_snapshot
    copy_database_snapshot(source_path, destination_path)
    if not destination_path.is_file():
        raise UpdateRollbackError("SQLite backup copy was not created")


def _backup_database(source_path: Path, destination_path: Path) -> None:
    """Create a consistent SQLite copy and require full integrity."""
    try:
        _copy_database(source_path, destination_path)
        _check_database_integrity(destination_path)
    except Exception:
        destination_path.unlink(missing_ok=True)
        raise


def _is_generated_extension_artifact(relative: Path) -> bool:
    """Return whether a custom-extension path is disposable runtime state."""
    if any(part in {"__pycache__", ".pytest_cache", ".mypy_cache"} for part in relative.parts):
        return True
    if relative.suffix.casefold() in {".pyc", ".pyo"}:
        return True
    if relative.parts and relative.parts[0] == ".candidates":
        return True
    return any(
        ".candidate-" in part or part.startswith(".validate-")
        for part in relative.parts
    )


def _persistent_extension_files(
    extensions_root: Path,
) -> tuple[bool, list[tuple[Path, Path]]]:
    """Resolve safe persistent extension files for a snapshot."""
    if extensions_root.is_symlink():
        raise UpdateRollbackError("custom_extensions must not be a symbolic link")
    if not extensions_root.exists():
        return False, []
    if not extensions_root.is_dir():
        raise UpdateRollbackError("custom_extensions must be a directory")
    resolved_root = extensions_root.resolve()
    files: list[tuple[Path, Path]] = []
    for raw_path in sorted(extensions_root.rglob("*"), key=lambda item: item.as_posix()):
        if raw_path.is_symlink():
            raise UpdateRollbackError(
                f"Custom-extension snapshot rejects symbolic link: {raw_path}"
            )
        path = raw_path.resolve()
        try:
            relative = path.relative_to(resolved_root)
        except ValueError as exc:
            raise UpdateRollbackError(
                "Custom-extension snapshot path escaped its root"
            ) from exc
        if _is_generated_extension_artifact(relative):
            continue
        if path.is_dir():
            continue
        if not path.is_file():
            raise UpdateRollbackError(
                f"Custom-extension snapshot rejects irregular file: {raw_path}"
            )
        files.append((path, relative))
    return True, files


def _backup_custom_extensions(
    extensions_root: Path,
    archive_path: Path,
) -> dict[str, Any]:
    """Create a verified archive representing persistent extension state."""
    directory_present, files = _persistent_extension_files(extensions_root)
    archive_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive_path.unlink(missing_ok=True)
    try:
        with zipfile.ZipFile(
            archive_path,
            mode="x",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
        ) as bundle:
            for source, relative in files:
                bundle.write(
                    source,
                    arcname=(Path("custom_extensions") / relative).as_posix(),
                )
        metadata = {
            "file": EXTENSIONS_BACKUP_FILENAME,
            "directory_present": directory_present,
            "file_count": len(files),
            "size": archive_path.stat().st_size,
            "sha256": _sha256_file(archive_path),
            "excluded": [
                "caches",
                "generated extension candidates",
            ],
        }
        _verify_extension_archive(archive_path, metadata)
        try:
            archive_path.chmod(0o600)
        except OSError:
            pass
        return metadata
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise


def _verify_extension_archive(path: Path, metadata: dict[str, Any]) -> None:
    """Validate checksum, shape, and paths of an extension snapshot."""
    expected_size = metadata.get("size")
    expected_hash = metadata.get("sha256")
    expected_count = metadata.get("file_count")
    if (
        metadata.get("file") != EXTENSIONS_BACKUP_FILENAME
        or not isinstance(expected_size, int)
        or expected_size <= 0
        or not isinstance(expected_hash, str)
        or not re.fullmatch(r"[0-9a-f]{64}", expected_hash)
        or not isinstance(expected_count, int)
        or expected_count < 0
        or not isinstance(metadata.get("directory_present"), bool)
    ):
        raise UpdateRollbackError("Extension snapshot metadata is invalid")
    if not metadata["directory_present"] and expected_count != 0:
        raise UpdateRollbackError("Absent custom_extensions snapshot cannot contain files")
    if not path.is_file() or path.is_symlink() or path.stat().st_size != expected_size:
        raise UpdateRollbackError("Extension snapshot archive is missing or has a wrong size")
    if _sha256_file(path) != expected_hash:
        raise UpdateRollbackError("Extension snapshot checksum does not match")
    try:
        with zipfile.ZipFile(path, mode="r") as bundle:
            infos = bundle.infolist()
            if bundle.testzip() is not None or len(infos) != expected_count:
                raise UpdateRollbackError("Extension snapshot archive validation failed")
            seen: set[str] = set()
            for info in infos:
                name = info.filename
                pure = Path(name)
                file_type = (info.external_attr >> 16) & 0o170000
                if (
                    info.is_dir()
                    or file_type == stat.S_IFLNK
                    or name in seen
                    or pure.is_absolute()
                    or any(part in {"", ".", ".."} for part in pure.parts)
                    or not pure.parts
                    or pure.parts[0] != "custom_extensions"
                    or len(pure.parts) < 2
                ):
                    raise UpdateRollbackError("Extension snapshot contains an unsafe entry")
                seen.add(name)
    except (OSError, zipfile.BadZipFile) as exc:
        raise UpdateRollbackError(f"Cannot validate extension snapshot: {exc}") from exc


def _new_sibling_temp_path(path: Path) -> Path:
    """Create a unique temporary file beside an atomic-write target."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, raw_path = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    os.close(descriptor)
    return Path(raw_path)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_path = _new_sibling_temp_path(path)
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        try:
            temp_path.chmod(0o600)
        except OSError:
            pass
        os.replace(temp_path, path)
        _fsync_directory(path.parent)
    finally:
        temp_path.unlink(missing_ok=True)


def _fsync_directory(path: Path) -> None:
    """Best-effort durability barrier for an atomic file/directory rename."""
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _registered_updater_unit(snapshot_id: str) -> str:
    """Return the installed systemd template instance for one snapshot."""
    if not _SNAPSHOT_ID_RE.fullmatch(snapshot_id or ""):
        raise UpdateRollbackError("Invalid updater snapshot identifier")
    return f"{UPDATER_SERVICE_TEMPLATE}{snapshot_id}.service"


def _systemd_quote(value: str) -> str:
    """Quote one literal systemd unit argument."""
    if not value or any(character in value for character in ("\x00", "\n", "\r")):
        raise UpdateRollbackError("Invalid value for updater systemd unit")
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("%", "%%")
    )
    return f'"{escaped}"'


def install_registered_updater_service(
    *,
    project_root: str | Path | None = None,
    service_name: str = SERVICE_NAME,
    systemd_directory: str | Path = "/etc/systemd/system",
    python_executable: str | Path | None = None,
) -> Path:
    """Install or refresh the stable updater template and reload systemd."""
    root = _resolve_project_root(project_root)
    # Keep the venv launcher path: resolving its symlink would switch the
    # worker to the system interpreter and install requirements outside venv.
    python_path = Path(python_executable or sys.executable).absolute()
    if not python_path.is_file():
        raise UpdateRollbackError(f"Updater Python executable is missing: {python_path}")

    unit_directory = Path(systemd_directory).resolve()
    unit_directory.mkdir(parents=True, exist_ok=True)
    unit_path = unit_directory / f"{UPDATER_SERVICE_TEMPLATE}.service"
    runner_placeholder = "__YADRENO_SYSTEMD_INSTANCE__"
    runner_path = (
        root
        / "backup"
        / PRE_UPDATE_DIRNAME
        / runner_placeholder
        / SERVICE_RUNNER_FILENAME
    )
    quoted_runner = _systemd_quote(str(runner_path)).replace(
        runner_placeholder,
        "%i",
    )
    content = (
        "[Unit]\n"
        "Description=gimnast managed updater for snapshot %i\n"
        "Wants=network-online.target\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "User=root\n"
        # WorkingDirectory takes a literal path. Argument quoting belongs to ExecStart.
        f"WorkingDirectory={str(root).replace('%', '%%')}\n"
        f"ExecStart={_systemd_quote(str(python_path))} {quoted_runner} "
        f"service-request --project-root {_systemd_quote(str(root))} "
        f"--snapshot-id %i --service-name {_systemd_quote(service_name)}\n"
        "TimeoutStartSec=20min\n"
        "Restart=on-abnormal\n"
        "UMask=0077\n"
        "Environment=PYTHONUNBUFFERED=1\n"
    )

    current_content: str | None = None
    try:
        current_content = unit_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise UpdateRollbackError(f"Cannot read updater systemd unit: {exc}") from exc

    if current_content != content:
        temporary_path = _new_sibling_temp_path(unit_path)
        try:
            with temporary_path.open("w", encoding="utf-8", newline="\n") as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            temporary_path.chmod(0o644)
            os.replace(temporary_path, unit_path)
            _fsync_directory(unit_directory)
        except OSError as exc:
            raise UpdateRollbackError(
                f"Cannot install updater systemd unit: {exc}"
            ) from exc
        finally:
            temporary_path.unlink(missing_ok=True)

    result = _run_command(
        ["systemctl", "daemon-reload"],
        cwd=root,
        timeout=30,
    )
    if result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        raise UpdateRollbackError(output or "systemctl daemon-reload failed")
    return unit_path


def _stage_registered_service_request(
    project_root: Path,
    snapshot_id: str,
    *,
    operation: str,
    admin_id: int,
    **operation_data: Any,
) -> str:
    """Store one request for the installed updater service template."""
    snapshot_dir = _safe_snapshot_dir(project_root, snapshot_id)
    if not snapshot_dir.is_dir():
        raise UpdateRollbackError("Updater snapshot directory is missing")

    runner_path = snapshot_dir / SERVICE_RUNNER_FILENAME
    temp_runner = _new_sibling_temp_path(runner_path)
    try:
        shutil.copy2(Path(__file__).resolve(), temp_runner)
        try:
            temp_runner.chmod(0o700)
        except OSError:
            pass
        os.replace(temp_runner, runner_path)
        _fsync_directory(snapshot_dir)
    finally:
        temp_runner.unlink(missing_ok=True)

    request = dict(operation_data)
    request.update(
        {
            "format_version": SERVICE_REQUEST_FORMAT_VERSION,
            "snapshot_id": snapshot_id,
            "operation": operation,
            "status": "pending",
            "admin_id": int(admin_id),
            "created_at": _isoformat_utc(_utc_now()),
        }
    )
    _atomic_write_json(snapshot_dir / SERVICE_REQUEST_FILENAME, request)
    return _registered_updater_unit(snapshot_id)


def _discard_registered_service_request(
    project_root: Path,
    snapshot_id: str,
) -> None:
    """Remove a request whose systemd start job was not accepted."""
    snapshot_dir = _safe_snapshot_dir(project_root, snapshot_id)
    (snapshot_dir / SERVICE_REQUEST_FILENAME).unlink(missing_ok=True)
    (snapshot_dir / SERVICE_RUNNER_FILENAME).unlink(missing_ok=True)


def _run_registered_service_request(
    snapshot_id: str,
    *,
    project_root: str | Path | None = None,
    service_name: str = SERVICE_NAME,
) -> UpdateExecutionResult | RollbackExecutionResult:
    """Consume one request started by the installed systemd template."""
    root = _resolve_project_root(project_root)
    request_path = _safe_snapshot_dir(root, snapshot_id) / SERVICE_REQUEST_FILENAME
    request = _load_json(request_path)
    if request.get("format_version") != SERVICE_REQUEST_FORMAT_VERSION:
        raise UpdateRollbackError("Unsupported updater service request format")
    if request.get("snapshot_id") != snapshot_id:
        raise UpdateRollbackError("Updater service request snapshot mismatch")
    recovering_customization = request.get("operation") == "customization" and request.get("status") in {"running", "failed", "success"}
    if request.get("status") != "pending" and not recovering_customization:
        raise UpdateRollbackError("Updater service request is not pending")

    operation = request.get("operation")
    if operation not in {"update", "rollback", "customization"}:
        raise UpdateRollbackError("Unsupported updater service operation")
    try:
        admin_id = int(request["admin_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise UpdateRollbackError(
            "Updater service request administrator is invalid"
        ) from exc
    start_delay = request.get("start_delay", 0)
    if not isinstance(start_delay, (int, float)) or isinstance(start_delay, bool):
        raise UpdateRollbackError("Updater service request delay is invalid")

    request["status"] = "running"
    request["started_at"] = _isoformat_utc(_utc_now())
    _atomic_write_json(request_path, request)
    if start_delay > 0:
        time.sleep(min(float(start_delay), 10.0))

    try:
        if operation == "customization":
            from bot.services.customization_maintenance import perform_customization_maintenance
            result = perform_customization_maintenance(snapshot_id, project_root=root, service_name=service_name)
        elif operation == "rollback":
            result: UpdateExecutionResult | RollbackExecutionResult = perform_rollback(
                snapshot_id,
                project_root=root,
                service_name=service_name,
                admin_id=admin_id,
                manage_service=True,
            )
        else:
            target = request.get("target")
            strategy = request.get("strategy")
            clean_untracked = request.get("clean_untracked", False)
            block_updates = request.get("block_updates", False)
            allow_individual_overwrite = request.get(
                "allow_individual_overwrite",
                False,
            )
            if not isinstance(target, str) or not target:
                raise UpdateRollbackError("Updater service target is invalid")
            if strategy not in {"pull", "reset"}:
                raise UpdateRollbackError("Updater service strategy is invalid")
            if (
                not isinstance(clean_untracked, bool)
                or not isinstance(block_updates, bool)
                or not isinstance(allow_individual_overwrite, bool)
            ):
                raise UpdateRollbackError("Updater service flags are invalid")
            result = perform_update_transaction(
                snapshot_id,
                target=target,
                strategy=strategy,
                project_root=root,
                service_name=service_name,
                admin_id=admin_id,
                clean_untracked=clean_untracked,
                block_updates=block_updates,
                allow_individual_overwrite=allow_individual_overwrite,
                manage_service=True,
            )
    except Exception as exc:
        request = _load_json(request_path)
        request["status"] = "failed"
        request["finished_at"] = _isoformat_utc(_utc_now())
        request["error"] = _bounded_detail(exc)
        try:
            _atomic_write_json(request_path, request)
        except Exception:
            logger.exception("Cannot persist failed updater service request")
        raise

    request = _load_json(request_path)
    request["status"] = "success" if result.success else "failed"
    request["finished_at"] = _isoformat_utc(_utc_now())
    request["result"] = _bounded_detail(result.message)
    _atomic_write_json(request_path, request)
    return result


def _load_json(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as source:
            data = json.load(source)
    except (OSError, json.JSONDecodeError) as exc:
        raise UpdateRollbackError(f"Cannot read JSON file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise UpdateRollbackError(f"JSON root must be an object: {path}")
    return data


def _load_manifest(snapshot_dir: Path) -> dict[str, Any]:
    manifest = _load_json(snapshot_dir / MANIFEST_FILENAME)
    if manifest.get("format_version") != MANIFEST_FORMAT_VERSION:
        raise UpdateRollbackError("Unsupported rollback manifest format")
    if manifest.get("kind") != "pre_update":
        raise UpdateRollbackError("Snapshot is not marked as pre_update")
    if manifest.get("snapshot_id") != snapshot_dir.name:
        raise UpdateRollbackError("Snapshot directory and manifest identifiers differ")
    return manifest


def _point_from_manifest(
    project_root: Path,
    snapshot_dir: Path,
    manifest: dict[str, Any],
    *,
    verify_integrity: bool,
) -> RollbackPoint:
    source = manifest.get("source")
    update = manifest.get("update")
    database = manifest.get("database")
    if not isinstance(source, dict) or not isinstance(update, dict) or not isinstance(database, dict):
        raise UpdateRollbackError("Rollback manifest sections are missing")
    if update.get("status") not in ELIGIBLE_ROLLBACK_STATUSES:
        raise UpdateRollbackError("Snapshot update was not applied")

    source_commit = str(source.get("commit") or "").lower()
    source_short = str(source.get("short_commit") or "").lower()
    applied_commit = str(update.get("applied_commit") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{40,64}", source_commit):
        raise UpdateRollbackError("Snapshot source commit is invalid")
    if source_short != source_commit[:8]:
        raise UpdateRollbackError("Snapshot short commit does not match the full commit")
    if not re.fullmatch(r"[0-9a-f]{40,64}", applied_commit):
        raise UpdateRollbackError("Snapshot applied commit is invalid")
    if not _commit_exists(project_root, source_commit):
        raise UpdateRollbackError("Snapshot source commit is unavailable locally")

    database_file = database.get("file")
    if database_file != DATABASE_BACKUP_FILENAME:
        raise UpdateRollbackError("Snapshot database filename is invalid")
    database_path = _ensure_inside(
        snapshot_dir / DATABASE_BACKUP_FILENAME,
        snapshot_dir,
    )
    expected_size = database.get("size")
    expected_hash = database.get("sha256")
    if not isinstance(expected_size, int) or expected_size <= 0:
        raise UpdateRollbackError("Snapshot database size is invalid")
    if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        raise UpdateRollbackError("Snapshot database checksum is invalid")
    if not database_path.is_file() or database_path.stat().st_size != expected_size:
        raise UpdateRollbackError("Snapshot database file is missing or has a wrong size")
    runner_path = _ensure_inside(
        snapshot_dir / ROLLBACK_RUNNER_FILENAME,
        snapshot_dir,
    )
    if not runner_path.is_file() or runner_path.is_symlink():
        raise UpdateRollbackError("Snapshot rollback runner is missing")
    if verify_integrity:
        if _sha256_file(database_path) != expected_hash:
            raise UpdateRollbackError("Snapshot database checksum does not match")
        _check_database_integrity(database_path)

    extensions = manifest.get("extensions")
    if not isinstance(extensions, dict) or not isinstance(manifest.get("web"), dict):
        raise UpdateRollbackError("Rollback manifest requires extension and Web snapshots")
    extension_archive_path = _ensure_inside(
        snapshot_dir / EXTENSIONS_BACKUP_FILENAME,
        snapshot_dir,
    )
    if not isinstance(database.get("captured_at"), str):
        raise UpdateRollbackError("Snapshot database capture time is missing")
    if verify_integrity:
        _verify_extension_archive(extension_archive_path, extensions)
        from web_tools.backup import verify_backup
        verify_backup(snapshot_dir, manifest["web"])
    elif not extension_archive_path.is_file() or extension_archive_path.is_symlink():
        raise UpdateRollbackError("Extension snapshot archive is unavailable")

    return RollbackPoint(
        snapshot_id=snapshot_dir.name,
        snapshot_dir=snapshot_dir,
        manifest_path=snapshot_dir / MANIFEST_FILENAME,
        database_path=database_path,
        created_at=_parse_datetime(database["captured_at"]),
        source_release=str(source.get("release") or UNKNOWN_RELEASE),
        source_commit=source_commit,
        source_short_commit=source_short,
        applied_commit=applied_commit,
        applied_release=str(update.get("applied_release") or UNKNOWN_RELEASE),
        update_mode=str(update.get("mode") or "unknown"),
        extension_archive_path=extension_archive_path,
    )


def create_pre_update_snapshot(
    *,
    update_mode: str,
    requested_target: str | None = None,
    actor: str | None = None,
    project_root: str | Path | None = None,
) -> PreparedUpdateSnapshot:
    """Create and verify a database snapshot before a Git worktree mutation."""
    root = _resolve_project_root(project_root)
    backup_root = _validated_backup_root(root)
    _validate_persistent_git_ignores(root)
    commit = _current_commit(root)
    release = _release_from_subject(_commit_subject(root, commit))
    created_at = _utc_now()
    snapshot_id = (
        created_at.strftime("%Y%m%dT%H%M%S%fZ")
        + "_"
        + commit[:8]
    )
    raw_snapshot_root = backup_root / PRE_UPDATE_DIRNAME
    if raw_snapshot_root.is_symlink():
        raise UpdateRollbackError("Pre-update backup root must not be a symbolic link")
    raw_snapshot_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    snapshot_root = _ensure_inside(raw_snapshot_root, root)
    final_dir = _safe_snapshot_dir(root, snapshot_id)
    temp_dir = _ensure_inside(
        snapshot_root / f".{snapshot_id}.tmp-{os.getpid()}",
        snapshot_root,
    )
    if final_dir.exists() or temp_dir.exists():
        raise UpdateRollbackError("Pre-update snapshot identifier collision")

    temp_dir.mkdir(mode=0o700)
    preflight_error: Exception | None = None
    try:
        backup_path = temp_dir / DATABASE_BACKUP_FILENAME
        database_size: int | None = None
        database_hash: str | None = None
        database_captured_at: str | None = None
        extensions_metadata: dict[str, Any] | None = None
        try:
            _copy_database(_database_path(root), backup_path)
            database_captured_at = _isoformat_utc(_utc_now())
            database_size = backup_path.stat().st_size
            database_hash = _sha256_file(backup_path)
            _check_database_integrity(backup_path)
        except Exception as exc:
            preflight_error = exc
        try:
            extensions_metadata = _backup_custom_extensions(
                root / "custom_extensions",
                temp_dir / EXTENSIONS_BACKUP_FILENAME,
            )
        except Exception as exc:
            if preflight_error is None:
                preflight_error = exc

        from web_tools.backup import backup_local
        web_metadata = backup_local(temp_dir, root)
        from bot.application.python_environment import backup_local as backup_python
        python_metadata = backup_python(temp_dir, root)

        runner_path = temp_dir / ROLLBACK_RUNNER_FILENAME
        shutil.copy2(Path(__file__).resolve(), runner_path)
        try:
            runner_path.chmod(0o700)
        except OSError:
            pass

        manifest = {
            "format_version": MANIFEST_FORMAT_VERSION,
            "kind": "pre_update",
            "snapshot_id": snapshot_id,
            "created_at": _isoformat_utc(created_at),
            "source": {
                "release": release,
                "commit": commit,
                "short_commit": commit[:8],
                "branch": _current_branch(root),
            },
            "update": {
                "mode": str(update_mode or "unknown"),
                "requested_target": requested_target,
                "actor": actor,
                "status": "preflight_failed" if preflight_error else "prepared",
                "applied_at": None,
                "applied_commit": None,
                "applied_release": None,
            },
            "database": {
                "file": DATABASE_BACKUP_FILENAME if backup_path.is_file() else None,
                "size": database_size,
                "sha256": database_hash,
                "captured_at": database_captured_at,
            },
            "extensions": extensions_metadata,
            "web": web_metadata,
            "python": python_metadata,
            "checks": {
                "preflight": "failed" if preflight_error else "passed",
                "preflight_error": str(preflight_error) if preflight_error else None,
                "extensions_backup": (
                    "passed" if extensions_metadata is not None else "failed"
                ),
                "final_preflight": None,
                "migration": None,
                "post_migration": None,
            },
        }
        _atomic_write_json(temp_dir / MANIFEST_FILENAME, manifest)
        os.replace(temp_dir, final_dir)
        _fsync_directory(snapshot_root)
    except Exception:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    if preflight_error is not None:
        raise DatabaseIntegrityError(
            operation_text('operations.a46f80961d55', p0=f'{preflight_error}', p1=f'{snapshot_id}')
        ) from preflight_error

    return PreparedUpdateSnapshot(
        snapshot_id=snapshot_id,
        snapshot_dir=final_dir,
        manifest_path=final_dir / MANIFEST_FILENAME,
        source_commit=commit,
        source_release=release,
    )


def mark_snapshot_applied(
    snapshot_id: str,
    *,
    project_root: str | Path | None = None,
    with_errors: bool = False,
) -> RollbackPoint:
    """Mark a prepared snapshot as an available rollback point."""
    root = _resolve_project_root(project_root)
    snapshot_dir = _safe_snapshot_dir(root, snapshot_id)
    manifest = _load_manifest(snapshot_dir)
    applied_commit = _current_commit(root)
    applied_release = _release_from_subject(_commit_subject(root, applied_commit))
    update = manifest.get("update")
    if not isinstance(update, dict):
        raise UpdateRollbackError("Rollback manifest update section is missing")
    update.update(
        {
            "status": "applied_with_errors" if with_errors else "applied",
            "applied_at": _isoformat_utc(_utc_now()),
            "applied_commit": applied_commit,
            "applied_release": applied_release,
        }
    )
    _atomic_write_json(snapshot_dir / MANIFEST_FILENAME, manifest)
    cleanup_pre_update_snapshots(
        project_root=root,
        retention_days=ROLLBACK_RETENTION_DAYS,
        max_points=MAX_ROLLBACK_POINTS,
    )
    return _point_from_manifest(
        root,
        snapshot_dir,
        manifest,
        verify_integrity=True,
    )


def finalize_snapshot_after_git(
    snapshot: PreparedUpdateSnapshot,
    *,
    git_succeeded: bool,
    project_root: str | Path | None = None,
) -> bool:
    """Finalize a snapshot only when the update changed ``HEAD``."""
    root = _resolve_project_root(project_root)
    current = _current_commit(root)
    if current == snapshot.source_commit:
        discard_prepared_snapshot(snapshot.snapshot_id, project_root=root)
        return False
    mark_snapshot_applied(
        snapshot.snapshot_id,
        project_root=root,
        with_errors=not git_succeeded,
    )
    return True


def discard_prepared_snapshot(
    snapshot_id: str,
    *,
    project_root: str | Path | None = None,
) -> None:
    """Delete a non-applied snapshot after an update attempt changed no code."""
    root = _resolve_project_root(project_root)
    snapshot_dir = _safe_snapshot_dir(root, snapshot_id)
    if snapshot_dir.is_symlink():
        snapshot_dir.unlink(missing_ok=True)
        return
    if snapshot_dir.exists():
        shutil.rmtree(snapshot_dir)


def _load_prepared_snapshot(
    snapshot_id: str,
    *,
    project_root: Path,
) -> PreparedUpdateSnapshot:
    """Load a prepared snapshot before any worktree mutation."""
    snapshot_dir = _safe_snapshot_dir(project_root, snapshot_id)
    if not snapshot_dir.is_dir() or snapshot_dir.is_symlink():
        raise UpdateRollbackError(operation_text('operations.3344cd3b18bf'))
    manifest = _load_manifest(snapshot_dir)
    update = manifest.get("update")
    source = manifest.get("source")
    if not isinstance(update, dict) or update.get("status") != "prepared":
        raise UpdateRollbackError(operation_text('operations.b39144828e30'))
    if not isinstance(source, dict):
        raise UpdateRollbackError(operation_text('operations.6f1e33a25f36'))
    source_commit = str(source.get("commit") or "").lower()
    if source_commit != _current_commit(project_root):
        raise UpdateRollbackError(
            operation_text('operations.f0845ebdebb3')
        )
    database_path = snapshot_dir / DATABASE_BACKUP_FILENAME
    if not database_path.is_file():
        raise UpdateRollbackError(operation_text('operations.62cf21f0f336'))
    _check_database_integrity(database_path)
    return PreparedUpdateSnapshot(
        snapshot_id=snapshot_id,
        snapshot_dir=snapshot_dir,
        manifest_path=snapshot_dir / MANIFEST_FILENAME,
        source_commit=source_commit,
        source_release=str(source.get("release") or UNKNOWN_RELEASE),
    )


def _refresh_pre_update_snapshot(
    snapshot: PreparedUpdateSnapshot,
    *,
    project_root: Path,
) -> None:
    """Refresh the rollback database after the bot service has stopped."""
    live_database = _database_path(project_root)
    final_database = snapshot.snapshot_dir / DATABASE_BACKUP_FILENAME
    temp_database = snapshot.snapshot_dir / f".gimnast.final.{os.getpid()}.db"
    final_extensions = snapshot.snapshot_dir / EXTENSIONS_BACKUP_FILENAME
    temp_extensions = snapshot.snapshot_dir / f".custom_extensions.final.{os.getpid()}.zip"
    temp_database.unlink(missing_ok=True)
    temp_extensions.unlink(missing_ok=True)
    extensions_metadata: dict[str, Any] | None = None
    try:
        _backup_database(live_database, temp_database)
        extensions_metadata = _backup_custom_extensions(
            project_root / "custom_extensions",
            temp_extensions,
        )
        from web_tools.backup import backup_local
        web_metadata = backup_local(snapshot.snapshot_dir, project_root)
        from bot.application.python_environment import backup_local as backup_python
        python_metadata = backup_python(snapshot.snapshot_dir, project_root)
        if temp_database.stat().st_dev != live_database.parent.stat().st_dev:
            raise UpdateRollbackError(
                operation_text('operations.3126f54e728b')
            )
        from database.file_snapshots import copy_snapshot_files, discard_snapshot_files
        copy_snapshot_files(temp_database, final_database)
        os.replace(temp_database, final_database)
        discard_snapshot_files(temp_database)
        os.replace(temp_extensions, final_extensions)
        _fsync_directory(snapshot.snapshot_dir)
    except Exception as exc:
        temp_database.unlink(missing_ok=True)
        temp_extensions.unlink(missing_ok=True)
        manifest = _load_manifest(snapshot.snapshot_dir)
        checks = manifest.setdefault("checks", {})
        if isinstance(checks, dict):
            checks["final_preflight"] = "failed"
            checks["final_preflight_error"] = str(exc)
        _atomic_write_json(snapshot.manifest_path, manifest)
        raise

    manifest = _load_manifest(snapshot.snapshot_dir)
    database = manifest.setdefault("database", {})
    if not isinstance(database, dict):
        raise UpdateRollbackError(operation_text('operations.96b6287cdef6'))
    database.update(
        {
            "file": DATABASE_BACKUP_FILENAME,
            "size": final_database.stat().st_size,
            "sha256": _sha256_file(final_database),
            "captured_at": _isoformat_utc(_utc_now()),
        }
    )
    if extensions_metadata is None:
        raise UpdateRollbackError("Final custom-extension snapshot metadata is missing")
    manifest["extensions"] = extensions_metadata
    manifest["web"] = web_metadata
    manifest["python"] = python_metadata
    checks = manifest.setdefault("checks", {})
    if isinstance(checks, dict):
        checks["final_preflight"] = "passed"
        checks["final_preflight_error"] = None
        checks["extensions_backup"] = "passed"
    _atomic_write_json(snapshot.manifest_path, manifest)


def _record_snapshot_check(
    snapshot_dir: Path,
    name: str,
    *,
    status: str,
    error: str | None = None,
) -> None:
    """Persist one additive update-check result in the snapshot manifest."""
    manifest = _load_manifest(snapshot_dir)
    checks = manifest.setdefault("checks", {})
    if not isinstance(checks, dict):
        checks = {}
        manifest["checks"] = checks
    checks[name] = status
    checks[f"{name}_error"] = error
    _atomic_write_json(snapshot_dir / MANIFEST_FILENAME, manifest)


def list_rollback_points(
    *,
    project_root: str | Path | None = None,
    verify_integrity: bool = True,
    now: datetime | None = None,
) -> list[RollbackPoint]:
    """Return up to three newest valid, non-expired rollback points."""
    root = _resolve_project_root(project_root)
    raw_snapshot_root = _pre_update_root(root)
    if not raw_snapshot_root.is_dir() or raw_snapshot_root.is_symlink():
        return []
    try:
        snapshot_root = _ensure_inside(raw_snapshot_root, root)
    except UpdateRollbackError:
        return []
    cutoff = (now or _utc_now()).astimezone(timezone.utc) - timedelta(
        days=ROLLBACK_RETENTION_DAYS
    )
    current = _current_commit(root)
    points: list[RollbackPoint] = []
    for snapshot_dir in snapshot_root.iterdir():
        if (
            not snapshot_dir.is_dir()
            or snapshot_dir.is_symlink()
            or not _SNAPSHOT_ID_RE.fullmatch(snapshot_dir.name)
        ):
            continue
        try:
            manifest = _load_manifest(snapshot_dir)
            point = _point_from_manifest(
                root,
                snapshot_dir,
                manifest,
                verify_integrity=verify_integrity,
            )
            if point.created_at < cutoff or (
                point.source_commit == current and point.update_mode != "customization"
            ):
                continue
            points.append(point)
        except UpdateRollbackError as exc:
            logger.warning("Skipping invalid rollback snapshot %s: %s", snapshot_dir, exc)
    points.sort(key=lambda item: item.created_at, reverse=True)
    return points[:MAX_ROLLBACK_POINTS]


def get_rollback_point(
    snapshot_id: str,
    *,
    project_root: str | Path | None = None,
    verify_integrity: bool = True,
) -> RollbackPoint:
    """Load and fully validate one rollback point by its opaque identifier."""
    root = _resolve_project_root(project_root)
    snapshot_dir = _safe_snapshot_dir(root, snapshot_id)
    if not snapshot_dir.is_dir() or snapshot_dir.is_symlink():
        raise UpdateRollbackError("Rollback snapshot is unavailable")
    manifest = _load_manifest(snapshot_dir)
    source = manifest.get("source")
    source_commit = (
        str(source.get("commit") or "").lower()
        if isinstance(source, dict)
        else ""
    )
    if (
        re.fullmatch(r"[0-9a-f]{40,64}", source_commit)
        and not _commit_exists(root, source_commit)
    ):
        try:
            _git_output(
                root,
                ["fetch", "origin"],
                timeout=120,
                stage="Fetching rollback commit",
            )
        except UpdateRollbackError:
            pass
    point = _point_from_manifest(
        root,
        snapshot_dir,
        manifest,
        verify_integrity=verify_integrity,
    )
    cutoff = _utc_now() - timedelta(days=ROLLBACK_RETENTION_DAYS)
    if point.created_at < cutoff:
        raise UpdateRollbackError("Rollback snapshot has expired")
    return point


def cleanup_pre_update_snapshots(
    *,
    project_root: str | Path | None = None,
    retention_days: int = ROLLBACK_RETENTION_DAYS,
    max_points: int = MAX_ROLLBACK_POINTS,
    now: datetime | None = None,
) -> int:
    """Delete expired snapshot bundles and applied points beyond the limit."""
    root = _resolve_project_root(project_root)
    raw_snapshot_root = _pre_update_root(root)
    if not raw_snapshot_root.exists():
        return 0
    if raw_snapshot_root.is_symlink():
        logger.error("Pre-update snapshot cleanup refused: root is a symbolic link")
        return 0
    try:
        snapshot_root = _ensure_inside(raw_snapshot_root, root)
    except UpdateRollbackError:
        logger.error("Pre-update snapshot cleanup refused: root escapes project")
        return 0
    cutoff = (now or _utc_now()).astimezone(timezone.utc) - timedelta(
        days=max(0, int(retention_days))
    )
    entries: list[tuple[Path, datetime, bool]] = []
    for snapshot_dir in snapshot_root.iterdir():
        if (
            snapshot_dir.is_dir()
            and not snapshot_dir.is_symlink()
            and (
                snapshot_dir.name.startswith(".rollback-rescue-")
                or ".tmp-" in snapshot_dir.name
            )
        ):
            modified_at = datetime.fromtimestamp(
                snapshot_dir.stat().st_mtime,
                tz=timezone.utc,
            )
            if modified_at < cutoff:
                try:
                    shutil.rmtree(snapshot_dir)
                except OSError as exc:
                    logger.warning(
                        "Cannot remove stale rollback temporary directory %s: %s",
                        snapshot_dir,
                        exc,
                    )
            continue
        if (
            not snapshot_dir.is_dir()
            or snapshot_dir.is_symlink()
            or not _SNAPSHOT_ID_RE.fullmatch(snapshot_dir.name)
        ):
            continue
        created_at: datetime
        eligible = False
        try:
            manifest = _load_manifest(snapshot_dir)
            database = manifest.get("database")
            if not isinstance(database, dict):
                raise UpdateRollbackError("Snapshot database metadata is missing")
            created_at = _parse_datetime(database.get("captured_at"))
            update = manifest.get("update")
            eligible = (
                isinstance(update, dict)
                and update.get("status") in ELIGIBLE_ROLLBACK_STATUSES
            )
        except UpdateRollbackError:
            created_at = datetime.fromtimestamp(
                snapshot_dir.stat().st_mtime,
                tz=timezone.utc,
            )
        entries.append((snapshot_dir, created_at, eligible))

    remove: set[Path] = {
        path for path, created_at, _ in entries if created_at < cutoff
    }
    eligible_entries = sorted(
        (
            (path, created_at)
            for path, created_at, eligible in entries
            if eligible and path not in remove
        ),
        key=lambda item: item[1],
        reverse=True,
    )
    for path, _ in eligible_entries[max(0, int(max_points)) :]:
        remove.add(path)

    removed = 0
    for path in sorted(remove, key=lambda item: item.name):
        try:
            _ensure_inside(path, snapshot_root)
            if path.is_symlink():
                path.unlink(missing_ok=True)
            elif path.exists():
                shutil.rmtree(path)
            removed += 1
            logger.info("Removed pre-update snapshot: %s", path)
        except OSError as exc:
            logger.warning("Cannot remove pre-update snapshot %s: %s", path, exc)

    for filename in (
        ROLLBACK_RESULT_FILENAME,
        UPDATE_RESULT_FILENAME,
        UPDATE_HEALTH_FILENAME,
    ):
        result_path = snapshot_root / filename
        try:
            if (
                result_path.is_file()
                and datetime.fromtimestamp(
                    result_path.stat().st_mtime,
                    tz=timezone.utc,
                )
                < cutoff
            ):
                result_path.unlink()
        except OSError as exc:
            logger.warning("Cannot remove stale operation file %s: %s", result_path, exc)
    return removed


def require_no_pending_service_request(project_root: Path) -> None:
    """The existing service runner admits one operation, without a second queue."""
    if pending_update_health_exists(project_root=project_root):
        raise UpdateRollbackError("A maintenance startup or recovery is still pending")
    for path in _pre_update_root(project_root).glob(f"*/{SERVICE_REQUEST_FILENAME}"):
        request = _load_json(path)
        if request.get("status") in {"pending", "running"} or request.get("maintenance_phase") == "mutating":
            raise UpdateRollbackError("A managed service operation is already pending")


@contextmanager
def update_operation_lock(
    project_root: str | Path | None = None,
    *,
    wait_seconds: float = 0,
) -> Iterator[None]:
    """Serialize update and rollback mutations on Linux production hosts."""
    root = _resolve_project_root(project_root)
    lock_root = _ensure_inside(_pre_update_root(root), root)
    lock_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = lock_root / OPERATION_LOCK_FILENAME
    lock_file = lock_path.open("a+", encoding="utf-8")
    try:
        if os.name == "posix":
            import fcntl

            deadline = time.monotonic() + max(0.0, float(wait_seconds))
            while True:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise UpdateRollbackError(
                            "Another update or rollback operation is already running"
                        ) from exc
                    time.sleep(0.2)
        yield
    finally:
        if os.name == "posix":
            try:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        lock_file.close()


def _systemctl(
    action: str,
    service_name: str,
    *,
    project_root: Path,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = _run_command(
        ["systemctl", action, service_name],
        cwd=project_root,
        timeout=60,
    )
    if check and result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        raise UpdateRollbackError(
            f"systemctl {action} failed: {output or 'no output'}"
        )
    return result


def _runtime_worker_service_name(service_name: str) -> str | None:
    """Return the paired worker unit for the stock production service."""
    return WORKER_SERVICE_NAME if service_name == SERVICE_NAME else None


def _stop_runtime_services(service_name: str, *, project_root: Path) -> None:
    worker_service = _runtime_worker_service_name(service_name)
    if worker_service:
        _systemctl("stop", worker_service, project_root=project_root)
    _systemctl("stop", service_name, project_root=project_root)


def _start_runtime_services(service_name: str, *, project_root: Path) -> None:
    _systemctl("start", service_name, project_root=project_root)
    worker_service = _runtime_worker_service_name(service_name)
    if worker_service:
        _systemctl("start", worker_service, project_root=project_root)


def _wait_for_service(
    service_name: str,
    *,
    project_root: Path,
    timeout_seconds: int = 30,
    stable_seconds: int = 5,
) -> bool:
    deadline = time.monotonic() + timeout_seconds
    stable_since: float | None = None
    while time.monotonic() < deadline:
        result = _systemctl(
            "is-active",
            service_name,
            project_root=project_root,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip() == "active":
            if stable_since is None:
                stable_since = time.monotonic()
            if time.monotonic() - stable_since >= stable_seconds:
                return True
        else:
            stable_since = None
        time.sleep(1)
    return False


def _wait_for_runtime_services(
    service_name: str,
    *,
    project_root: Path,
    timeout_seconds: int = 30,
    stable_seconds: int = 5,
) -> bool:
    if not _wait_for_service(
        service_name,
        project_root=project_root,
        timeout_seconds=timeout_seconds,
        stable_seconds=stable_seconds,
    ):
        return False
    worker_service = _runtime_worker_service_name(service_name)
    if not worker_service:
        return True
    return _wait_for_service(
        worker_service,
        project_root=project_root,
        timeout_seconds=timeout_seconds,
        stable_seconds=stable_seconds,
    )


def _service_main_pid(
    service_name: str,
    *,
    project_root: Path,
) -> int | None:
    result = _run_command(
        ["systemctl", "show", service_name, "--property=MainPID", "--value"],
        cwd=project_root,
        timeout=30,
    )
    if result.returncode != 0:
        return None
    try:
        value = int(result.stdout.strip())
    except ValueError:
        return None
    return value if value > 0 else None


def _wait_for_update_health(
    service_name: str,
    *,
    project_root: Path,
    snapshot_id: str,
    target_commit: str,
    timeout_seconds: int = UPDATE_STARTUP_TIMEOUT_SECONDS,
    stable_seconds: int = UPDATE_STABLE_SECONDS,
) -> bool:
    """Wait for paired application acknowledgements and stable service PIDs."""
    deadline = time.monotonic() + max(1, timeout_seconds)
    stable_since: float | None = None
    stable_identity: tuple[int, int] | None = None
    health_path = _update_health_path(project_root)
    while time.monotonic() < deadline:
        active = _systemctl(
            "is-active",
            service_name,
            project_root=project_root,
            check=False,
        )
        if active.returncode != 0 or active.stdout.strip() != "active":
            stable_since = None
            stable_identity = None
            time.sleep(1)
            continue
        worker_service = _runtime_worker_service_name(service_name)
        if worker_service:
            worker_active = _systemctl(
                "is-active",
                worker_service,
                project_root=project_root,
                check=False,
            )
            if (
                worker_active.returncode != 0
                or worker_active.stdout.strip() != "active"
            ):
                stable_since = None
                stable_identity = None
                time.sleep(1)
                continue
        try:
            payload = _load_json(health_path)
        except UpdateRollbackError:
            stable_since = None
            stable_identity = None
            time.sleep(1)
            continue
        ready_pid = payload.get("pid")
        try:
            ready_pid = int(ready_pid)
        except (TypeError, ValueError):
            ready_pid = 0
        worker_ready_pid = payload.get("worker_pid")
        try:
            worker_ready_pid = int(worker_ready_pid)
        except (TypeError, ValueError):
            worker_ready_pid = 0
        ready = (
            payload.get("status") == "ready"
            and payload.get("snapshot_id") == snapshot_id
            and str(payload.get("target_commit") or "").lower() == target_commit.lower()
            and ready_pid > 0
            and _service_main_pid(service_name, project_root=project_root) == ready_pid
        )
        if ready and worker_service:
            ready = (
                worker_ready_pid > 0
                and str(payload.get("worker_target_commit") or "").lower()
                == target_commit.lower()
                and _service_main_pid(
                    worker_service,
                    project_root=project_root,
                )
                == worker_ready_pid
            )
        if not ready:
            stable_since = None
            stable_identity = None
            time.sleep(1)
            continue
        current_identity = (ready_pid, worker_ready_pid if worker_service else 0)
        if stable_since is None or stable_identity != current_identity:
            stable_since = time.monotonic()
            stable_identity = current_identity
        if time.monotonic() - stable_since >= stable_seconds:
            return True
        time.sleep(1)
    return False


def _resolve_update_target(project_root: Path, target: str) -> str:
    """Fetch and resolve an update target without changing the worktree."""
    target = str(target or "").strip()
    if not target:
        raise UpdateRollbackError(operation_text('operations.bbb9214d690d'))
    fetch = _run_command(
        ["git", "fetch", "origin"],
        cwd=project_root,
        timeout=120,
    )
    resolved = _run_command(
        ["git", "rev-parse", "--verify", f"{target}^{{commit}}"],
        cwd=project_root,
        timeout=30,
    )
    if resolved.returncode != 0:
        fetch_error = (fetch.stdout + fetch.stderr).strip()
        resolve_error = (resolved.stdout + resolved.stderr).strip()
        raise UpdateRollbackError(
            operation_text('operations.129796d09e00')
            + (resolve_error or fetch_error or target)
        )
    commit = resolved.stdout.splitlines()[0].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise UpdateRollbackError(operation_text('operations.4b963a56d4db'))
    return commit


def _installation_settings(project_root: Path) -> dict[str, str]:
    """Read only build-mode facts from SQLite without importing target code."""
    database_path = _database_path(project_root)
    if not database_path.is_file():
        return {}
    keys = (
        "yadreno_admin_installation_mode",
        "yadreno_admin_base_commit",
        "yadreno_admin_base_release",
    )
    try:
        connection = sqlite3.connect(
            database_path.resolve().as_uri() + "?mode=ro",
            timeout=10,
            uri=True,
        )
        try:
            has_settings = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'"
            ).fetchone()
            if not has_settings:
                return {}
            placeholders = ",".join("?" for _ in keys)
            rows = connection.execute(
                f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
                keys,
            ).fetchall()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise UpdateRollbackError(
            f"Cannot determine installation build mode from SQLite: {exc}"
        ) from exc
    return {str(key): str(value or "") for key, value in rows}


def get_installation_update_policy(
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return a bounded standard/individual update decision and Git status."""
    root = _resolve_project_root(project_root)
    settings = _installation_settings(root)
    head = _current_commit(root)
    status = _run_command(
        ["git", "status", "--porcelain=v1", "--untracked-files=normal"],
        cwd=root,
        timeout=30,
    )
    if status.returncode != 0:
        raise UpdateRollbackError("Cannot determine Git-visible installation changes")
    status_lines = [
        " ".join(line.replace("\x00", "").split())[:240]
        for line in status.stdout.splitlines()
        if line.strip()
    ]
    stored_mode = settings.get("yadreno_admin_installation_mode", "").strip().casefold()
    base_commit = settings.get("yadreno_admin_base_commit", "").strip().casefold()
    reasons: list[str] = []
    if stored_mode and stored_mode != "standard":
        reasons.append("installation is permanently marked individual")
    if status_lines:
        reasons.append(f"Git-visible worktree changes: {len(status_lines)}")
    if re.fullmatch(r"[0-9a-f]{40,64}", base_commit) and base_commit != head:
        reasons.append(f"HEAD differs from base commit {base_commit[:12]}")
    return {
        "mode": "individual" if reasons else "standard",
        "individual": bool(reasons),
        "head": head,
        "base_commit": base_commit or None,
        "base_release": settings.get("yadreno_admin_base_release") or None,
        "stored_mode": stored_mode or None,
        "reasons": reasons,
        "status_count": len(status_lines),
        "status_preview": status_lines[:8],
        "status_truncated": len(status_lines) > 8,
    }


def _require_individual_update_consent(
    project_root: Path,
    *,
    strategy: str,
    allow_individual_overwrite: bool,
) -> dict[str, Any]:
    policy = get_installation_update_policy(project_root)
    if not policy["individual"]:
        return policy
    if allow_individual_overwrite and strategy == "reset":
        return policy
    detail = "; ".join(policy["reasons"])
    preview = ", ".join(policy["status_preview"])
    if preview:
        detail += f". Git status: {preview}"
    raise UpdateRollbackError(
        "Individual build detected; a regular update cannot overwrite it silently. "
        f"{detail}. Cancel the update or use the explicitly confirmed destructive "
        "reset; the source Git commit is recorded and database/custom_extensions are copied before mutation. "
        "Uncommitted core edits are overwritten and cannot be recovered from this snapshot."
    )


def validate_persistent_target(project_root: Path, target_commit: str) -> None:
    """Check target files and ignore rules without changing the live checkout."""
    tracked_protected = _run_checked(
        [
            "git",
            "ls-tree",
            "-r",
            "--name-only",
            target_commit,
            "--",
            *(path.rstrip("/") for path in PERSISTENT_PATHS),
        ],
        cwd=project_root,
        timeout=30,
        stage="Checking target persistent-path boundary",
    )
    if tracked_protected.strip():
        raise UpdateRollbackError(
            operation_text('operations.e8d81ea370f9')
            + ", ".join(tracked_protected.splitlines()[:5])
        )
    tree = _git_output(project_root, ["ls-tree", "-rz", target_commit], stage="Reading target ignore files")
    with tempfile.TemporaryDirectory(prefix="gimnast-target-ignores-") as temporary:
        probe_root = Path(temporary).resolve()
        _run_checked(["git", "init", "--quiet", "--template=", str(probe_root)],
                     cwd=probe_root, stage="Preparing target ignore check")
        for record in tree.split("\0"):
            if not record:
                continue
            metadata, relative = record.split("\t", 1)
            if Path(relative).name != ".gitignore":
                continue
            mode, kind, object_id = metadata.split()
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise UpdateRollbackError("Target ignore file must be a regular file")
            content = _run_command(["git", "cat-file", "blob", object_id], cwd=project_root)
            if content.returncode != 0:
                raise UpdateRollbackError("Cannot read target ignore rules")
            destination = _ensure_inside(probe_root / relative, probe_root)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content.stdout, encoding="utf-8")
        _validate_persistent_git_ignores(probe_root)


def _validate_update_strategy(
    project_root: Path,
    *,
    source_commit: str,
    target_commit: str,
    strategy: str,
) -> None:
    if strategy not in {"pull", "reset"}:
        raise UpdateRollbackError(operation_text('operations.47d6d853789d', p0=f'{strategy}'))
    if source_commit == target_commit:
        raise UpdateRollbackError(operation_text('operations.368bd2ecba9b'))
    validate_persistent_target(project_root, target_commit)
    if strategy == "pull":
        status = _run_checked(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=project_root,
            timeout=30,
            stage="Checking Git worktree",
        )
        if status.strip():
            raise UpdateRollbackError(
                operation_text('operations.858d69b973cc')
            )
        ancestor = _run_command(
            ["git", "merge-base", "--is-ancestor", source_commit, target_commit],
            cwd=project_root,
            timeout=30,
        )
        if ancestor.returncode != 0:
            raise UpdateRollbackError(
                operation_text('operations.a51f60052bbc')
            )


def _apply_git_target(
    project_root: Path,
    *,
    target_commit: str,
    clean_untracked: bool,
) -> None:
    _git_output(
        project_root,
        ["reset", "--hard", target_commit],
        stage="Applying target Git commit",
    )
    if clean_untracked:
        _git_output(
            project_root,
            [
                "clean",
                "-fd",
                "-e",
                "backup/",
                "-e",
                "config.py",
                "-e",
                "custom_extensions/",
                "-e",
                "ui_project/",
                "-e",
                "web_runtime/",
                "python_runtime/",
                "-e",
                "database/gimnast.db",
                "-e",
                "database/gimnast.db-wal",
                "-e",
                "database/gimnast.db-shm",
                "-e",
                "database/gimnast.db.files/",
                "-e",
                "logs/",
                "-e",
                "venv/",
            ],
            stage="Cleaning untracked project files",
        )
    _validated_backup_root(project_root)
    _validate_persistent_git_ignores(project_root)


def _create_migration_candidate(
    snapshot: PreparedUpdateSnapshot,
) -> Path:
    candidate = snapshot.snapshot_dir / MIGRATION_CANDIDATE_FILENAME
    failed_candidate = snapshot.snapshot_dir / FAILED_MIGRATION_CANDIDATE_FILENAME
    for database_path in (candidate, failed_candidate):
        database_path.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(str(database_path) + suffix).unlink(missing_ok=True)
    _backup_database(
        snapshot.snapshot_dir / DATABASE_BACKUP_FILENAME,
        candidate,
    )
    return candidate


def _set_candidate_update_block(candidate: Path) -> None:
    """Persist the marked-release block without leaving a live connection."""
    connection = sqlite3.connect(str(candidate), timeout=30)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        foreign_keys_row = connection.execute("PRAGMA foreign_keys").fetchone()
        if not foreign_keys_row or foreign_keys_row[0] != 1:
            raise UpdateRollbackError(
                operation_text('operations.6bad1bbfa721')
            )
        connection.execute(
            "INSERT INTO settings (key, value) VALUES ('update_blocked', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _require_single_file_candidate(candidate: Path, *, stage: str) -> None:
    """Reject WAL state that would make atomic main-file promotion unsafe."""
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(candidate) + suffix)
        if not sidecar.exists():
            continue
        size = sidecar.stat().st_size
        if size > 0:
            raise UpdateRollbackError(
                f"{stage}: candidate sidecar remains non-empty: "
                f"{sidecar.name}={size} bytes"
            )
        sidecar.unlink(missing_ok=True)


def _retain_failed_migration_candidate(candidate: Path, failed_candidate: Path) -> None:
    """Best-effort retention of the candidate and any diagnostic WAL sidecars."""
    for suffix in ("", "-wal", "-shm"):
        source = Path(str(candidate) + suffix)
        destination = Path(str(failed_candidate) + suffix)
        try:
            if source.exists():
                os.replace(source, destination)
        except OSError:
            pass


def _run_candidate_migrations(
    *,
    project_root: Path,
    snapshot: PreparedUpdateSnapshot,
    block_updates: bool,
) -> Path:
    candidate = _create_migration_candidate(snapshot)
    try:
        _run_checked(
            [
                _selected_python(project_root),
                "-m",
                "database.migration_runner",
                "--project-root",
                str(project_root),
                "--database",
                str(candidate),
            ],
            cwd=project_root,
            timeout=900,
            stage="Running database migrations on candidate",
        )
        if block_updates:
            _set_candidate_update_block(candidate)
        _require_single_file_candidate(
            candidate,
            stage="Post-migration WAL finalization",
        )
        _check_database_integrity(candidate)
        _record_snapshot_check(
            snapshot.snapshot_dir,
            "migration",
            status="passed",
        )
        _record_snapshot_check(
            snapshot.snapshot_dir,
            "post_migration",
            status="passed",
        )
        return candidate
    except Exception as exc:
        _record_snapshot_check(
            snapshot.snapshot_dir,
            "migration",
            status="failed",
            error=str(exc),
        )
        failed_candidate = snapshot.snapshot_dir / FAILED_MIGRATION_CANDIDATE_FILENAME
        _retain_failed_migration_candidate(candidate, failed_candidate)
        raise


def _promote_database_candidate(
    candidate: Path,
    destination: Path,
) -> None:
    """Atomically promote a fully validated candidate to the live database."""
    _require_single_file_candidate(
        candidate,
        stage="Database candidate promotion",
    )
    _check_database_integrity(candidate)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if candidate.stat().st_dev != destination.parent.stat().st_dev:
        raise UpdateRollbackError(
            operation_text('operations.6eda627891b0')
        )
    for suffix in ("-wal", "-shm"):
        Path(str(destination) + suffix).unlink(missing_ok=True)
    from database.file_snapshots import copy_snapshot_files, discard_snapshot_files
    copy_snapshot_files(candidate, destination)
    os.replace(candidate, destination)
    discard_snapshot_files(candidate)
    _fsync_directory(destination.parent)


def _advance_standard_installation_baseline(
    candidate: Path,
    *,
    target_commit: str,
    target_release: str,
) -> None:
    """Keep a successful stock update classified as the new standard base."""
    connection = sqlite3.connect(str(candidate), timeout=30)
    try:
        has_settings = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'"
        ).fetchone()
        if not has_settings:
            return
        values = {
            "yadreno_admin_installation_mode": "standard",
            "yadreno_admin_base_commit": target_commit,
            "yadreno_admin_base_release": target_release,
            "yadreno_admin_installation_validation_status": (
                "pending_private_inspection_after_update"
            ),
            "yadreno_admin_installation_validation_at": _isoformat_utc(_utc_now()),
        }
        connection.executemany(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            values.items(),
        )
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    _require_single_file_candidate(
        candidate,
        stage="Standard-build baseline finalization",
    )
    _check_database_integrity(candidate)


def _selected_python(project_root):
    from bot.application.python_environment import selected_python
    return selected_python(project_root)


def _install_requirements(project_root: Path) -> None:
    from bot.application.python_environment import prepare_environment, platform_requirements, activate_environment, selected_python
    reference = prepare_environment(project_root, platform_requirements(project_root))
    activate_environment(project_root, reference)
    if (project_root / 'web_tools/distribution.py').is_file():
        _run_checked(
            [selected_python(project_root), '-m', 'web_tools.distribution', 'verify'],
            cwd=project_root, timeout=60, stage='Verifying shipped web artifacts',
        )


def _check_extension_compatibility(
    project_root: Path,
    snapshot: PreparedUpdateSnapshot,
) -> dict[str, Any]:
    """Run the target release's static extension compatibility contract."""
    _, extension_files = _persistent_extension_files(
        project_root / "custom_extensions"
    )
    if not extension_files:
        report: dict[str, Any] = {
            "ok": True,
            "directory_status": (
                "empty" if (project_root / "custom_extensions").is_dir() else "missing"
            ),
            "checked": 0,
            "errors": [],
        }
    else:
        checker = project_root / "bot" / "extensions" / "compatibility_check.py"
        if not checker.is_file():
            raise UpdateRollbackError(
                "Target release cannot verify retained custom_extensions compatibility"
            )
        completed = _run_command(
            [
                _selected_python(project_root),
                "-m",
                "bot.extensions.compatibility_check",
                "--extensions-dir",
                str(project_root / "custom_extensions"),
            ],
            cwd=project_root,
            timeout=180,
        )
        output_lines = [line for line in completed.stdout.splitlines() if line.strip()]
        try:
            report = json.loads(output_lines[-1]) if output_lines else {}
        except (IndexError, json.JSONDecodeError) as exc:
            raise UpdateRollbackError(
                "Target extension compatibility check returned invalid output"
            ) from exc
        if not isinstance(report, dict) or not isinstance(report.get("ok"), bool):
            raise UpdateRollbackError(
                "Target extension compatibility report has an invalid schema"
            )
        if completed.returncode != 0 or not report["ok"]:
            errors = report.get("errors")
            detail = _bounded_detail(errors, limit=800)
            _record_snapshot_check(
                snapshot.snapshot_dir,
                "extension_compatibility",
                status="failed",
                error=detail,
            )
            raise UpdateRollbackError(
                "Retained custom_extensions are incompatible with the target release: "
                + detail
            )

    manifest = _load_manifest(snapshot.snapshot_dir)
    compatibility = manifest.setdefault("compatibility", {})
    if not isinstance(compatibility, dict):
        compatibility = {}
        manifest["compatibility"] = compatibility
    compatibility["extensions"] = report
    checks = manifest.setdefault("checks", {})
    if isinstance(checks, dict):
        checks["extension_compatibility"] = "passed"
        checks["extension_compatibility_error"] = None
    _atomic_write_json(snapshot.manifest_path, manifest)
    return report


def _restore_database_atomically(source: Path, destination: Path) -> None:
    _check_database_integrity(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    current_mode: int | None = None
    try:
        current_mode = destination.stat().st_mode & 0o777
    except OSError:
        pass
    file_descriptor, temp_name = tempfile.mkstemp(
        prefix=".gimnast.rollback.",
        suffix=".db",
        dir=str(source.parent),
    )
    os.close(file_descriptor)
    temp_path = Path(temp_name)
    try:
        _copy_database(source, temp_path)
        _check_database_integrity(temp_path)
        if temp_path.stat().st_dev != destination.parent.stat().st_dev:
            raise UpdateRollbackError(
                operation_text('operations.8a771ca35cfb')
            )
        if current_mode is not None:
            temp_path.chmod(current_mode)
        for suffix in ("-wal", "-shm"):
            Path(str(destination) + suffix).unlink(missing_ok=True)
        from database.file_snapshots import copy_snapshot_files
        copy_snapshot_files(temp_path, destination)
        os.replace(temp_path, destination)
    finally:
        temp_path.unlink(missing_ok=True)
        from database.file_snapshots import discard_snapshot_files
        discard_snapshot_files(temp_path)


def _remove_local_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _restore_custom_extensions_atomically(
    archive_path: Path,
    metadata: dict[str, Any],
    *,
    project_root: Path,
) -> None:
    """Restore one verified extension snapshot with local failure recovery."""
    _verify_extension_archive(archive_path, metadata)
    target = _ensure_inside(project_root / "custom_extensions", project_root)
    if target.is_symlink():
        raise UpdateRollbackError("custom_extensions must not be a symbolic link")

    staging_parent = _pre_update_root(project_root)
    staging_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging_root = Path(
        tempfile.mkdtemp(prefix=".extensions-restore-", dir=staging_parent)
    ).resolve()
    _ensure_inside(staging_root, staging_parent)
    payload_root = staging_root / "payload"
    previous_root = staging_root / "previous"
    directory_present = bool(metadata["directory_present"])
    if directory_present:
        payload_root.mkdir(mode=0o700)

    previous_moved = False
    promoted = False
    try:
        with zipfile.ZipFile(archive_path, mode="r") as bundle:
            for info in bundle.infolist():
                relative = Path(*Path(info.filename).parts[1:])
                destination = _ensure_inside(payload_root / relative, payload_root)
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with bundle.open(info, mode="r") as source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)

        if target.exists():
            if not target.is_dir():
                raise UpdateRollbackError("custom_extensions must be a directory")
            os.replace(target, previous_root)
            previous_moved = True
        if directory_present:
            os.replace(payload_root, target)
            promoted = True
        _fsync_directory(project_root)
        if previous_moved:
            shutil.rmtree(previous_root)
    except Exception:
        if promoted and target.exists():
            _remove_local_path(target)
        if previous_moved and previous_root.exists():
            os.replace(previous_root, target)
            _fsync_directory(project_root)
        raise
    finally:
        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)


def _restore_snapshot_files(snapshot_dir: Path, project_root: Path) -> None:
    """Restore the complete Web and extension snapshot."""
    manifest = _load_manifest(snapshot_dir)
    metadata = manifest.get("extensions")
    if not isinstance(metadata, dict) or not isinstance(manifest.get("web"), dict):
        raise UpdateRollbackError("Rollback manifest requires extension and Web snapshots")
    from web_tools.backup import restore_local
    restore_local(snapshot_dir, manifest["web"], project_root)
    from bot.application.python_environment import restore_local as restore_python
    restore_python(snapshot_dir, manifest["python"], project_root)
    archive = _ensure_inside(snapshot_dir / EXTENSIONS_BACKUP_FILENAME, snapshot_dir)
    _restore_custom_extensions_atomically(
        archive,
        metadata,
        project_root=project_root,
    )


def _rollback_result_path(project_root: Path) -> Path:
    return _pre_update_root(project_root) / ROLLBACK_RESULT_FILENAME


def _update_result_path(project_root: Path) -> Path:
    return _pre_update_root(project_root) / UPDATE_RESULT_FILENAME


def _update_health_path(project_root: Path) -> Path:
    return _pre_update_root(project_root) / UPDATE_HEALTH_FILENAME


def _write_update_result(
    project_root: Path,
    *,
    admin_id: int | None,
    status: str,
    message: str,
    snapshot_id: str,
    target_commit: str | None = None,
    operation: str = "update",
    artifact_path: str | None = None,
    bundle_error: str | None = None,
) -> None:
    """Write a durable update result consumed by the restored/new bot."""
    _atomic_write_json(
        _update_result_path(project_root),
        {
            "format_version": 1,
            "created_at": _isoformat_utc(_utc_now()),
            "admin_id": int(admin_id) if admin_id is not None else None,
            "status": status,
            "message": str(message),
            "snapshot_id": snapshot_id,
            "target_commit": target_commit,
            "operation": operation,
            "artifact_path": artifact_path,
            "bundle_error": bundle_error,
        },
    )


def _try_write_update_result(
    project_root: Path,
    **kwargs: Any,
) -> bool:
    """Persist a notification without letting delivery metadata block recovery."""
    try:
        _write_update_result(project_root, **kwargs)
        return True
    except Exception:
        logger.exception("Cannot persist managed-update result")
        return False


def _prepare_update_health(
    project_root: Path,
    *,
    snapshot_id: str,
    target_commit: str,
    required_extensions: list[dict[str, Any]] | None = None,
    refresh_application_environment: bool = False,
) -> None:
    _atomic_write_json(
        _update_health_path(project_root),
        {
            "format_version": 2,
            "snapshot_id": snapshot_id,
            "target_commit": target_commit,
            "status": "pending",
            "pid": None,
            "ready_at": None,
            "worker_pid": None,
            "worker_ready_at": None,
            "worker_target_commit": None,
            **({"required_extensions": required_extensions} if required_extensions is not None else {}),
            **({"refresh_application_environment": True} if refresh_application_environment else {}),
        },
    )


def pending_update_health_exists(
    *,
    project_root: str | Path | None = None,
) -> bool:
    """Return whether startup is currently owned by a managed update worker."""
    try:
        root = _resolve_project_root(project_root)
    except UpdateRollbackError:
        return False
    path = _update_health_path(root)
    if not path.is_file():
        return False
    try:
        return _load_json(path).get("status") != "accepted"
    except UpdateRollbackError:
        return True


def acknowledge_pending_update(
    *,
    project_root: str | Path | None = None,
    worker_timeout_seconds: float = UPDATE_WORKER_ACK_TIMEOUT_SECONDS,
) -> bool:
    """Acknowledge target startup only after the target worker is also ready."""
    try:
        root = _resolve_project_root(project_root)
    except UpdateRollbackError:
        return False
    health_path = _update_health_path(root)
    if not health_path.is_file():
        return False
    try:
        current_commit = _current_commit(root)
        deadline = time.monotonic() + max(0.0, float(worker_timeout_seconds))
        while True:
            payload = _load_json(health_path)
            target_commit = str(payload.get("target_commit") or "").lower()
            if target_commit != current_commit:
                return False
            if payload.get("status") == "accepted":
                return True
            worker_commit = str(
                payload.get("worker_target_commit") or ""
            ).lower()
            try:
                worker_pid = int(payload.get("worker_pid") or 0)
            except (TypeError, ValueError):
                worker_pid = 0
            if worker_commit == current_commit and worker_pid > 0:
                break
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
        payload.update(
            {
                "status": "ready",
                "pid": os.getpid(),
                "ready_at": _isoformat_utc(_utc_now()),
            }
        )
        _atomic_write_json(health_path, payload)
        return True
    except Exception:
        logger.exception("Cannot acknowledge pending managed update")
        return False


def acknowledge_pending_update_worker(
    *,
    project_root: str | Path | None = None,
) -> bool:
    """Record that the target worker completed its own startup boundary."""
    try:
        root = _resolve_project_root(project_root)
    except UpdateRollbackError:
        return False
    health_path = _update_health_path(root)
    if not health_path.is_file():
        return False
    try:
        payload = _load_json(health_path)
        current_commit = _current_commit(root)
        if str(payload.get("target_commit") or "").lower() != current_commit:
            return False
        if payload.get("status") == "accepted":
            return True
        payload.update(
            {
                "worker_pid": os.getpid(),
                "worker_ready_at": _isoformat_utc(_utc_now()),
                "worker_target_commit": current_commit,
            }
        )
        _atomic_write_json(health_path, payload)
        return True
    except Exception:
        logger.exception("Cannot acknowledge pending managed-update worker")
        return False


def _accept_update_health(
    project_root: Path,
    *,
    snapshot_id: str,
    target_commit: str,
) -> None:
    """Release the initialized bot only after the paired stability window."""
    health_path = _update_health_path(project_root)
    payload = _load_json(health_path)
    if (
        payload.get("status") != "ready"
        or payload.get("snapshot_id") != snapshot_id
        or str(payload.get("target_commit") or "").lower() != target_commit.lower()
    ):
        raise UpdateRollbackError("Update health acknowledgement changed unexpectedly")
    payload.update(
        {
            "status": "accepted",
            "accepted_at": _isoformat_utc(_utc_now()),
        }
    )
    _atomic_write_json(health_path, payload)


async def wait_for_pending_update_acceptance(
    *,
    project_root: str | Path | None = None,
    timeout_seconds: int = UPDATE_ACTIVATION_TIMEOUT_SECONDS,
    worker: bool = False,
) -> bool:
    """Keep business work closed; only the updater replaces the shared receipt."""
    try:
        root = _resolve_project_root(project_root)
    except UpdateRollbackError:
        return False
    health_path = _update_health_path(root)
    try:
        current_commit = _current_commit(root)
    except UpdateRollbackError:
        return False
    deadline = time.monotonic() + max(1, int(timeout_seconds))
    while time.monotonic() < deadline:
        if not health_path.is_file():
            return False
        try:
            payload = _load_json(health_path)
            accepted = (
                payload.get("status") == "accepted"
                and str(payload.get("target_commit") or "").lower()
                == current_commit
                and payload.get("worker_pid" if worker else "pid") == os.getpid()
            )
        except Exception:
            logger.exception("Cannot read managed-update activation gate")
            accepted = False
        if accepted:
            return True
        await asyncio.sleep(0.2)
    return False


def _clear_update_health_after_stop(project_root: Path, service_name: str, *, manage_service: bool) -> None:
    """Keep admission closed until all candidate runtimes have stopped."""
    if manage_service and pending_update_health_exists(project_root=project_root):
        _stop_runtime_services(service_name, project_root=project_root)
    _update_health_path(project_root).unlink(missing_ok=True)


def _write_rollback_result(
    project_root: Path,
    *,
    admin_id: int | None,
    status: str,
    message: str,
    snapshot_id: str,
) -> None:
    if admin_id is None:
        return
    _atomic_write_json(
        _rollback_result_path(project_root),
        {
            "format_version": 1,
            "created_at": _isoformat_utc(_utc_now()),
            "admin_id": int(admin_id),
            "status": status,
            "message": str(message),
            "snapshot_id": snapshot_id,
        },
    )


def _prepare_rescue_snapshot(project_root: Path, current_commit: str) -> Path:
    rescue_root = Path(
        tempfile.mkdtemp(
            prefix=".rollback-rescue-",
            dir=str(_pre_update_root(project_root)),
        )
    )
    try:
        _backup_database(
            _database_path(project_root),
            rescue_root / DATABASE_BACKUP_FILENAME,
        )
        extensions = _backup_custom_extensions(
            project_root / "custom_extensions",
            rescue_root / EXTENSIONS_BACKUP_FILENAME,
        )
        from web_tools.backup import backup_local
        web_metadata = backup_local(rescue_root, project_root)
        from bot.application.python_environment import backup_local as backup_python
        python_metadata = backup_python(rescue_root, project_root)
        _atomic_write_json(
            rescue_root / "rescue.json",
            {
                "created_at": _isoformat_utc(_utc_now()),
                "commit": current_commit,
                "extensions": extensions,
                "web": web_metadata,
                "python": python_metadata,
            },
        )
        return rescue_root
    except Exception:
        shutil.rmtree(rescue_root, ignore_errors=True)
        raise


def _recover_failed_rollback(
    *,
    project_root: Path,
    service_name: str,
    rescue_root: Path,
    rescue_commit: str,
    manage_service: bool,
    snapshot_id: str,
) -> bool:
    try:
        if manage_service:
            worker_service = _runtime_worker_service_name(service_name)
            if worker_service:
                _systemctl("stop", worker_service, project_root=project_root, check=False)
            _systemctl("stop", service_name, project_root=project_root, check=False)
        _git_output(
            project_root,
            ["reset", "--hard", rescue_commit],
            stage="Restoring pre-rollback Git commit",
        )
        _restore_database_atomically(
            rescue_root / DATABASE_BACKUP_FILENAME,
            _database_path(project_root),
        )
        rescue_manifest = _load_json(rescue_root / "rescue.json")
        extensions = rescue_manifest.get("extensions")
        if not isinstance(extensions, dict) or not isinstance(rescue_manifest.get("web"), dict):
            raise UpdateRollbackError("Rollback rescue requires extension and Web snapshots")
        from web_tools.backup import restore_local
        restore_local(rescue_root, rescue_manifest["web"], project_root)
        from bot.application.python_environment import restore_local as restore_python
        restore_python(rescue_root, rescue_manifest["python"], project_root)
        _restore_custom_extensions_atomically(
            rescue_root / EXTENSIONS_BACKUP_FILENAME,
            extensions,
            project_root=project_root,
        )
        if manage_service:
            _prepare_update_health(project_root, snapshot_id=snapshot_id, target_commit=rescue_commit)
            _start_runtime_services(service_name, project_root=project_root)
            if not _wait_for_update_health(service_name, project_root=project_root,
                                           snapshot_id=snapshot_id, target_commit=rescue_commit):
                return False
            _accept_update_health(project_root, snapshot_id=snapshot_id, target_commit=rescue_commit)
        return True
    except Exception:
        logger.exception("Automatic recovery after failed rollback also failed")
        return False


def perform_rollback(
    snapshot_id: str,
    *,
    project_root: str | Path | None = None,
    service_name: str = SERVICE_NAME,
    admin_id: int | None = None,
    manage_service: bool = True,
    _lock_held: bool = False,
) -> RollbackExecutionResult:
    """Restore Git and the bot database to a selected pre-update snapshot."""
    root = _resolve_project_root(project_root)
    lock_context = (
        nullcontext()
        if _lock_held
        else update_operation_lock(root, wait_seconds=30)
    )
    with lock_context:
        point = get_rollback_point(
            snapshot_id,
            project_root=root,
            verify_integrity=True,
        )
        current_commit = _current_commit(root)
        if current_commit == point.source_commit and point.update_mode != "customization":
            raise UpdateRollbackError("The bot is already at the selected commit")
        if not _commit_exists(root, point.source_commit):
            try:
                _git_output(
                    root,
                    ["fetch", "origin"],
                    timeout=120,
                    stage="Fetching rollback commit",
                )
            except UpdateRollbackError:
                pass
        if not _commit_exists(root, point.source_commit):
            raise UpdateRollbackError("Selected rollback commit is unavailable")

        rescue_root: Path | None = None
        service_stopped = False
        try:
            if manage_service:
                _stop_runtime_services(service_name, project_root=root)
                service_stopped = True
            rescue_root = _prepare_rescue_snapshot(root, current_commit)
            _git_output(
                root,
                ["reset", "--hard", point.source_commit],
                stage="Resetting Git worktree",
            )
            _restore_database_atomically(
                point.database_path,
                _database_path(root),
            )
            _restore_snapshot_files(
                point.snapshot_dir,
                root,
            )
            success_message = (
                operation_text('operations.a675f7011e83', p0=f'{point.display_release}', p1=f'{point.source_short_commit}', p2=f'{_isoformat_utc(point.created_at)}')
            )
            if manage_service:
                _write_rollback_result(
                    root,
                    admin_id=admin_id,
                    status="pending",
                    message=success_message,
                    snapshot_id=snapshot_id,
                )
                _prepare_update_health(root, snapshot_id=snapshot_id, target_commit=point.source_commit)
                _start_runtime_services(service_name, project_root=root)
                if not _wait_for_update_health(
                    service_name, project_root=root,
                    snapshot_id=snapshot_id, target_commit=point.source_commit,
                ):
                    raise UpdateRollbackError(
                        "Bot service did not become stably active after rollback"
                    )
            _write_rollback_result(
                root,
                admin_id=admin_id,
                status="success",
                message=success_message,
                snapshot_id=snapshot_id,
            )
            if manage_service:
                _accept_update_health(root, snapshot_id=snapshot_id, target_commit=point.source_commit)
            if rescue_root is not None:
                shutil.rmtree(rescue_root, ignore_errors=True)
            return RollbackExecutionResult(True, success_message)
        except Exception as exc:
            logger.exception("Rollback to snapshot %s failed", snapshot_id)
            _clear_update_health_after_stop(root, service_name, manage_service=manage_service)
            recovered = False
            _write_rollback_result(
                root,
                admin_id=admin_id,
                status="pending",
                message=operation_text('operations.f41929864ed1', p0=f'{exc}'),
                snapshot_id=snapshot_id,
            )
            if rescue_root is not None:
                recovered = _recover_failed_rollback(
                    project_root=root,
                    service_name=service_name,
                    rescue_root=rescue_root,
                    rescue_commit=current_commit,
                    manage_service=manage_service,
                    snapshot_id=snapshot_id,
                )
            elif manage_service and service_stopped:
                try:
                    _prepare_update_health(root, snapshot_id=snapshot_id, target_commit=current_commit)
                    _start_runtime_services(service_name, project_root=root)
                    recovered = _wait_for_update_health(service_name, project_root=root,
                        snapshot_id=snapshot_id, target_commit=current_commit)
                    if recovered:
                        _accept_update_health(root, snapshot_id=snapshot_id, target_commit=current_commit)
                except Exception:
                    logger.exception(
                        "Cannot restart service after rescue snapshot failure"
                    )
            failure_message = (
                operation_text('operations.cf080ddbe970', p0=f'{exc}')
                + (
                    operation_text('operations.72b3a2b1d311')
                    if recovered
                    else operation_text('operations.25d25db5803a')
                )
            )
            _write_rollback_result(
                root,
                admin_id=admin_id,
                status="failed",
                message=failure_message,
                snapshot_id=snapshot_id,
            )
            if rescue_root is not None and recovered:
                shutil.rmtree(rescue_root, ignore_errors=True)
            return RollbackExecutionResult(False, failure_message, recovered=recovered)


def _emergency_restore_pre_update_state(
    *,
    project_root: Path,
    snapshot: PreparedUpdateSnapshot,
    service_name: str,
    manage_service: bool,
) -> RollbackExecutionResult:
    """Restore a prepared snapshot when normal rollback-point loading failed."""
    try:
        if manage_service:
            _stop_runtime_services(service_name, project_root=project_root)
        _git_output(
            project_root,
            ["reset", "--hard", snapshot.source_commit],
            stage="Emergency restoring source Git commit",
        )
        _restore_database_atomically(
            snapshot.snapshot_dir / DATABASE_BACKUP_FILENAME,
            _database_path(project_root),
        )
        _restore_snapshot_files(snapshot.snapshot_dir, project_root)
        if manage_service:
            _prepare_update_health(project_root, snapshot_id=snapshot.snapshot_id, target_commit=snapshot.source_commit)
            _start_runtime_services(service_name, project_root=project_root)
            if not _wait_for_update_health(
                service_name,
                project_root=project_root,
                snapshot_id=snapshot.snapshot_id,
                target_commit=snapshot.source_commit,
            ):
                raise UpdateRollbackError(
                    "Bot service did not become stable after emergency restore"
                )
            _accept_update_health(project_root, snapshot_id=snapshot.snapshot_id, target_commit=snapshot.source_commit)
        return RollbackExecutionResult(
            True,
            operation_text('operations.9dc6b796c887'),
        )
    except Exception as exc:
        logger.exception("Emergency update rollback failed")
        return RollbackExecutionResult(
            False,
            operation_text('operations.277b4aa7352f', p0=f'{exc}'),
        )


def perform_update_transaction(
    snapshot_id: str,
    *,
    target: str,
    strategy: str,
    project_root: str | Path | None = None,
    service_name: str = SERVICE_NAME,
    admin_id: int | None = None,
    clean_untracked: bool = False,
    block_updates: bool = False,
    allow_individual_overwrite: bool = False,
    manage_service: bool = True,
    _lock_held: bool = False,
) -> UpdateExecutionResult:
    """Apply one prepared update and automatically roll it back on failure."""
    root = _resolve_project_root(project_root)
    lock_context = (
        nullcontext()
        if _lock_held
        else update_operation_lock(root, wait_seconds=30)
    )
    with lock_context:
        snapshot = _load_prepared_snapshot(snapshot_id, project_root=root)
        target_commit = ""
        service_stopped = False
        git_changed = False
        try:
            target_commit = _resolve_update_target(root, target)
            update_policy = _require_individual_update_consent(
                root,
                strategy=strategy,
                allow_individual_overwrite=allow_individual_overwrite,
            )
            _validate_update_strategy(
                root,
                source_commit=snapshot.source_commit,
                target_commit=target_commit,
                strategy=strategy,
            )

            if manage_service:
                _stop_runtime_services(service_name, project_root=root)
                service_stopped = True

            _refresh_pre_update_snapshot(snapshot, project_root=root)
            _apply_git_target(
                root,
                target_commit=target_commit,
                clean_untracked=clean_untracked,
            )
            git_changed = True
            mark_snapshot_applied(
                snapshot.snapshot_id,
                project_root=root,
                with_errors=True,
            )

            _install_requirements(root)
            _check_extension_compatibility(root, snapshot)
            candidate = _run_candidate_migrations(
                project_root=root,
                snapshot=snapshot,
                block_updates=block_updates,
            )
            if not update_policy["individual"]:
                _advance_standard_installation_baseline(
                    candidate,
                    target_commit=target_commit,
                    target_release=_release_from_subject(
                        _commit_subject(root, target_commit)
                    ),
                )
            _promote_database_candidate(candidate, _database_path(root))
            mark_snapshot_applied(
                snapshot.snapshot_id,
                project_root=root,
                with_errors=False,
            )

            pending_message = (
                operation_text('operations.059845dd74ea', p0=f'{target_commit[:8]}', p1=f'{snapshot.snapshot_id}')
            )
            _try_write_update_result(
                root,
                admin_id=admin_id,
                status="pending",
                message=pending_message,
                snapshot_id=snapshot.snapshot_id,
                target_commit=target_commit,
            )
            if manage_service:
                _prepare_update_health(
                    root,
                    snapshot_id=snapshot.snapshot_id,
                    target_commit=target_commit,
                    refresh_application_environment=True,
                )
                _start_runtime_services(service_name, project_root=root)
                service_stopped = False
                if not _wait_for_update_health(
                    service_name,
                    project_root=root,
                    snapshot_id=snapshot.snapshot_id,
                    target_commit=target_commit,
                ):
                    raise UpdateRollbackError(
                        operation_text('operations.cdc1e418a032')
                    )
                _accept_update_health(
                    root,
                    snapshot_id=snapshot.snapshot_id,
                    target_commit=target_commit,
                )
            else:
                _update_health_path(root).unlink(missing_ok=True)
            success_message = (
                operation_text('operations.0194420d146e', p0=f'{target_commit[:8]}', p1=f'{snapshot.snapshot_id}')
            )
            _try_write_update_result(
                root,
                admin_id=admin_id,
                status="success",
                message=success_message,
                snapshot_id=snapshot.snapshot_id,
                target_commit=target_commit,
            )
            return UpdateExecutionResult(
                True,
                success_message,
                snapshot.snapshot_id,
            )
        except Exception as exc:
            failure_detail = _bounded_detail(exc)
            logger.exception(
                "Managed update %s failed at target %s",
                snapshot.snapshot_id,
                target_commit or target,
            )
            _clear_update_health_after_stop(root, service_name, manage_service=manage_service)
            try:
                git_changed = _current_commit(root) != snapshot.source_commit
            except Exception:
                logger.exception("Cannot determine Git state after update failure")
            if git_changed:
                try:
                    mark_snapshot_applied(
                        snapshot.snapshot_id,
                        project_root=root,
                        with_errors=True,
                    )
                except Exception:
                    logger.exception(
                        "Cannot mark failed update snapshot %s as rollback eligible",
                        snapshot.snapshot_id,
                    )
                _try_write_update_result(
                    root,
                    admin_id=admin_id,
                    status="pending",
                    message=(
                        operation_text('operations.55a90d417151', p0=f'{failure_detail}')
                    ),
                    snapshot_id=snapshot.snapshot_id,
                    target_commit=target_commit or None,
                )
                try:
                    rollback = perform_rollback(
                        snapshot.snapshot_id,
                        project_root=root,
                        service_name=service_name,
                        admin_id=None,
                        manage_service=manage_service,
                        _lock_held=True,
                    )
                except Exception:
                    logger.exception(
                        "Normal automatic rollback failed to start; using emergency restore"
                    )
                    rollback = _emergency_restore_pre_update_state(
                        project_root=root,
                        snapshot=snapshot,
                        service_name=service_name,
                        manage_service=manage_service,
                    )
                if rollback.success:
                    message = (
                        operation_text('operations.3e0b82551bb4', p0=f'{failure_detail}', p1=f'{snapshot.source_release}', p2=f'{snapshot.source_commit[:8]}', p3=f'{snapshot.snapshot_id}')
                    )
                    status = "rolled_back"
                else:
                    message = (
                        operation_text('operations.8cce4fa28db7', p0=f'{failure_detail}', p1=f'{rollback.message}', p2=f'{snapshot.snapshot_id}')
                    )
                    status = "failed"
                _try_write_update_result(
                    root,
                    admin_id=admin_id,
                    status=status,
                    message=message,
                    snapshot_id=snapshot.snapshot_id,
                    target_commit=target_commit or None,
                )
                return UpdateExecutionResult(
                    False,
                    message,
                    snapshot.snapshot_id,
                    rolled_back=rollback.success,
                )

            recovered = True
            if manage_service and service_stopped:
                try:
                    _start_runtime_services(service_name, project_root=root)
                    recovered = _wait_for_runtime_services(
                        service_name,
                        project_root=root,
                        timeout_seconds=60,
                        stable_seconds=10,
                    )
                except Exception:
                    logger.exception("Cannot restart unchanged bot after update failure")
                    recovered = False
            message = (
                operation_text('operations.64513d3572b3', p0=f'{failure_detail}')
                + (
                    operation_text('operations.7c07afb06280')
                    if recovered
                    else operation_text('operations.4ba5c13b64e3')
                )
                + f"Snapshot: {snapshot.snapshot_id}."
            )
            _try_write_update_result(
                root,
                admin_id=admin_id,
                status="not_started" if recovered else "failed",
                message=message,
                snapshot_id=snapshot.snapshot_id,
                target_commit=target_commit or None,
            )
            return UpdateExecutionResult(False, message, snapshot.snapshot_id)


def run_managed_update(
    *,
    update_mode: str,
    target: str,
    strategy: str,
    actor: str | None = None,
    project_root: str | Path | None = None,
    service_name: str = SERVICE_NAME,
    admin_id: int | None = None,
    clean_untracked: bool = False,
    block_updates: bool = False,
    allow_individual_overwrite: bool = False,
    manage_service: bool = True,
) -> UpdateExecutionResult:
    """Prepare and apply a managed update in the current worker process."""
    root = _resolve_project_root(project_root)
    with update_operation_lock(root):
        require_no_pending_service_request(root)
        source_commit = _current_commit(root)
        target_commit = _resolve_update_target(root, target)
        target_commit, block_updates = _resolve_ordered_update_stage(
            root,
            update_mode=update_mode,
            source_commit=source_commit,
            target_commit=target_commit,
            block_updates=block_updates,
        )
        _require_individual_update_consent(
            root,
            strategy=strategy,
            allow_individual_overwrite=allow_individual_overwrite,
        )
        _validate_update_strategy(
            root,
            source_commit=source_commit,
            target_commit=target_commit,
            strategy=strategy,
        )
        snapshot = create_pre_update_snapshot(
            update_mode=update_mode,
            requested_target=target_commit,
            actor=actor,
            project_root=root,
        )
        return perform_update_transaction(
            snapshot.snapshot_id,
            target=target_commit,
            strategy=strategy,
            project_root=root,
            service_name=service_name,
            admin_id=admin_id,
            clean_untracked=clean_untracked,
            block_updates=block_updates,
            allow_individual_overwrite=allow_individual_overwrite,
            manage_service=manage_service,
            _lock_held=True,
        )


def schedule_admin_update(
    *,
    update_mode: str,
    target: str,
    strategy: str,
    admin_id: int,
    actor: str,
    project_root: str | Path | None = None,
    service_name: str = SERVICE_NAME,
    clean_untracked: bool = False,
    block_updates: bool = False,
    allow_individual_overwrite: bool = False,
) -> SchedulingResult:
    """Prepare an update and start the installed updater service template."""
    root = _resolve_project_root(project_root)
    if _repository_guard_is_active():
        return SchedulingResult(False, error_code="repository_guard")
    try:
        install_registered_updater_service(
            project_root=root,
            service_name=service_name,
        )
    except Exception as exc:
        logger.exception("Cannot register managed updater service")
        return SchedulingResult(False, error_code="updater_registration", detail=str(exc))
    snapshot: PreparedUpdateSnapshot | None = None
    try:
        with update_operation_lock(root):
            require_no_pending_service_request(root)
            source_commit = _current_commit(root)
            target_commit = _resolve_update_target(root, target)
            target_commit, block_updates = _resolve_ordered_update_stage(
                root,
                update_mode=update_mode,
                source_commit=source_commit,
                target_commit=target_commit,
                block_updates=block_updates,
            )
            _require_individual_update_consent(
                root,
                strategy=strategy,
                allow_individual_overwrite=allow_individual_overwrite,
            )
            _validate_update_strategy(
                root,
                source_commit=source_commit,
                target_commit=target_commit,
                strategy=strategy,
            )
            snapshot = create_pre_update_snapshot(
                update_mode=update_mode,
                requested_target=target_commit,
                actor=actor,
                project_root=root,
            )
            unit = _stage_registered_service_request(
                root,
                snapshot.snapshot_id,
                operation="update",
                admin_id=admin_id,
                target=target_commit,
                strategy=strategy,
                clean_untracked=bool(clean_untracked),
                block_updates=bool(block_updates),
                allow_individual_overwrite=bool(allow_individual_overwrite),
                start_delay=2,
            )
            result = _run_command(
                ["systemctl", "start", "--no-block", unit],
                cwd=root,
                timeout=30,
            )
            if result.returncode != 0:
                output = (result.stdout + result.stderr).strip()
                _discard_registered_service_request(root, snapshot.snapshot_id)
                discard_prepared_snapshot(snapshot.snapshot_id, project_root=root)
                return SchedulingResult(False, error_code="updater_start", detail=output)
    except Exception as exc:
        logger.exception("Cannot schedule managed administrator update")
        if snapshot is not None:
            try:
                _discard_registered_service_request(root, snapshot.snapshot_id)
                discard_prepared_snapshot(snapshot.snapshot_id, project_root=root)
            except Exception:
                logger.exception("Cannot discard an unscheduled update snapshot")
        return SchedulingResult(False, error_code="operation_failed", detail=str(exc))
    if snapshot is None:
        return SchedulingResult(False, error_code="snapshot_prepare")
    return SchedulingResult(True, reference=snapshot.snapshot_id)


def schedule_admin_rollback(
    snapshot_id: str,
    admin_id: int,
    *,
    project_root: str | Path | None = None,
    service_name: str = SERVICE_NAME,
) -> SchedulingResult:
    """Start a rollback through the installed updater service template."""
    root = _resolve_project_root(project_root)
    point = get_rollback_point(
        snapshot_id,
        project_root=root,
        verify_integrity=True,
    )
    error_code = "updater_registration"
    staged = False
    try:
        install_registered_updater_service(
            project_root=root,
            service_name=service_name,
        )
        error_code = "operation_failed"
        with update_operation_lock(root):
            require_no_pending_service_request(root)
            unit = _stage_registered_service_request(
                root, point.snapshot_id, operation="rollback", admin_id=admin_id, start_delay=2,
            )
            staged = True
            result = _run_command(["systemctl", "start", "--no-block", unit], cwd=root, timeout=30)
            if result.returncode != 0:
                output = (result.stdout + result.stderr).strip()
                _discard_registered_service_request(root, point.snapshot_id)
                return SchedulingResult(False, error_code="updater_start", detail=output)
    except Exception as exc:
        logger.exception("Cannot schedule managed administrator rollback")
        try:
            if staged:
                _discard_registered_service_request(root, point.snapshot_id)
        except Exception:
            logger.exception("Cannot discard an unscheduled rollback request")
        return SchedulingResult(False, error_code=error_code, detail=str(exc))
    return SchedulingResult(True, reference=unit)


async def notify_pending_rollback_result(
    bot: Any,
    *,
    project_root: str | Path | None = None,
    pending_timeout_seconds: int = 30,
) -> bool:
    """Deliver a rollback worker result after the bot service starts."""
    try:
        root = _resolve_project_root(project_root)
    except UpdateRollbackError:
        return False
    result_path = _rollback_result_path(root)
    if not result_path.is_file():
        return False

    deadline = time.monotonic() + max(0, pending_timeout_seconds)
    payload: dict[str, Any]
    while True:
        try:
            payload = _load_json(result_path)
        except UpdateRollbackError:
            logger.exception("Cannot read pending rollback result")
            return False
        if payload.get("status") != "pending" or time.monotonic() >= deadline:
            break
        await asyncio.sleep(1)

    if payload.get("status") == "pending":
        return False
    try:
        admin_id = int(payload["admin_id"])
    except (KeyError, TypeError, ValueError):
        logger.error("Rollback result has an invalid administrator id")
        return False
    from bot.utils.background_page_delivery import send_background_page

    try:
        message = await send_background_page(
            bot, telegram_id=admin_id,
            request_id=f"rollback-result:{payload.get('snapshot_id') or 'pending'}:{admin_id}",
            page_key="admin_rollback_result", context={"data": {
                "success": payload.get("status") == "success",
                "detail": str(payload.get("message") or ""),
            }},
        )
        if message is None:
            return False
    except Exception:
        logger.exception("Cannot deliver rollback result to administrator %s", admin_id)
        return False
    result_path.unlink(missing_ok=True)
    return True


async def notify_pending_update_result(
    bot: Any,
    *,
    project_root: str | Path | None = None,
    pending_timeout_seconds: int = 30,
) -> bool:
    """Deliver a managed-update result after the new/restored bot starts."""
    try:
        root = _resolve_project_root(project_root)
    except UpdateRollbackError:
        return False
    result_path = _update_result_path(root)
    if not result_path.is_file():
        return False

    deadline = time.monotonic() + max(0, pending_timeout_seconds)
    payload: dict[str, Any]
    while True:
        try:
            payload = _load_json(result_path)
        except UpdateRollbackError:
            logger.exception("Cannot read pending update result")
            return False
        if payload.get("status") != "pending" or time.monotonic() >= deadline:
            break
        await asyncio.sleep(1)
    if payload.get("status") == "pending":
        return False

    raw_admin_id = payload.get("admin_id")
    admin_ids: list[int] = []
    if raw_admin_id is not None:
        try:
            admin_ids = [int(raw_admin_id)]
        except (TypeError, ValueError):
            logger.error("Update result has an invalid administrator id")
            return False
    else:
        try:
            from bot.adapters.telegram.authorization import permission_recipients

            permission = "core.customization.manage" if payload.get("operation") in {"customization", "template"} else "core.updates.manage"
            admin_ids = permission_recipients(permission)
        except Exception:
            logger.exception("Cannot resolve administrators for installer update result")
            return False

    from bot.utils.background_page_delivery import send_background_page

    status = str(payload.get("status") or "failed")
    data = {
        "success": status == "success", "rolled_back": status == "rolled_back",
        "not_started": status == "not_started", "failed": status not in {"success", "rolled_back", "not_started"},
        "detail": _bounded_detail(payload["message"], limit=3000) if payload.get("message") else "",
    }
    if payload.get("bundle_error"):
        from bot.services.bot_bundles import bundle_error_context

        data.update(bundle_error_context(payload["bundle_error"]))
    page_key = ("admin_bot_bundle_error" if payload.get("bundle_error") else
                "admin_maintenance_result" if payload.get("operation") == "customization" else "admin_update_result")
    if payload.get("operation") == "template":
        from bot.services.bot_templates import template_installation_status, template_status_page
        progress = template_installation_status(root=root, snapshot_id=payload["snapshot_id"])
        if progress is None:
            return False
        # The result file is written before releasing the two runtime processes.
        progress["state"] = "ready" if status == "success" else "failed"
        page_key, data = template_status_page(progress)
    delivered = True
    for admin_id in admin_ids:
        try:
            if payload.get("artifact_path") and status == "success":
                from bot.services.bot_bundles import send_bundle_document

                await send_bundle_document(bot, admin_id, payload["artifact_path"])
            message = await send_background_page(
                bot, telegram_id=admin_id,
                request_id=f"update-result:{payload.get('snapshot_id') or 'pending'}:{admin_id}",
                page_key=page_key,
                context={"data": data},
            )
            if message is None:
                delivered = False
        except Exception:
            delivered = False
            logger.exception("Cannot deliver update result to administrator %s", admin_id)
    if delivered:
        result_path.unlink(missing_ok=True)
    return delivered


def _interactive_rollback(
    *,
    project_root: Path,
    service_name: str,
) -> int:
    points = list_rollback_points(
        project_root=project_root,
        verify_integrity=True,
    )
    if not points:
        print(operation_text('operations.b04684cf27da'))
        return 1

    print(operation_text('operations.22e43f3adfdb'))
    for index, point in enumerate(points, start=1):
        local_time = point.created_at.astimezone()
        print(
            f"  {index}) {point.display_release} · "
            f"{point.source_short_commit} · "
            f"{local_time:%d.%m.%Y %H:%M:%S}"
        )
    try:
        selected_raw = input(operation_text('operations.d70bd74a46cb', p0=f'{len(points)}')).strip()
        selected_index = int(selected_raw)
    except (EOFError, ValueError):
        print(operation_text('operations.ed6cb4471b0b'))
        return 1
    if selected_index < 1 or selected_index > len(points):
        print(operation_text('operations.ed6cb4471b0b'))
        return 1

    point = points[selected_index - 1]
    print(
        operation_text('operations.5b9fa23e8cc8', p0=f'{point.created_at.astimezone():%d.%m.%Y %H:%M:%S}')
    )
    try:
        confirmation = input(operation_text('operations.1960901e66a3')).strip()
    except EOFError:
        confirmation = ""
    if confirmation != operation_text('operations.81dd0d75b3c3'):
        print(operation_text('operations.b4d451cacd72'))
        return 0

    result = perform_rollback(
        point.snapshot_id,
        project_root=project_root,
        service_name=service_name,
        manage_service=True,
    )
    print(result.message)
    return 0 if result.success else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="gimnast update rollback manager")
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare")
    prepare.add_argument("--project-root", required=True)
    prepare.add_argument("--mode", required=True)
    prepare.add_argument("--requested-target")
    prepare.add_argument("--actor")

    validate_target = subparsers.add_parser("validate-target")
    validate_target.add_argument("--project-root", required=True)
    validate_target.add_argument("--target", required=True)

    mark = subparsers.add_parser("mark-applied")
    mark.add_argument("--project-root", required=True)
    mark.add_argument("--snapshot-id", required=True)
    mark.add_argument("--with-errors", action="store_true")

    interactive = subparsers.add_parser("interactive")
    interactive.add_argument("--project-root", required=True)
    interactive.add_argument("--service-name", default=SERVICE_NAME)

    rollback = subparsers.add_parser("rollback")
    rollback.add_argument("--project-root", required=True)
    rollback.add_argument("--snapshot-id", required=True)
    rollback.add_argument("--service-name", default=SERVICE_NAME)
    rollback.add_argument("--admin-id", type=int)
    rollback.add_argument("--start-delay", type=float, default=0)

    update = subparsers.add_parser("update")
    update.add_argument("--project-root", required=True)
    update.add_argument("--mode", required=True)
    update.add_argument("--target", required=True)
    update.add_argument("--strategy", choices=("pull", "reset"), required=True)
    update.add_argument("--actor", default="installer")
    update.add_argument("--service-name", default=SERVICE_NAME)
    update.add_argument("--admin-id", type=int)
    update.add_argument("--clean-untracked", action="store_true")
    update.add_argument("--block-updates", action="store_true")
    update.add_argument("--allow-individual-overwrite", action="store_true")

    apply_update = subparsers.add_parser("apply-update")
    apply_update.add_argument("--project-root", required=True)
    apply_update.add_argument("--snapshot-id", required=True)
    apply_update.add_argument("--target", required=True)
    apply_update.add_argument("--strategy", choices=("pull", "reset"), required=True)
    apply_update.add_argument("--service-name", default=SERVICE_NAME)
    apply_update.add_argument("--admin-id", type=int)
    apply_update.add_argument("--clean-untracked", action="store_true")
    apply_update.add_argument("--block-updates", action="store_true")
    apply_update.add_argument("--allow-individual-overwrite", action="store_true")
    apply_update.add_argument("--start-delay", type=float, default=0)

    service_request = subparsers.add_parser("service-request")
    service_request.add_argument("--project-root", required=True)
    service_request.add_argument("--snapshot-id", required=True)
    service_request.add_argument("--service-name", default=SERVICE_NAME)

    install_service = subparsers.add_parser("install-service")
    install_service.add_argument("--project-root", required=True)
    install_service.add_argument("--service-name", default=SERVICE_NAME)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point used by ``install.sh`` and systemd workers."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if __name__ == "__main__":
            # Standalone snapshot runners load application modules from the selected installation.
            sys.path.insert(0, str(_resolve_project_root(args.project_root)))
        if args.command == "validate-target":
            root = _resolve_project_root(args.project_root)
            commit = _git_output(root, ["rev-parse", "--verify", f"{args.target}^{{commit}}"], stage="Resolving reset target")
            _validate_persistent_git_ignores(root)
            validate_persistent_target(root, commit)
            return 0
        if args.command == "prepare":
            snapshot = create_pre_update_snapshot(
                update_mode=args.mode,
                requested_target=args.requested_target,
                actor=args.actor,
                project_root=args.project_root,
            )
            print(snapshot.snapshot_id)
            return 0
        if args.command == "mark-applied":
            mark_snapshot_applied(
                args.snapshot_id,
                project_root=args.project_root,
                with_errors=args.with_errors,
            )
            print(args.snapshot_id)
            return 0
        if args.command == "interactive":
            return _interactive_rollback(
                project_root=_resolve_project_root(args.project_root),
                service_name=args.service_name,
            )
        if args.command == "rollback":
            if args.start_delay > 0:
                time.sleep(min(args.start_delay, 10))
            result = perform_rollback(
                args.snapshot_id,
                project_root=args.project_root,
                service_name=args.service_name,
                admin_id=args.admin_id,
                manage_service=True,
            )
            print(result.message)
            return 0 if result.success else 1
        if args.command == "update":
            result = run_managed_update(
                update_mode=args.mode,
                target=args.target,
                strategy=args.strategy,
                actor=args.actor,
                project_root=args.project_root,
                service_name=args.service_name,
                admin_id=args.admin_id,
                clean_untracked=args.clean_untracked,
                block_updates=args.block_updates,
                allow_individual_overwrite=args.allow_individual_overwrite,
                manage_service=True,
            )
            print(result.message)
            return 0 if result.success else 1
        if args.command == "apply-update":
            if args.start_delay > 0:
                time.sleep(min(args.start_delay, 10))
            result = perform_update_transaction(
                args.snapshot_id,
                target=args.target,
                strategy=args.strategy,
                project_root=args.project_root,
                service_name=args.service_name,
                admin_id=args.admin_id,
                clean_untracked=args.clean_untracked,
                block_updates=args.block_updates,
                allow_individual_overwrite=args.allow_individual_overwrite,
                manage_service=True,
            )
            print(result.message)
            return 0 if result.success else 1
        if args.command == "service-request":
            result = _run_registered_service_request(
                args.snapshot_id,
                project_root=args.project_root,
                service_name=args.service_name,
            )
            print(result.message)
            return 0 if result.success else 1
        if args.command == "install-service":
            unit_path = install_registered_updater_service(
                project_root=args.project_root,
                service_name=args.service_name,
            )
            print(unit_path)
            return 0
    except UpdateRollbackError as exc:
        print(operation_text('operations.efe256475e42', p0=f'{exc}'), file=sys.stderr)
        return 1
    except Exception as exc:
        logger.exception("Unexpected update rollback error")
        print(operation_text('operations.7e86c0cb69fa', p0=f'{exc}'), file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
