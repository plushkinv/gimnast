"""Restore only operator archives issued by this installation."""
from contextlib import contextmanager, closing
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile

from bot.services import update_rollback as maintenance
from bot.services.bot_bundle_archive import MAX_MANIFEST_BYTES, MAX_MEMBERS, MAX_UNPACKED_BYTES, _member_path
from bot.services.operations_backup import MANAGED_ARCHIVE_MARKER, _sha256
from database.db_bot_bundles import validate_bundle_database
from database.file_snapshots import file_records
from database.file_storage import verify_file_content


def issued_backup(root, name):
    if not isinstance(name, str) or not re.fullmatch(r"[0-9]{8}T[0-9]{12}Z" + re.escape(MANAGED_ARCHIVE_MARKER), name):
        raise ValueError("invalid backup name")
    backup = root / "backup"
    receipt = backup / ".issued" / (name + ".sha256")
    if backup.is_symlink() or receipt.parent.is_symlink() or receipt.is_symlink() or not receipt.is_file():
        raise ValueError("unknown backup")
    expected = receipt.read_text(encoding="ascii")
    if not re.fullmatch("[a-f0-9]{64}", expected):
        raise ValueError("invalid backup receipt")
    return backup / name, expected


def require_restore_owner(execution):
    from bot.services.authorization import actor_is_owner, require_permission
    actor = execution.require_actor()
    require_permission(actor, "core.system.manage")
    if not actor_is_owner(actor):
        raise PermissionError("backup restore requires an owner")


@contextmanager
def verified_backup(root, name):
    from web_tools.backup import ARCHIVE, verify_backup
    from bot.application.python_environment import ARCHIVE as PYTHON_ARCHIVE

    path, checksum = issued_backup(root, name)
    if path.is_symlink() or not path.is_file() or _sha256(path) != checksum:
        raise ValueError("backup checksum mismatch")
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=path.parent) as folder:
        stage = Path(folder)
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > MAX_MEMBERS or sum(x.file_size for x in members) > MAX_UNPACKED_BYTES:
                raise ValueError("backup size exceeds supported limits")
            seen = set()
            for item in members:
                key = item.filename
                if key.casefold() in seen or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG):
                    raise ValueError("invalid backup member")
                seen.add(key.casefold())
                if key not in (ARCHIVE, PYTHON_ARCHIVE):
                    _member_path(key)
                    if key not in ("manifest.json", "database/gimnast.db") and not key.startswith(("database/gimnast.db.files/", "custom_extensions/")):
                        raise ValueError("unexpected backup member")
                if key == "manifest.json" and item.file_size > MAX_MANIFEST_BYTES:
                    raise ValueError("invalid backup manifest")
                dest = stage / key
                dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                with archive.open(item) as source, dest.open("xb") as target:
                    shutil.copyfileobj(source, target)
            manifest = json.loads((stage / "manifest.json").read_bytes())
        if (manifest.get("kind"), manifest.get("project"), manifest.get("format_version")) != ("daily_platform_backup", "gimnast", 1):
            raise ValueError("incompatible backup")
        datetime.fromisoformat(manifest["created_at"])
        db = stage / "database/gimnast.db"
        if _sha256(db) != manifest["database"]["sha256"] or db.stat().st_size != manifest["database"]["size"]:
            raise ValueError("invalid database backup")
        maintenance._check_database_integrity(db)
        validate_bundle_database(db)
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            records = file_records(conn)
        for record in records:
            verify_file_content(record, database_path=db)
        if len([key for key in seen if key.startswith("database/gimnast.db.files/")]) != len(records):
            raise ValueError("unexpected application file")
        if len([key for key in seen if key.startswith("custom_extensions/")]) != manifest["custom_extensions"]["file_count"]:
            raise ValueError("invalid extension manifest")
        verify_backup(stage, manifest["web"])
        python = manifest["python"]
        environment_archive = stage / PYTHON_ARCHIVE
        if (python.get("file") != PYTHON_ARCHIVE or environment_archive.stat().st_size != python.get("size")
                or _sha256(environment_archive) != python.get("sha256")):
            raise ValueError("invalid environment backup")
        yield stage, manifest


def backup_preview(root, name):
    with verified_backup(root, name) as (_, manifest):
        return {"date": manifest["created_at"], "size": manifest["database"]["size"],
                "extensions": manifest["custom_extensions"]["file_count"], "files": len(manifest.get("application_files", {}))}


def restore_offline(*, project_root, name, execution_record, operation_id):
    from bot.application.context import ExecutionContext
    from web_tools.backup import restore_local
    from bot.application.python_environment import restore_local as restore_python
    require_restore_owner(ExecutionContext.from_record(execution_record))
    root = Path(project_root)
    with verified_backup(root, name) as (stage, manifest):
        ext_archive = stage / maintenance.EXTENSIONS_BACKUP_FILENAME
        metadata = maintenance._backup_custom_extensions(stage / "custom_extensions", ext_archive)
        maintenance._restore_database_atomically(stage / "database/gimnast.db", maintenance._database_path(root))
        maintenance._restore_custom_extensions_atomically(ext_archive, metadata, project_root=root)
        restore_local(stage, manifest["web"], root)
        restore_python(stage, manifest["python"], root)
    return {"ok": True}
