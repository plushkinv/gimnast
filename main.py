"""«Гимнаст» Telegram bot entry point."""

from __future__ import annotations

import asyncio
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from bot.application.python_environment import enter_runtime, RuntimeEnvironmentChanged

if __name__ == '__main__':
    enter_runtime(Path(__file__).resolve().parent)

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage

from bot.handlers.admin import admin_router
from bot.handlers.user import router as user_router
from bot.services.scheduler import run_daily_tasks, run_update_check_scheduler
from config import BOT_TOKEN

LOG_DIR = Path(__file__).resolve().parent / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [%(name)s] - %(message)s",
    handlers=[
        logging.StreamHandler(),
        RotatingFileHandler(
            LOG_DIR / "bot.log",
            maxBytes=1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        ),
    ],
)
logging.getLogger("aiohttp").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


async def _notify_update_block(bot: Bot) -> None:
    from bot.utils.background_page_delivery import send_background_page
    from bot.utils.update_block import get_blocked_message, is_update_blocked
    from bot.adapters.telegram.authorization import permission_recipients

    if not is_update_blocked():
        return
    for admin_id in permission_recipients("core.updates.manage"):
        try:
            await send_background_page(
                bot, telegram_id=admin_id, request_id=f"startup:update-block:{admin_id}",
                page_key="admin_update_blocked",
                context={"data": {"authored_message": get_blocked_message(), "notification": True}},
            )
        except Exception as exc:
            logger.warning("Cannot notify admin %s about update block: %s", admin_id, exc)


async def _activate_pending_update(bot: Bot) -> None:
    from bot.services.update_rollback import (
        acknowledge_pending_update,
        notify_pending_rollback_result,
        notify_pending_update_result,
        pending_update_health_exists,
        wait_for_pending_update_acceptance,
    )

    if pending_update_health_exists():
        acknowledged = await asyncio.to_thread(acknowledge_pending_update)
        if not acknowledged:
            raise RuntimeError("Pending update health record could not be acknowledged")
        if not await wait_for_pending_update_acceptance():
            raise RuntimeError("Update manager did not release the bot after acknowledgement")

    try:
        await notify_pending_rollback_result(bot)
    except Exception as exc:
        logger.warning("Cannot deliver rollback result: %s", exc)

    async def deliver_update_result() -> None:
        try:
            await notify_pending_update_result(bot)
        except Exception as exc:
            logger.warning("Cannot deliver update result: %s", exc)

    bot.pending_update_result_task = asyncio.create_task(deliver_update_result())


async def on_startup(bot: Bot) -> None:
    """Initialize schema, identity, and retained platform services."""
    logger.info("Starting «Гимнаст»")
    from bot.extensions.candidates import initialize_extensions_on_startup

    extension_result, extension_activation = await initialize_extensions_on_startup()
    if extension_result.failed:
        logger.warning("Extension load failures: %s", sorted(extension_result.failed))

    from bot.adapters.telegram.authorization import initialize_authorization
    from bot.services.bot_commands import sync_bot_commands, watch_command_language
    from bot.services.yadreno_admin import recover_active_dialogs_on_startup
    from bot.services.yadreno_admin_core_guard import (
        recover_core_guards_on_startup,
        recover_individual_checkpoint_on_startup,
    )
    from bot.utils.page_renderer import validate_required_pages
    from bot.utils.telegram_links import load_telegram_link_domain
    from bot.utils.update_block import try_unblock
    from config import ADMIN_IDS
    from database.requests import expire_interaction_runtime, sync_form_session_statuses

    identity_bootstrapped = initialize_authorization(ADMIN_IDS)
    required_pages = validate_required_pages()
    load_telegram_link_domain()
    bot_info = await bot.get_me()
    bot.my_username = bot_info.username
    from web_api.app import prepare_application_http_server

    bot.extension_webhook_server = await prepare_application_http_server(bot)
    try:
        await _activate_pending_update(bot)
    except BaseException:
        if bot.extension_webhook_server is not None:
            await bot.extension_webhook_server.stop()
            bot.extension_webhook_server = None
        raise
    if bot.extension_webhook_server is not None:
        bot.extension_webhook_server.admit()

    expired_sessions, expired_actions = expire_interaction_runtime()
    form_recovery = sync_form_session_statuses()
    try_unblock()
    await recover_core_guards_on_startup()
    await recover_individual_checkpoint_on_startup()

    await sync_bot_commands(bot)

    from bot.services.domain_events import recover_domain_event_runtime
    from bot.services.payments import recover_payment_runtime
    from bot.services.workflow_runtime import recover_workflow_runtime
    from bot.application.interaction_delivery import drain_initial_prompts

    from bot.application.context import ExecutionContext
    from bot.services.locale import installation_locale, installation_timezone
    from bot.application.ports import presentation_scope
    from bot.adapters.telegram.workflows import TelegramPresentation

    startup_execution = ExecutionContext(
        None, "system", "startup:recovery", "startup:recovery",
        locale=installation_locale(), timezone=installation_timezone(),
    )
    with presentation_scope(TelegramPresentation(bot)):
        payment_recovery = await recover_payment_runtime(execution=startup_execution, check_providers=False)
        workflow_recovery = await recover_workflow_runtime()
        event_recovery = await recover_domain_event_runtime()
        await drain_initial_prompts(limit=100)
    logger.info(
        "Platform initialized: bot=@%s pages=%s extensions=%s identity_bootstrap=%s expired_interactions=%s expired_actions=%s form_recovery=%s payment_recovery=%s workflow_recovery=%s event_recovery=%s extension_activation=%s",
        bot_info.username,
        required_pages,
        len(extension_result.loaded),
        identity_bootstrapped,
        expired_sessions,
        expired_actions,
        form_recovery,
        payment_recovery,
        workflow_recovery,
        event_recovery,
        extension_activation,
    )
    try:
        with presentation_scope(TelegramPresentation(bot)):
            await recover_active_dialogs_on_startup(bot)
    except Exception as exc:
        logger.warning("Yadreno Admin dialog recovery failed: %s", exc)
    await _notify_update_block(bot)

    bot.background_tasks = [
        asyncio.create_task(watch_command_language(bot), name="gimnast-command-language"),
        asyncio.create_task(run_daily_tasks(bot), name="gimnast-daily-backup"),
        asyncio.create_task(run_update_check_scheduler(bot), name="gimnast-update-check"),
    ]


