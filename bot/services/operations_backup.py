"""Verified daily platform archives for operator-managed backups."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from database.db_backup import backup_bot_database_to


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKUP_DIR = PROJECT_ROOT / "backup"
MANAGED_ARCHIVE_MARKER = "__platform__gimnast.zip"
ARCHIVE_FORMAT_VERSION = 1

_CACHE_DIRECTORY_NAMES = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache"})
_CACHE_FILE_SUFFIXES = frozenset({".pyc", ".pyo"})


def _ensure_inside(path: Path, parent: Path) -> Path:
    resolved_path = path.resolve()
    resolved_parent = parent.resolve()
    if resolved_path != resolved_parent and resolved_parent not in resolved_path.parents:
        raise RuntimeError(f"Backup path escapes the allowed directory: {resolved_path}")
    return resolved_path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_generated_extension_artifact(relative: Path) -> bool:
    if any(part in _CACHE_DIRECTORY_NAMES for part in relative.parts):
        return True
    if relative.suffix.casefold() in _CACHE_FILE_SUFFIXES:
        return True
    if relative.parts and relative.parts[0] == ".candidates":
        return True
    return any(
        ".candidate-" in part or part.startswith(".validate-")
        for part in relative.parts
    )


def iter_persistent_extension_files(extensions_root: Path) -> Iterator[tuple[Path, Path]]:
    """Yield regular extension files while rejecting links and transient artifacts."""
    if extensions_root.is_symlink():
        raise RuntimeError("custom_extensions must not be a symbolic link")
    if not extensions_root.exists():
        return
    if not extensions_root.is_dir():
        raise RuntimeError("custom_extensions must be a directory")
    resolved_root = extensions_root.resolve()
    for raw_path in sorted(extensions_root.rglob("*"), key=lambda item: item.as_posix()):
        if raw_path.is_symlink():
            raise RuntimeError(f"Extension backup rejects symbolic link: {raw_path}")
        path = raw_path.resolve()
        relative = path.relative_to(resolved_root)
        if _is_generated_extension_artifact(relative):
            continue
        if path.is_dir():
            continue
        if not path.is_file():
            raise RuntimeError(f"Extension backup rejects irregular file: {raw_path}")
        yield path, relative


def create_operations_backup(
    *,
    project_root: str | Path | None = None,
    backup_root: str | Path | None = None,
    created_at: datetime | None = None,
) -> Path:
    """Create and verify a DB-plus-extensions archive without runtime artifacts."""
    root = Path(project_root or PROJECT_ROOT).resolve()
    raw_backup_root = Path(backup_root or BACKUP_DIR)
    if raw_backup_root.is_symlink():
        raise RuntimeError("backup directory must not be a symbolic link")
    managed_root = raw_backup_root.resolve()
    _ensure_inside(managed_root, root)
    managed_root.mkdir(mode=0o700, parents=True, exist_ok=True)

    now = (created_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    timestamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    archive_path = _ensure_inside(
        managed_root / f"{timestamp}{MANAGED_ARCHIVE_MARKER}",
        managed_root,
    )
    temporary_database = _ensure_inside(
        managed_root / f".{timestamp}.database.tmp",
        managed_root,
    )
    temporary_archive = _ensure_inside(
        managed_root / f".{timestamp}.archive.tmp",
        managed_root,
    )
    if archive_path.exists():
        raise FileExistsError(f"Backup archive already exists: {archive_path}")

    issued = managed_root / ".issued"
    _ensure_inside(issued, managed_root)
    if issued.is_symlink():
        raise ValueError("invalid backup receipt directory")
    issued.mkdir(mode=0o700, exist_ok=True)
    receipt_path = issued / (archive_path.name + ".sha256")
    # Claim the timestamp before starting either the scheduled or manual snapshot.
    with receipt_path.open("x", encoding="ascii"):
        pass

    extension_entries: list[tuple[Path, Path]] = []
    try:
        backup_bot_database_to(temporary_database, backup_root=managed_root)
        extension_entries = list(
            iter_persistent_extension_files(root / "custom_extensions")
        )
        manifest = {
            "format_version": ARCHIVE_FORMAT_VERSION,
            "kind": "daily_platform_backup",
            "project": "gimnast",
            "created_at": now.isoformat().replace("+00:00", "Z"),
            "database": {
                "file": "database/gimnast.db",
                "size": temporary_database.stat().st_size,
                "sha256": _sha256(temporary_database),
            },
            "custom_extensions": {
                "file_count": len(extension_entries),
                "root": "custom_extensions/",
            },
            "excluded": [
                "tmp/",
                "logs/",
                "caches",
                "venv/",
                "generated extension candidates",
            ],
        }
        from web_tools.backup import backup_local, ARCHIVE
        with tempfile.TemporaryDirectory(prefix='.web-backup-', dir=managed_root) as temporary:
            manifest['web'] = backup_local(Path(temporary), root)
            from bot.application.python_environment import backup_local as backup_python, ARCHIVE as PYTHON_ARCHIVE
            manifest['python'] = backup_python(Path(temporary), root)
            write_platform_archive(temporary_archive, temporary_database, extension_entries, manifest,
                                   extra_entries=[(Path(temporary) / ARCHIVE, ARCHIVE), (Path(temporary) / PYTHON_ARCHIVE, PYTHON_ARCHIVE)])
        with receipt_path.open("w", encoding="ascii") as receipt:
            receipt.write(_sha256(temporary_archive))
            receipt.flush()
            os.fsync(receipt.fileno())
        temporary_archive.chmod(0o600)
        os.replace(temporary_archive, archive_path)
        return archive_path
    except Exception:
        receipt_path.unlink(missing_ok=True)
        raise
    finally:
        temporary_database.unlink(missing_ok=True)
        from database.file_snapshots import discard_snapshot_files
        discard_snapshot_files(temporary_database)
        temporary_archive.unlink(missing_ok=True)


def write_platform_archive(archive_path: Path, database_path: Path,
                           extension_entries: list[tuple[Path, Path]], manifest: dict, *,
                           media_entries: list[tuple[Path, Path]] | None = None,
                           extra_entries: list[tuple[Path, str]] | None = None) -> None:
    """Write and verify the shared DB/files container from already prepared inputs."""
    import sqlite3
    from contextlib import closing
    from database.file_snapshots import file_records
    from database.file_storage import file_path, verify_file_content

    with closing(sqlite3.connect(database_path)) as conn:
        records = file_records(conn)
    extra_entries = list(extra_entries or [])
    file_hashes = {}
    for record in records:
        verify_file_content(record, database_path=database_path)
        member = 'database/gimnast.db.files/' + record['file_id']
        extra_entries.append((file_path(record['file_id'], database_path=database_path), member))
        file_hashes[member] = record['sha256']
    if file_hashes:
        if manifest.get('kind') == 'prepared_bot_bundle':
            manifest['files'].update(file_hashes)
        else:
            manifest['application_files'] = file_hashes
    with zipfile.ZipFile(archive_path, mode="x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        bundle.write(database_path, arcname="database/gimnast.db")
        for source, relative in extension_entries:
            bundle.write(source, arcname=(Path("custom_extensions") / relative).as_posix())
        for source, relative in media_entries or []:
            bundle.write(source, arcname=(Path("media") / relative).as_posix())
        for source, relative in extra_entries or []:
            bundle.write(source, arcname=relative)
        bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    with zipfile.ZipFile(archive_path) as bundle:
        expected = {"manifest.json", "database/gimnast.db", *(
            (Path("custom_extensions") / relative).as_posix() for _, relative in extension_entries
        ), *((Path("media") / relative).as_posix() for _, relative in (media_entries or [])),
                    *(relative for _, relative in (extra_entries or []))}
        names = bundle.namelist()
        if bundle.testzip() is not None or len(names) != len(expected) or set(names) != expected:
            raise RuntimeError("Platform archive validation failed")
        if json.loads(bundle.read("manifest.json")) != manifest:
            raise RuntimeError("Platform archive manifest validation failed")
    archive_path.chmod(0o600)


__all__ = [
    "ARCHIVE_FORMAT_VERSION",
    "BACKUP_DIR",
    "MANAGED_ARCHIVE_MARKER",
    "create_operations_backup",
    "iter_persistent_extension_files",
]
