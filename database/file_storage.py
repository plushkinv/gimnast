"""Private immutable file content; filenames are generated server identities."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

from . import connection


MAX_FILE_BYTES = 20 * 1024 * 1024


def file_store_root(database_path=None) -> Path:
    database = Path(database_path or connection.DB_PATH)
    root = database.with_name(database.name + '.files')
    if root.is_symlink():
        raise ValueError('file store must not be a symbolic link')
    return root


def file_path(file_id: str, *, database_path=None) -> Path:
    if not isinstance(file_id, str) or not re.fullmatch('[a-f0-9]{32}', file_id):
        raise ValueError('invalid file identity')
    path = file_store_root(database_path) / file_id
    if path.is_symlink():
        raise ValueError('file content must not be a symbolic link')
    return path


def read_file_content(record, *, database_path=None) -> bytes:
    path = file_path(record['file_id'], database_path=database_path)
    with path.open('rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError('file content must be a regular file')
        content = source.read(MAX_FILE_BYTES + 1)
    if len(content) != record['size_bytes'] or hashlib.sha256(content).hexdigest() != record['sha256']:
        raise ValueError('file content integrity failed')
    return content


def verify_file_content(record, *, database_path=None) -> None:
    path = file_path(record['file_id'], database_path=database_path)
    digest, size = hashlib.sha256(), 0
    with path.open('rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError('file content must be a regular file')
        for chunk in iter(lambda: source.read(65536), b''):
            size += len(chunk)
            if size > MAX_FILE_BYTES:
                raise ValueError('file content integrity failed')
            digest.update(chunk)
    if size != record['size_bytes'] or digest.hexdigest() != record['sha256']:
        raise ValueError('file content integrity failed')
