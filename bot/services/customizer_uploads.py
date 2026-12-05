"""Shared bounded uploads for Telegram and the Mini App customizer."""
from __future__ import annotations

import io
import os
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from bot.services import temp_files

MAX_FILES = 5
MAX_BYTES = 10 * 1024 * 1024
RETENTION_DAYS = 7
NAMESPACE = "yadreno_uploads"


@dataclass(frozen=True)
class CustomizerUpload:
    path: Path
    filename: str
    content_type: str = "application/octet-stream"
    audio_kind: Literal["voice", "recording"] | None = None


class UploadLimitError(ValueError):
    pass


class BoundedUploadBuffer(io.BytesIO):
    """Stop a remote stream at the actual byte limit, regardless of metadata."""

    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_BYTES:
            raise UploadLimitError("upload exceeds 10 MiB")
        return super().write(data)


def safe_filename(value: str | None, fallback: str = "attachment.bin") -> str:
    name = str(value or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = "".join(char for char in name if char >= " " and char != "\x7f")[:180]
    return name if name not in {"", ".", ".."} else fallback


def save_upload(data: bytes, *, filename: str, content_type: str = "application/octet-stream",
                audio_kind: Literal["voice", "recording"] | None = None) -> CustomizerUpload:
    if len(data) > MAX_BYTES:
        raise UploadLimitError("upload exceeds 10 MiB")
    if not data:
        raise ValueError("empty upload")
    if audio_kind not in {None, "voice", "recording"}:
        raise ValueError("invalid audio kind")
    path = temp_files.write_temp_bytes(NAMESPACE, data, suffix=".bin", prefix="upload")
    return CustomizerUpload(path, safe_filename(filename), content_type, audio_kind)


def attachment_sources(uploads: list[CustomizerUpload]) -> list[dict[str, str]]:
    """Return metadata in the exact order of the multipart file fields."""
    if not 1 <= len(uploads) <= MAX_FILES:
        raise UploadLimitError("upload count must be between one and five")
    sources = []
    for upload in uploads:
        relative = temp_files.temp_relative_path(upload.path)
        path = temp_files.resolve_temp_relative_path(relative)
        if path.parent.name != NAMESPACE:
            raise ValueError("attachment is outside the upload namespace")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('attachment must be a regular file without hard links')
        if not 0 < info.st_size <= MAX_BYTES:
            raise UploadLimitError("invalid upload size")
        expires = info.st_mtime + RETENTION_DAYS * 86400
        if expires <= datetime.now(timezone.utc).timestamp():
            raise ValueError("attachment has expired")
        sources.append({"filename": safe_filename(upload.filename), "source_path": relative,
                        "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat()})
    return sources


def open_upload(upload: CustomizerUpload):
    """Open the validated regular source without following a final symlink."""
    attachment_sources([upload])
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    stream = os.fdopen(os.open(upload.path, flags), "rb")
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_BYTES:
        stream.close()
        raise ValueError('attachment changed before reading')
    return stream