async def _cancel_task(task: asyncio.Task | None) -> None:
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def on_shutdown(bot: Bot) -> None:
    """Stop retained background work without external runtime clients."""
    tasks = list(getattr(bot, "background_tasks", ()))
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    bot.background_tasks = []
    await _cancel_task(getattr(bot, "pending_update_result_task", None))
    webhook_server = getattr(bot, "extension_webhook_server", None)
    if webhook_server is not None:
        await webhook_server.stop()
    bot.extension_webhook_server = None
    logger.info("«Гимнаст» stopped")


def build_dispatcher() -> Dispatcher:
    """Build the dispatcher with the retained middleware and routers."""
    from bot.middlewares.bot_blocked import BotBlockedResetMiddleware
    from bot.middlewares.interaction_input import InteractionInputMiddleware
    from bot.middlewares.extension_telegram_events import ExtensionTelegramEventsMiddleware
    from bot.middlewares.telegram_context import TelegramContextMiddleware
    from bot.middlewares.account_link import AccountLinkMiddleware

    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.message.outer_middleware(AccountLinkMiddleware())
    dispatcher.callback_query.outer_middleware(AccountLinkMiddleware())
    telegram_context = TelegramContextMiddleware()
    blocked_reset = BotBlockedResetMiddleware()
    interaction_input = InteractionInputMiddleware()
    dispatcher.message.outer_middleware(telegram_context)
    dispatcher.callback_query.outer_middleware(telegram_context)
    for event_type in (
        "message",
        "edited_message",
        "channel_post",
        "edited_channel_post",
        "callback_query",
        "my_chat_member",
        "chat_member",
    ):
        observer = getattr(dispatcher, event_type)
        if event_type not in {"message", "callback_query"}:
            observer.outer_middleware(telegram_context)
        observer.outer_middleware(ExtensionTelegramEventsMiddleware(event_type))
    dispatcher.message.outer_middleware(blocked_reset)
    dispatcher.callback_query.outer_middleware(blocked_reset)
    dispatcher.message.outer_middleware(interaction_input)
    dispatcher.callback_query.outer_middleware(interaction_input)
    dispatcher.include_router(admin_router)
    dispatcher.include_router(user_router)

    from aiogram.exceptions import TelegramNetworkError
    from aiogram.types import ErrorEvent
    from bot.utils.callbacks import is_expired_callback_error

    @dispatcher.errors()
    async def global_error_handler(event: ErrorEvent) -> bool:
        exception = event.exception
        if isinstance(exception, TelegramNetworkError):
            logger.warning("Telegram API is unavailable: %s", exception)
            return True
        if is_expired_callback_error(exception):
            logger.warning("Expired Telegram callback: %s", exception)
            return True
        logger.error("Unhandled bot error: %s", exception, exc_info=True)
        return True

    dispatcher.startup.register(on_startup)
    dispatcher.shutdown.register(on_shutdown)
    return dispatcher


async def main() -> None:
    """Start long polling with the centralized safe Telegram session."""
    from bot.middlewares.parse_mode_fallback import SafeParseSession
    from bot.adapters.telegram.payments import configure_telegram_payment_transport

    bot = Bot(token=BOT_TOKEN, session=SafeParseSession())
    configure_telegram_payment_transport(bot)
    dispatcher = build_dispatcher()
    # Pending updates may contain a payment confirmation not yet persisted locally.
    await bot.delete_webhook(drop_pending_updates=False)
    try:
        await dispatcher.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except RuntimeEnvironmentChanged:
        enter_runtime(Path(__file__).resolve().parent)
        raise
    except (KeyboardInterrupt, SystemExit):
        logger.info("Stop signal received")
