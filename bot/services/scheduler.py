"""Background jobs retained by the clean platform foundation."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile

from bot.utils.git_utils import check_for_updates
from bot.utils.background_page_delivery import send_background_page
from bot.utils.update_block import get_blocked_message, is_update_blocked, try_unblock
from bot.adapters.telegram.authorization import permission_recipients
from bot.services.operations_backup import (
    MANAGED_ARCHIVE_MARKER,
    create_operations_backup,
)
from config import GITHUB_REPO_URL
from database.requests import get_setting, is_update_notifications_enabled

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKUP_DIR = str(PROJECT_ROOT / "backup")
BACKUP_RETENTION_DAYS = 7


def get_seconds_until(target_hour: int, target_minute: int, *, now: datetime | None = None) -> int:
    """Return seconds until the next local occurrence of a daily time."""
    current = now or datetime.now().astimezone()
    target = current.replace(
        hour=max(0, min(int(target_hour), 23)),
        minute=max(0, min(int(target_minute), 59)),
        second=0,
        microsecond=0,
    )
    if target <= current:
        target += timedelta(days=1)
    return max(1, int((target - current).total_seconds()))


def _parse_daily_time(setting_key: str, default: str) -> tuple[int, int, str]:
    value = str(get_setting(setting_key, default) or default).strip()
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError
    except (TypeError, ValueError):
        logger.warning("Invalid %s value %r; using %s", setting_key, value, default)
        hour, minute = (int(part) for part in default.split(":", 1))
        value = default
    return hour, minute, value


def create_backup_archive() -> Path:
    """Create one verified database and custom-extension platform archive."""
    backup_root = Path(BACKUP_DIR)
    return create_operations_backup(
        project_root=PROJECT_ROOT,
        backup_root=backup_root,
    )


def cleanup_old_backups(*, retention_days: int = BACKUP_RETENTION_DAYS) -> int:
    """Delete expired regular backup files from the configured backup directory."""
    backup_root = Path(BACKUP_DIR)
    if not backup_root.is_dir() or backup_root.is_symlink():
        return 0
    cutoff = datetime.now().timestamp() - max(1, int(retention_days)) * 86400
    removed = 0
    for path in backup_root.iterdir():
        if (
            path.is_file()
            and not path.is_symlink()
            and (
                "__database__gimnast.db" in path.name
                or path.name.endswith(MANAGED_ARCHIVE_MARKER)
            )
            and path.stat().st_mtime < cutoff
        ):
            if path.name.endswith('__database__gimnast.db'):
                from database.file_snapshots import discard_snapshot_files
                discard_snapshot_files(path)
            path.unlink()
            removed += 1
    return removed


async def _notify_backup_result(bot: Bot, backup_path: Path | None, error: Exception | None) -> None:
    for admin_id in permission_recipients("core.system.manage"):
        try:
            if backup_path is not None:
                from bot.adapters.telegram.context import build_telegram_execution_context
                from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
                from bot.utils.text import send_media_or_text

                execution = build_telegram_execution_context(
                    telegram_id=admin_id, request_id=f"scheduled:backup:{admin_id}",
                )
                prepared = await prepare_page_render(
                    bot, "system_backup_document", execution=execution,
                    context={"telegram_id": admin_id}, media_policy="runtime",
                    runtime_media=FSInputFile(backup_path), runtime_media_type="document",
                )
                if not isinstance(prepared, PreparedPageRender) or prepared.page_key != "system_backup_document":
                    continue
                await send_media_or_text(
                    bot, chat_id=admin_id, text=prepared.text, media=prepared.media,
                    media_type=prepared.media_type, reply_markup=prepared.reply_markup,
                )
            else:
                await send_background_page(
                    bot, telegram_id=admin_id, request_id=f"scheduled:backup:{admin_id}",
                    page_key="system_backup_failed", context={"data": {"error_kind": type(error).__name__}},
                )
        except Exception as delivery_error:
            logger.warning("Cannot deliver backup status to admin %s: %s", admin_id, delivery_error)


async def run_daily_tasks(bot: Bot) -> None:
    """Create a daily platform archive and remove expired managed backups."""
    logger.info("Daily platform scheduler started")
    while True:
        try:
            hour, minute, label = _parse_daily_time("backup_time", "03:00")
            await asyncio.sleep(get_seconds_until(hour, minute))
            backup_path: Path | None = None
            error: Exception | None = None
            try:
                backup_path = await asyncio.to_thread(create_backup_archive)
                await asyncio.to_thread(cleanup_old_backups)
            except Exception as exc:
                error = exc
                logger.exception("Daily platform backup failed")
            await _notify_backup_result(bot, backup_path, error)
            logger.info("Daily backup cycle %s completed", label)
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            logger.info("Daily platform scheduler stopped")
            raise
        except Exception:
            logger.exception("Unexpected daily scheduler failure")
            await asyncio.sleep(3600)


async def check_and_notify_updates(bot: Bot) -> None:
    """Check the configured Git source and notify administrators about updates."""
    if not is_update_notifications_enabled():
        return
    if not GITHUB_REPO_URL:
        logger.warning("Git repository URL is not configured; update check skipped")
        return
    await asyncio.to_thread(try_unblock)
    if is_update_blocked():
        for admin_id in permission_recipients("core.updates.manage"):
            try:
                await send_background_page(
                    bot, telegram_id=admin_id, request_id=f"scheduled:update-block:{admin_id}",
                    page_key="admin_update_blocked",
                    context={"data": {"authored_message": get_blocked_message(), "notification": True}},
                )
            except Exception as exc:
                logger.warning("Cannot notify admin %s about update block: %s", admin_id, exc)
        return

    try:
        success, commits_behind, change_data, _, _, is_beta_only = await asyncio.to_thread(check_for_updates)
    except Exception:
        logger.exception("Managed update check failed")
        return
    if not success or commits_behind <= 0 or is_beta_only:
        return
    for admin_id in permission_recipients("core.updates.manage"):
        try:
            await send_background_page(
                bot, telegram_id=admin_id, request_id=f"scheduled:update:{admin_id}",
                page_key="system_update_available", context={"data": {
                    "commits_behind": commits_behind, "commit_log": change_data["commit_log"],
                }},
            )
        except Exception as exc:
            logger.warning("Cannot notify admin %s about update: %s", admin_id, exc)


async def run_update_check_scheduler(bot: Bot) -> None:
    """Run the managed update check once per day."""
    logger.info("Managed update scheduler started")
    while True:
        try:
            hour, minute, _ = _parse_daily_time("update_check_time", "12:00")
            await asyncio.sleep(get_seconds_until(hour, minute))
            await check_and_notify_updates(bot)
            await asyncio.sleep(300)
        except asyncio.CancelledError:
            logger.info("Managed update scheduler stopped")
            raise
        except Exception:
            logger.exception("Unexpected update scheduler failure")
            await asyncio.sleep(3600)


__all__ = [
    "BACKUP_DIR",
    "check_and_notify_updates",
    "cleanup_old_backups",
    "create_backup_archive",
    "get_seconds_until",
    "run_daily_tasks",
    "run_update_check_scheduler",
]
