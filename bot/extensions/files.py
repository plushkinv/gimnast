"""Scoped package-data and temporary-file facade for extensions."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from bot.services.temp_files import (
    MAX_TEMP_WRITE_BYTES,
    resolve_temp_relative_path,
    temp_relative_path,
    write_temp_bytes,
    write_temp_text,
)
from database.db_extensions import normalize_extension_id

from .registry import get_active_source, require_capability
from .runtime_context import ensure_mutation_allowed


MAX_DATA_FILE_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ExtensionFiles:
    extension_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "extension_id", normalize_extension_id(self.extension_id))

    def write_temp_bytes(
        self,
        data: bytes | bytearray | memoryview,
        *,
        suffix: str = ".tmp",
        prefix: str = "artifact",
    ) -> str:
        ensure_mutation_allowed("files.write_temp")
        require_capability("storage", extension_id=self.extension_id)
        path = write_temp_bytes(
            self.extension_id,
            data,
            suffix=suffix,
            prefix=prefix,
        )
        return temp_relative_path(path)

    def write_temp_text(
        self,
        text: object,
        *,
        suffix: str = ".txt",
        prefix: str = "report",
    ) -> str:
        ensure_mutation_allowed("files.write_temp")
        require_capability("storage", extension_id=self.extension_id)
        path = write_temp_text(
            self.extension_id,
            text,
            suffix=suffix,
            prefix=prefix,
        )
        return temp_relative_path(path)

    def read_temp_bytes(self, relative_path: str) -> bytes:
        require_capability("storage", extension_id=self.extension_id)
        normalized = str(relative_path or "").replace("\\", "/")
        parts = Path(normalized).parts
        if len(parts) < 3 or parts[0] != "tmp" or parts[1] != self.extension_id:
            raise PermissionError("extension can read only its own temporary files")
        path = resolve_temp_relative_path(normalized)
        if path.stat().st_size > MAX_TEMP_WRITE_BYTES:
            raise ValueError("temporary file exceeds the bounded read size")
        return path.read_bytes()

    def delete_temp(self, relative_path: str) -> bool:
        ensure_mutation_allowed("files.delete_temp")
        require_capability("storage", extension_id=self.extension_id)
        normalized = str(relative_path or "").replace("\\", "/")
        parts = Path(normalized).parts
        if len(parts) < 3 or parts[0] != "tmp" or parts[1] != self.extension_id:
            raise PermissionError("extension can delete only its own temporary files")
        path = resolve_temp_relative_path(normalized)
        path.unlink()
        return True

    def read_data_bytes(self, relative_path: str) -> bytes:
        require_capability("storage", extension_id=self.extension_id)
        path = self._data_path(relative_path, require_file=True)
        if path.stat().st_size > MAX_DATA_FILE_BYTES:
            raise ValueError("extension data file exceeds the bounded read size")
        return path.read_bytes()

    def read_data_text(self, relative_path: str) -> str:
        return self.read_data_bytes(relative_path).decode("utf-8")

    def write_data_bytes(
        self,
        relative_path: str,
        data: bytes | bytearray | memoryview,
    ) -> str:
        ensure_mutation_allowed("files.write_data")
        require_capability("storage", extension_id=self.extension_id)
        payload = bytes(data)
        if len(payload) > MAX_DATA_FILE_BYTES:
            raise ValueError("extension data file exceeds the bounded write size")
        path = self._data_path(relative_path, require_file=False)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(temporary, flags, 0o600)
        try:
            view = memoryview(payload)
            written = 0
            while written < len(view):
                count = os.write(descriptor, view[written:])
                if count <= 0:
                    raise OSError("extension data write made no progress")
                written += count
            os.fsync(descriptor)
        except Exception:
            os.close(descriptor)
            temporary.unlink(missing_ok=True)
            raise
        else:
            os.close(descriptor)
        os.replace(temporary, path)
        return f"data/{path.relative_to(self._data_root()).as_posix()}"

    def write_data_text(self, relative_path: str, text: object) -> str:
        return self.write_data_bytes(relative_path, str(text).encode("utf-8"))

    def _data_root(self) -> Path:
        source = get_active_source(self.extension_id)
        if source is None or source.kind != "package":
            raise ValueError("persistent data files require a package extension")
        root = source.path / "data"
        if root.exists() and root.is_symlink():
            raise ValueError("extension data directory must not be a symbolic link")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return root.resolve()

    def _data_path(self, relative_path: str, *, require_file: bool) -> Path:
        raw = str(relative_path or "").replace("\\", "/").strip().removeprefix("data/")
        candidate = Path(raw)
        if (
            not raw
            or candidate.is_absolute()
            or any(part in {"", ".", ".."} for part in candidate.parts)
            or len(raw) > 384
        ):
            raise ValueError("extension data path is invalid")
        root = self._data_root()
        unresolved = root / candidate
        current = root
        for part in candidate.parts:
            current = current / part
            if current.exists() and current.is_symlink():
                raise ValueError("extension data path contains a symbolic link")
        path = unresolved.resolve(strict=require_file)
        if root not in path.parents:
            raise ValueError("extension data path escapes its namespace")
        if require_file and (path.is_symlink() or not path.is_file()):
            raise FileNotFoundError("extension data file is unavailable")
        return path


__all__ = ["ExtensionFiles", "MAX_DATA_FILE_BYTES"]
