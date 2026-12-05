"""Synchronization of the stock and extension-owned command menu."""

from __future__ import annotations

from aiogram.types import BotCommand

from bot.application.context import ExecutionContext
from bot.services.locale import installation_locale, installation_timezone
from bot.utils.extension_commands import get_extension_command_definitions
from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
from bot.utils.text import html_to_plain_text


STOCK_BOT_COMMANDS = (
    "start", "help", "support", "catalog", "orders", "accesses", "quotas",
    "balance", "topup", "promo", "forms", "workflows", "id",
)


async def sync_bot_commands(bot) -> list[BotCommand]:
    """Publish public command descriptions in the installation's selected locale."""
    execution = ExecutionContext(
        actor_id=None, source="system", request_id="bot-commands:sync", correlation_id="bot-commands:sync",
        locale=installation_locale(), timezone=installation_timezone(),
    )
    commands: list[BotCommand] = []
    for command in STOCK_BOT_COMMANDS:
        page_key = f"bot_command_{command}"
        prepared = await prepare_page_render(bot, page_key, execution=execution)
        if not isinstance(prepared, PreparedPageRender) or prepared.page_key != page_key:
            raise RuntimeError(f"command description page unavailable: {command}")
        description = html_to_plain_text(prepared.text).strip()
        if not 1 <= len(description) <= 256:
            raise ValueError(f"command description must contain 1..256 characters: {command}")
        commands.append(BotCommand(command=command, description=description))
    stock_names = set(STOCK_BOT_COMMANDS)
    commands.extend(
        BotCommand(command=item.command, description=item.description)
        for item in get_extension_command_definitions()
        if item.command not in stock_names
    )
    await bot.set_my_commands(commands)
    bot.command_language = execution.locale
    return commands


async def watch_command_language(bot) -> None:
    """Refresh the existing command menu after a live installation setting change."""
    import asyncio
    import logging
    while True:
        await asyncio.sleep(15)
        try:
            if getattr(bot, 'command_language', None) != installation_locale():
                await sync_bot_commands(bot)
        except Exception:
            logging.getLogger(__name__).exception('Command language synchronization failed')


__all__ = ["STOCK_BOT_COMMANDS", "sync_bot_commands"]
