"""Production-safe reset of the retained customization layer."""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from database import connection as db_connection
from database.db_backup import backup_bot_database_to
from database.requests import reset_customization_database

PROJECT_ROOT = Path(__file__).resolve().parents[2]
def custom_reset_confirmation_phrase(locale=None):
    from localization.runtime import ui_text
    return ui_text("runtime.reset_confirmation", locale=locale)

PRESERVED_DATA_LABELS = (
    "users",
    "roles and permissions",
    "managed Telegram resources and conversation contexts",
    "support dialogs",
    "platform settings",
    "broadcast content",
    "Yadreno Admin connection state",
    "form revisions, sessions, and submissions",
    "workflow revisions, runs, steps, and event history",
    "schedule occurrences, background jobs, attempts, and completed results",
    "archived catalog identities and future commerce references",
    "Orders, payment intents/provider records, and payment effects",
    "balances and append-only balance operations",
    "promotion redemptions and promo-link visit history",
    "access grants, usage quotas, and append-only quota operations",
)


@dataclass
class CustomizationResetReport:
    """Result of a customization reset preview or apply run."""

    dry_run: bool
    backup_paths: list[Path] = field(default_factory=list)
    db_actions: list[str] = field(default_factory=list)
    file_actions: list[str] = field(default_factory=list)
    runtime_actions: list[str] = field(default_factory=list)
    request_id: str = ""


def _resolve_inside(path: Path, root: Path) -> Path:
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError as exc:
        raise RuntimeError(f"Refusing to touch path outside project: {resolved_path}") from exc
    return resolved_path


def _assert_tree_inside(path: Path, root: Path) -> None:
    for item in (path, *path.parents):
        if item == root:
            break
        if item.is_symlink() or item.resolve() != item.absolute():
            raise RuntimeError("Customization reset rejects linked extension paths")
    _resolve_inside(path, root)
    if path.is_dir():
        for child in path.rglob("*"):
            if child.is_symlink() or child.resolve() != child.absolute():
                raise RuntimeError("Customization reset rejects linked extension paths")
            _resolve_inside(child, path)


def _extension_tree(project_root: Path) -> Path:
    """Validate the unresolved destructive target before backups or DB writes."""
    path = project_root / "custom_extensions"
    _assert_tree_inside(path, project_root)
    return path


