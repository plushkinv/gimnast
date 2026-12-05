"""Separate durable scheduler/background-job process for «Гимнаст»."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from logging.handlers import RotatingFileHandler
from pathlib import Path

from bot.application.python_environment import enter_runtime, RuntimeEnvironmentChanged

if __name__ == '__main__':
    enter_runtime(Path(__file__).resolve().parent)

from aiogram import Bot

from bot.worker.runtime import DurableWorker
from config import ADMIN_IDS, BOT_TOKEN


LOG_DIR = Path(__file__).resolve().parent / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [%(name)s] - %(message)s",
    handlers=[
        logging.StreamHandler(),
        RotatingFileHandler(
            LOG_DIR / "worker.log",
            maxBytes=1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger(__name__)


async def run_worker(*, once: bool = False) -> None:
    """Initialize shared core state and run without receiving Telegram updates."""
    from bot.extensions.candidates import initialize_extensions_on_startup

    extension_result, _ = await initialize_extensions_on_startup()
    if extension_result.failed:
        logger.warning("Extension load failures: %s", sorted(extension_result.failed))

    from bot.middlewares.parse_mode_fallback import SafeParseSession
    from bot.adapters.telegram.authorization import initialize_authorization
    from bot.utils.page_renderer import validate_required_pages
    from bot.utils.telegram_links import load_telegram_link_domain

    initialize_authorization(ADMIN_IDS)
    validate_required_pages()
    load_telegram_link_domain()

    bot = Bot(token=BOT_TOKEN, session=SafeParseSession())
    from bot.adapters.telegram.payments import configure_telegram_payment_transport
    from bot.adapters.telegram.workflows import TelegramPresentation
    from bot.application.ports import presentation_scope

    configure_telegram_payment_transport(bot)
    runtime = DurableWorker()
    loop = asyncio.get_running_loop()
    worker_task = asyncio.current_task()
    business_admitted = False
    stop_requested = False

    def stop_worker() -> None:
        nonlocal stop_requested
        stop_requested = True
        runtime.request_stop()
        if not business_admitted and worker_task is not None:
            worker_task.cancel()

    for signame in ("SIGINT", "SIGTERM"):
        signum = getattr(signal, signame, None)
        if signum is None:
            continue
        try:
            loop.add_signal_handler(signum, stop_worker)
        except (NotImplementedError, RuntimeError):
            pass

    from bot.services.update_rollback import (
        acknowledge_pending_update_worker,
        pending_update_health_exists,
        wait_for_pending_update_acceptance,
    )

    try:
        update_health_pending = pending_update_health_exists()
        if update_health_pending and not acknowledge_pending_update_worker():
            raise RuntimeError(
                "Pending update health record could not be acknowledged by the worker"
            )
        if update_health_pending and not await wait_for_pending_update_acceptance(worker=True):
            raise RuntimeError("Update manager did not release the worker after acknowledgement")
        business_admitted = True
        logger.info("gimnast worker starting: worker_id=%s", runtime.worker_id)
        with presentation_scope(TelegramPresentation(bot)):
            if once:
                await runtime.drain_once()
            else:
                await runtime.run_forever()
    except asyncio.CancelledError:
        if not stop_requested:
            raise
    finally:
        await runtime.shutdown()
        await bot.session.close()
        logger.info("gimnast worker stopped")


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the gimnast durable worker")
    parser.add_argument(
        "--once",
        action="store_true",
        help="recover and drain one bounded local batch, then exit",
    )
    return parser.parse_args()


def main() -> None:
    arguments = _arguments()
    asyncio.run(run_worker(once=bool(arguments.once)))


if __name__ == "__main__":
    try:
        main()
    except RuntimeEnvironmentChanged:
        enter_runtime(Path(__file__).resolve().parent)
        raise
    except KeyboardInterrupt:
        logger.info("Worker stop signal received")
