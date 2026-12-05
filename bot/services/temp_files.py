"""Safe bounded helpers for generated files under the project ``tmp/`` root."""

from __future__ import annotations

import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from secrets import token_hex
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[2]
TMP_ROOT = PROJECT_ROOT / "tmp"
DEFAULT_RETENTION_DAYS = 7
MAX_TEMP_WRITE_BYTES = 16 * 1024 * 1024

_NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_PREFIX_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
_SUFFIX_RE = re.compile(r"^\.[a-zA-Z0-9][a-zA-Z0-9._-]{0,15}$")


def normalize_temp_namespace(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if not _NAMESPACE_RE.fullmatch(normalized):
        raise ValueError("invalid temporary-file namespace")
    return normalized


def _safe_root() -> Path:
    root = Path(TMP_ROOT)
    if root.exists() and root.is_symlink():
        raise RuntimeError("temporary-file root must not be a symbolic link")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError("temporary-file root is unavailable")
    return root.resolve()


def _namespace_dir(namespace: object) -> Path:
    normalized = normalize_temp_namespace(namespace)
    root = _safe_root()
    directory = root / normalized
    if directory.exists() and directory.is_symlink():
        raise RuntimeError("temporary-file namespace must not be a symbolic link")
    directory.mkdir(mode=0o700, parents=False, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise RuntimeError("temporary-file namespace is unavailable")
    resolved = directory.resolve()
    if resolved.parent != root:
        raise RuntimeError("temporary-file namespace escaped its root")
    return resolved


def _artifact_name(prefix: object, suffix: object) -> str:
    normalized_prefix = str(prefix or "artifact").strip()
    normalized_suffix = str(suffix or ".tmp").strip()
    if not _PREFIX_RE.fullmatch(normalized_prefix):
        raise ValueError("invalid temporary-file prefix")
    if not _SUFFIX_RE.fullmatch(normalized_suffix):
        raise ValueError("invalid temporary-file suffix")
    return f"{normalized_prefix}_{token_hex(16)}{normalized_suffix}"


@contextmanager
def temporary_download(namespace: str):
    """Keep an exclusive private file through verification and consumption."""
    stream = tempfile.NamedTemporaryFile(dir=_namespace_dir(namespace), prefix='original_', suffix='.bin', delete=False)
    try:
        yield stream
    finally:
        stream.close()
        Path(stream.name).unlink(missing_ok=True)


def write_temp_bytes(
    namespace: object,
    data: bytes | bytearray | memoryview,
    *,
    suffix: object = ".tmp",
    prefix: object = "artifact",
) -> Path:
    """Create and fill one unique regular file without following links."""
    payload = bytes(data)
    if len(payload) > MAX_TEMP_WRITE_BYTES:
        raise ValueError("temporary artifact exceeds the bounded write size")
    directory = _namespace_dir(namespace)
    path = directory / _artifact_name(prefix, suffix)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        view = memoryview(payload)
        written = 0
        while written < len(view):
            chunk = os.write(fd, view[written:])
            if chunk <= 0:
                raise OSError("temporary artifact write made no progress")
            written += chunk
        os.fsync(fd)
    except Exception:
        os.close(fd)
        path.unlink(missing_ok=True)
        raise
    else:
        os.close(fd)
    return path


def write_temp_text(
    namespace: object,
    text: object,
    *,
    suffix: object = ".txt",
    prefix: object = "report",
    encoding: str = "utf-8",
) -> Path:
    return write_temp_bytes(
        namespace,
        str(text).encode(encoding),
        suffix=suffix,
        prefix=prefix,
    )


def resolve_temp_relative_path(
    relative_path: object,
    *,
    require_file: bool = True,
) -> Path:
    """Resolve ``tmp/<namespace>/<file>`` while rejecting traversal and links."""
    raw = str(relative_path or "").replace("\\", "/").strip()
    candidate = Path(raw)
    if (
        not raw.startswith("tmp/")
        or candidate.is_absolute()
        or ".." in candidate.parts
        or len(candidate.parts) < 3
        or len(raw) > 512
    ):
        raise ValueError("temporary path must be a bounded tmp-relative path")
    root = _safe_root()
    normalized_parts = candidate.parts[1:]
    normalize_temp_namespace(normalized_parts[0])
    current = root
    for part in normalized_parts:
        if not part or part in {".", ".."}:
            raise ValueError("temporary path contains an invalid component")
        current = current / part
        if current.exists() and current.is_symlink():
            raise ValueError("temporary path contains a symbolic link")
    resolved = current.resolve(strict=require_file)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("temporary path escaped its root") from exc
    if require_file:
        mode = resolved.stat().st_mode
        if not stat.S_ISREG(mode):
            raise FileNotFoundError("temporary artifact is not a regular file")
    return resolved


def temp_relative_path(path: Path) -> str:
    root = _safe_root()
    original = Path(path)
    if original.is_symlink():
        raise ValueError("artifact path must not be a symbolic link")
    try:
        unresolved_relative = original.absolute().relative_to(root)
    except ValueError as exc:
        raise ValueError("artifact is outside the temporary root") from exc
    current = root
    for part in unresolved_relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("artifact path contains a symbolic link")
    resolved = original.resolve(strict=True)
    try:
        relative = resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("artifact is outside the temporary root") from exc
    if not resolved.is_file():
        raise ValueError("artifact is not a safe regular file")
    return (Path("tmp") / relative).as_posix()


def cleanup_expired_temp_files(
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    now: float | None = None,
) -> dict[str, int]:
    """Remove old entries without following a symlink outside ``tmp/``."""
    days = int(retention_days)
    if days < 1 or days > 365:
        raise ValueError("temporary retention must be between 1 and 365 days")
    root = _safe_root()
    current_time = float(now if now is not None else time.time())
    cutoff = current_time - days * 86400
    counts = {"files": 0, "symlinks": 0, "directories": 0, "errors": 0}

    def visit(directory: Path, expiry_cutoff: float) -> None:
        try:
            entries = list(os.scandir(directory))
        except OSError:
            counts["errors"] += 1
            return
        for entry in entries:
            path = Path(entry.path)
            try:
                info = entry.stat(follow_symlinks=False)
                if entry.is_symlink():
                    if info.st_mtime < expiry_cutoff:
                        path.unlink()
                        counts["symlinks"] += 1
                    continue
                if entry.is_dir(follow_symlinks=False):
                    child_cutoff = (current_time - 7 * 86400
                                    if directory == root and entry.name == "yadreno_uploads" else expiry_cutoff)
                    visit(path, child_cutoff)
                    # Writers create a namespace before opening its random file.
                    # Retain namespace roots, including old empty reused ones.
                    if directory == root or info.st_mtime >= expiry_cutoff:
                        continue
                    try:
                        path.rmdir()
                    except OSError:
                        pass
                    else:
                        counts["directories"] += 1
                    continue
                if entry.is_file(follow_symlinks=False) and info.st_mtime < expiry_cutoff:
                    path.unlink()
                    counts["files"] += 1
            except OSError:
                counts["errors"] += 1

    visit(root, cutoff)
    return counts


def temp_usage() -> dict[str, Any]:
    root = _safe_root()
    files = 0
    bytes_used = 0
    symlinks = 0
    for directory, names, filenames in os.walk(root, followlinks=False):
        base = Path(directory)
        link_directories = [name for name in names if (base / name).is_symlink()]
        symlinks += len(link_directories)
        names[:] = [name for name in names if name not in link_directories]
        for name in filenames:
            path = base / name
            try:
                if path.is_symlink():
                    symlinks += 1
                elif path.is_file():
                    files += 1
                    bytes_used += path.stat().st_size
            except OSError:
                continue
    return {"files": files, "bytes": bytes_used, "symlinks": symlinks}


__all__ = [
    "DEFAULT_RETENTION_DAYS",
    "MAX_TEMP_WRITE_BYTES",
    "PROJECT_ROOT",
    "TMP_ROOT",
    "cleanup_expired_temp_files",
    "normalize_temp_namespace",
    "resolve_temp_relative_path",
    "temp_relative_path",
    "temp_usage",
    "write_temp_bytes",
    "write_temp_text",
]
