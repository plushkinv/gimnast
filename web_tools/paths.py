"""Installation-owned paths, atomic metadata and protected backup material."""
from __future__ import annotations

import json
import contextlib
import hashlib
import os
import re
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PERSISTENT = ('ui_project', 'web_runtime')
SOURCE_IGNORED = frozenset({'node_modules', '__pycache__', '.git'})
BACKUP_ARCHIVE = 'ui-backup.zip'
BACKUP_MANIFEST = 'ui-backup.json'


def relative_name(value, *, hidden=False):
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or any(ord(c) < 32 for c in value) or value.startswith('/')):
        raise ValueError('invalid relative UI path')
    parts = value.split('/')
    if any(part in {'', '.', '..'} or not hidden and part.startswith('.') for part in parts):
        raise ValueError('invalid relative UI path')
    return PurePosixPath(value).as_posix()


def local_path(root, relative, *, directory=False, hidden=False):
    """Never follow links into installation data outside the selected tree."""
    root = Path(root)
    if any(parent.is_symlink() for parent in (root, *root.parents)):
        raise ValueError('UI root must not be a symbolic link')
    root = root.resolve()
    if directory:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root
    for part in relative_name(relative, hidden=hidden).split('/'):
        target = target / part
        if target.is_symlink():
            raise ValueError('UI paths must not contain symbolic links')
        if directory:
            target.mkdir(exist_ok=True, mode=0o700)
    if not target.resolve().is_relative_to(root):
        raise ValueError('UI path escapes its root')
    return target


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def atomic_write(path, content, *, mode=0o600):
    path = Path(path)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('metadata paths must not be symbolic links')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            os.fchmod(stream.fileno(), mode) if hasattr(os, 'fchmod') else None
            stream.write(content); stream.flush(); os.fsync(stream.fileno())
        _commit_file(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _commit_file(temporary, path):
    """Publish one complete file after its caller has flushed its contents."""
    path = Path(path)
    os.replace(temporary, path)
    if os.name != 'nt':
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


@contextlib.contextmanager
def publication_lock(runtime):
    """Serialize publication changes and protected captures using only stdlib."""
    path = local_path(runtime, 'locks', directory=True) / 'publication.lock'
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0); stream.write(b'0'); stream.flush(); stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == 'nt':
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


