"""Consistent SQLite/file snapshots and immutable content promotion."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .file_storage import file_path, file_store_root, verify_file_content


def file_records(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='application_files'").fetchone():
        return []
    return [dict(zip(('file_id', 'size_bytes', 'sha256'), row)) for row in
            conn.execute('SELECT file_id, size_bytes, sha256 FROM application_files ORDER BY file_id')]


def copy_snapshot_files(source_database, destination_database, *, records=None):
    source, destination = Path(source_database), Path(destination_database)
    if records is None:
        with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
            records = file_records(conn)
    if not records:
        return
    root = file_store_root(destination)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for record in records:
        verify_file_content(record, database_path=source)
        target = file_path(record['file_id'], database_path=destination)
        descriptor, temporary = tempfile.mkstemp(prefix='.snapshot-', suffix='.part', dir=root)
        try:
            with os.fdopen(descriptor, 'wb') as output, file_path(record['file_id'], database_path=source).open('rb') as content:
                shutil.copyfileobj(content, output, length=65536)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, target)
            verify_file_content(record, database_path=destination)
        finally:
            Path(temporary).unlink(missing_ok=True)
    sync_file_directory(root)


def sync_file_directory(root):
    if hasattr(os, 'O_DIRECTORY'):
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def copy_database_snapshot(source_path, destination_path):
    """Block publishers/cleanup while copying metadata and its immutable content."""
    source_path, destination_path = Path(source_path), Path(destination_path)
    if source_path.resolve() == destination_path.resolve():
        raise ValueError('cannot overwrite the source database')
    destination_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if destination_path.is_symlink():
        raise ValueError('database snapshot must not be a symbolic link')
    destination_path.unlink(missing_ok=True)
    locker = sqlite3.connect(source_path.resolve().as_uri() + '?mode=rw', uri=True, timeout=30)
    reader = target = None
    try:
        locker.execute('BEGIN IMMEDIATE')
        reader = sqlite3.connect(source_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
        target = sqlite3.connect(destination_path)
        reader.backup(target)
        copy_snapshot_files(source_path, destination_path, records=file_records(target))
        destination_path.chmod(0o600)
    finally:
        if target is not None:
            target.close()
        if reader is not None:
            reader.close()
        locker.rollback()
        locker.close()


def discard_snapshot_files(database_path):
    """Remove only the exact private companion directory of a disposable copy."""
    root = file_store_root(database_path)
    parent = Path(database_path).parent.resolve()
    if root.resolve().parent != parent or root.name != Path(database_path).name + '.files':
        raise ValueError('snapshot content escaped its destination')
    if root.exists():
        shutil.rmtree(root)
