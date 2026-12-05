"""Shared file metadata and media signature validation."""

import re


def validate_file_metadata(*, media_type: str, mime_type: str, file_name: str, head: bytes) -> tuple[str, str]:
    if media_type not in {"photo", "video", "audio", "document"}:
        raise ValueError("unsupported attachment type")
    mime = mime_type.partition(";")[0].strip().lower()
    if media_type == "photo":
        detected = ("image/png" if head.startswith(b"\x89PNG\r\n\x1a\n") else
                    "image/jpeg" if head.startswith(b"\xff\xd8\xff") else
                    "image/gif" if head.startswith((b"GIF87a", b"GIF89a")) else
                    "image/webp" if head.startswith(b"RIFF") and head[8:12] == b"WEBP" else None)
        if detected is None or mime not in {detected, "application/octet-stream", ""}:
            raise ValueError("unsupported attachment content")
        mime = detected
    elif media_type == "video" and mime not in {"video/mp4", "video/webm", "video/quicktime"}:
        raise ValueError("unsupported attachment content type")
    elif media_type == "audio" and mime not in {"audio/mpeg", "audio/ogg", "audio/wav", "audio/x-wav", "audio/mp4", "audio/webm"}:
        raise ValueError("unsupported attachment content type")
    elif media_type == "document":
        mime = mime if re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", mime) else "application/octet-stream"
    if media_type in {"audio", "video"}:
        signatures = {
            "video/mp4": head[4:8] == b"ftyp", "video/quicktime": head[4:8] == b"ftyp",
            "audio/mp4": head[4:8] == b"ftyp", "video/webm": head.startswith(b"\x1a\x45\xdf\xa3"),
            "audio/webm": head.startswith(b"\x1a\x45\xdf\xa3"), "audio/ogg": head.startswith(b"OggS"),
            "audio/mpeg": head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 255 and head[1] & 224 == 224),
            "audio/wav": head.startswith(b"RIFF") and head[8:12] == b"WAVE",
            "audio/x-wav": head.startswith(b"RIFF") and head[8:12] == b"WAVE",
        }
        if not signatures.get(mime):
            raise ValueError("unsupported attachment content")
    name = re.sub(r"[\x00-\x1f\x7f\\/:]", "_", file_name)[:200].strip(". ") or "attachment"
    return name, mime

