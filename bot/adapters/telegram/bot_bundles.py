"""Move authored Core media between Telegram bot identities during maintenance."""
from __future__ import annotations

import asyncio
from pathlib import Path, PurePosixPath
import shutil

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import FSInputFile

from bot.services import update_rollback as maintenance
from bot.services.bot_bundle_archive import MEDIA_TYPES
from bot.utils.text import send_media_or_text
from database.db_bot_bundles import bundle_media_references, replace_bundle_media
from .media_assets import uploaded_media_id


async def _send_file(bot, recipient: int, media, kind: str):
    """One sequential upload; honour Telegram's explicit rate-limit response once."""
    try:
        return await send_media_or_text(bot, chat_id=recipient, text="", media=media, media_type=kind)
    except TelegramRetryAfter as exc:
        await asyncio.sleep(exc.retry_after)
        return await send_media_or_text(bot, chat_id=recipient, text="", media=media, media_type=kind)


async def _upload_reference(bot, recipient: int, media, kind: str) -> str:
    message = await _send_file(bot, recipient, media, kind)
    try:
        return await uploaded_media_id(bot, recipient, message, kind)
    except ValueError as exc:
        raise ValueError("bundle_media_upload_failed") from exc
    finally:
        await asyncio.sleep(1)


def _local_media(root: Path, reference: str) -> Path:
    parts = reference.split("/")
    if "\\" in reference or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("bundle_media_path_invalid")
    path = root
    for part in parts:
        path /= part
        if path.is_symlink():
            raise ValueError("bundle_media_path_invalid")
    path = maintenance._ensure_inside(path, root / "custom_extensions")
    if not path.is_file():
        raise ValueError("bundle_media_missing")
    return path


async def export_media(bot, *, database_path: Path, directory: Path, project_root: Path, recipient: int):
    """Package each known reference once, deduplicating identical downloaded bytes."""
    directory.mkdir(mode=0o700)
    media = {}
    entries = {}
    replacements = {}
    for index, (reference, kind) in enumerate(bundle_media_references(database_path)):
        if kind not in MEDIA_TYPES:
            raise ValueError("bundle_media_type_invalid")
        temporary = directory / "download.tmp"
        try:
            if reference.startswith("custom_extensions/"):
                local = _local_media(project_root, reference)
                shutil.copyfile(local, temporary)
                filename = local.name
            else:
                file_id = reference
                if reference.startswith(("https://", "http://")):
                    # Let Telegram resolve an authored URL through its existing
                    # media API; no second arbitrary-URL downloader is introduced.
                    file_id = await _upload_reference(bot, recipient, reference, kind)
                remote = await bot.get_file(file_id)
                if not remote.file_path:
                    raise ValueError("bundle_media_missing")
                await bot.download_file(remote.file_path, destination=temporary, timeout=60)
                filename = PurePosixPath(remote.file_path).name
            if not temporary.is_file() or not temporary.stat().st_size:
                raise ValueError("bundle_media_missing")
            digest = maintenance._sha256_file(temporary)
            target = directory / digest
            if digest not in entries:
                temporary.replace(target)
                entries[digest] = (target, Path(digest))
            key = f"m{index}"
            media[key] = {"file": f"media/{digest}", "type": kind, "filename": filename[:160]}
            replacements[(reference, kind)] = f"bundle:{key}"
        except Exception as exc:
            raise ValueError("bundle_media_download_failed") from exc
        finally:
            temporary.unlink(missing_ok=True)
    replace_bundle_media(database_path, replacements)
    return media, list(entries.values())


async def import_media(bot, *, database_path: Path, root: Path, media: dict, recipient: int) -> None:
    """Upload into the destination bot, then update only the staged database."""
    replacements = {}
    uploaded = {}
    for key, entry in media.items():
        identity = (entry["file"], entry["type"])
        if identity not in uploaded:
            try:
                uploaded[identity] = await _upload_reference(
                    bot, recipient, FSInputFile(root / entry["file"], filename=entry["filename"]), entry["type"],
                )
            except Exception as exc:
                raise ValueError("bundle_media_upload_failed") from exc
        replacements[(f"bundle:{key}", entry["type"])] = uploaded[identity]
    replace_bundle_media(database_path, replacements)


async def run_media_transfer(operation: str, **arguments):
    """Own one short-lived Bot session; the polling and worker processes are stopped."""
    from aiogram import Bot
    from config import BOT_TOKEN

    bot = Bot(token=BOT_TOKEN)
    try:
        return await (export_media(bot, **arguments) if operation == "export" else import_media(bot, **arguments))
    finally:
        await bot.session.close()