def _coerce_path(path: str | Path | None, default: Path, project_root: Path) -> Path:
    if path is None:
        return default
    result = Path(path)
    return result if result.is_absolute() else project_root / result


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _relative_display(path: Path, project_root: Path) -> str:
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _create_database_backup(db_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_path = (backup_dir / f"{_timestamp()}__custom_reset__gimnast.db").resolve()
    original_db_path = db_connection.DB_PATH
    db_connection.DB_PATH = db_path
    try:
        return backup_bot_database_to(backup_path, backup_root=backup_dir)
    finally:
        db_connection.DB_PATH = original_db_path


def _create_custom_extensions_backup(
    custom_extensions_dir: Path,
    backup_dir: Path,
) -> Path | None:
    if not custom_extensions_dir.is_dir() or not any(custom_extensions_dir.iterdir()):
        return None
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    archive_base = backup_dir / f"{_timestamp()}__custom_reset__custom_extensions"
    return Path(shutil.make_archive(str(archive_base), "zip", custom_extensions_dir))


def reset_customization_files(
    project_root: str | Path | None = None,
    backup_dir: str | Path | None = None,
    *,
    dry_run: bool = True,
    create_backup: bool = True,
) -> tuple[list[str], list[Path]]:
    """Remove local extension files after validating every target path."""
    root = Path(project_root).resolve() if project_root is not None else PROJECT_ROOT.resolve()
    backups_root = _resolve_inside(_coerce_path(backup_dir, root / "backup", root), root)
    extension_dir = _extension_tree(root)
    backups: list[Path] = []
    if not extension_dir.exists():
        return ["custom_extensions directory is missing; skipped"], backups
    if not extension_dir.is_dir():
        return ["custom_extensions path is not a directory; skipped"], backups
    entries = sorted(extension_dir.iterdir(), key=lambda item: item.name)
    actions = [f"custom_extensions entries to delete: {len(entries)}"]
    if dry_run:
        actions.extend(f"would delete {entry.relative_to(root)}" for entry in entries)
        return actions, backups

    if create_backup:
        backup = _create_custom_extensions_backup(extension_dir, backups_root)
        if backup:
            backups.append(backup)
    for entry in entries:
        _assert_tree_inside(entry, extension_dir)
        if entry.is_symlink() or entry.is_file():
            entry.unlink()
            actions.append(f"deleted file {entry.relative_to(root)}")
        elif entry.is_dir():
            shutil.rmtree(entry)
            actions.append(f"deleted directory {entry.relative_to(root)}")
        else:
            entry.unlink(missing_ok=True)
            actions.append(f"deleted special path {entry.relative_to(root)}")
    try:
        extension_dir.rmdir()
        actions.append("removed empty custom_extensions directory")
    except OSError:
        actions.append("custom_extensions directory kept because it is not empty")
    return actions, backups


def reset_customization_runtime() -> list[str]:
    """Clear runtime registries populated by local extensions."""
    from bot.utils.custom_extensions import reset_custom_extensions_runtime

    totals = reset_custom_extensions_runtime()
    before, after = totals["before"], totals["after"]
    changed = [
        f"{key}: {before.get(key, 0)} -> {after.get(key, 0)}"
        for key in sorted(before)
        if before.get(key, 0) != after.get(key, 0)
    ]
    return (
        ["custom extension runtime registries cleared: " + ", ".join(changed)]
        if changed
        else ["custom extension runtime registries already clean"]
    )


def run_customization_reset(
    *,
    dry_run: bool = True,
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    backup_dir: str | Path | None = None,
    skip_db: bool = False,
    skip_files: bool = False,
    create_backup: bool = True,
    reset_runtime: bool = False,
    admin_id: int | None = None,
) -> CustomizationResetReport:
    """Preview locally or schedule apply outside the runtime service group."""
    if dry_run:
        return _run_customization_reset_offline(
            dry_run=True, project_root=project_root, db_path=db_path, backup_dir=backup_dir,
            skip_db=skip_db, skip_files=skip_files, create_backup=create_backup, reset_runtime=reset_runtime,
        )
    from bot.services.customization_maintenance import schedule_customization_maintenance
    root = Path(project_root).resolve() if project_root is not None else PROJECT_ROOT.resolve()
    target_db = _coerce_path(db_path, root / "database" / "gimnast.db", root).resolve()
    if target_db != (root / "database" / "gimnast.db").resolve() or not create_backup or backup_dir is not None:
        raise ValueError("Managed reset requires the installation database and its verified backup")
    result = schedule_customization_maintenance("reset", {
        "project_root": str(root), "skip_db": bool(skip_db), "skip_files": bool(skip_files),
    }, project_root=root, admin_id=admin_id)
    return CustomizationResetReport(dry_run=False, request_id=str(result["request_id"]))


def _run_customization_reset_offline(
    *, dry_run: bool = True, project_root: str | Path | None = None,
    db_path: str | Path | None = None, backup_dir: str | Path | None = None,
    skip_db: bool = False, skip_files: bool = False, create_backup: bool = True, reset_runtime: bool = False,
) -> CustomizationResetReport:
    """Apply only from stopped-runtime maintenance, or preview without mutation."""
    root = Path(project_root).resolve() if project_root is not None else PROJECT_ROOT.resolve()
    db = _resolve_inside(_coerce_path(db_path, root / "database" / "gimnast.db", root), root)
    backups_root = _resolve_inside(_coerce_path(backup_dir, root / "backup", root), root)
    extension_dir = _extension_tree(root) if not skip_files else None
    report = CustomizationResetReport(dry_run=dry_run)

    if create_backup and not dry_run:
        if not skip_db:
            report.backup_paths.append(_create_database_backup(db, backups_root))
        if extension_dir is not None:
            if extension_dir.is_dir():
                backup = _create_custom_extensions_backup(extension_dir, backups_root)
                if backup:
                    report.backup_paths.append(backup)

    if not skip_db:
        report.db_actions = reset_customization_database(db, dry_run=dry_run)
    if not skip_files:
        report.file_actions, _ = reset_customization_files(
            root,
            backups_root,
            dry_run=dry_run,
            create_backup=False,
        )
    if reset_runtime and not dry_run:
        report.runtime_actions.extend(reset_customization_runtime())
    return report


async def run_customization_reset_for_bot(
    *,
    dry_run: bool = True,
    project_root: str | Path | None = None,
    db_path: str | Path | None = None,
    backup_dir: str | Path | None = None,
    admin_id: int | None = None,
) -> CustomizationResetReport:
    """Preview in-process; apply is owned by the detached maintenance runner."""
    return await asyncio.to_thread(
        run_customization_reset, dry_run=dry_run, project_root=project_root,
        db_path=db_path, backup_dir=backup_dir, admin_id=admin_id,
    )


def format_report_for_cli(
    report: CustomizationResetReport,
    project_root: str | Path | None = None,
) -> str:
    """Format a reset report for the command line."""
    root = Path(project_root).resolve() if project_root is not None else PROJECT_ROOT.resolve()
    if report.request_id:
        return f"Customization reset scheduled: {report.request_id}. The maintenance service will report the result."
    lines = [f"Customization reset: {'DRY RUN' if report.dry_run else 'APPLIED'}"]
    for title, values in (
        ("Backups", [_relative_display(path, root) for path in report.backup_paths]),
        ("Database", report.db_actions),
        ("Files", report.file_actions),
        ("Runtime", report.runtime_actions),
    ):
        if values:
            lines.extend(["", f"{title}:", *(f"  - {value}" for value in values)])
    if report.dry_run:
        lines.extend(["", "No changes were made. Run with --apply to reset customization."])
    return "\n".join(lines)


__all__ = [
    "CUSTOM_RESET_CONFIRMATION_PHRASE",
    "CustomizationResetReport",
    "PRESERVED_DATA_LABELS",
    "format_report_for_cli",
    "reset_customization_files",
    "reset_customization_runtime",
    "run_customization_reset",
    "run_customization_reset_for_bot",
]
