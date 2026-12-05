"""Telegram controls for explicit Mini App activation and an empty project."""
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot.adapters.telegram.context import build_telegram_execution_context
from bot.services.web_project import manage_web_project
from bot.utils.page_renderer import render_page

router = Router()


async def show(target, operation='inspect', enabled=None):
    execution = build_telegram_execution_context(target)
    try:
        state = manage_web_project(execution, operation, enabled=enabled)
    except PermissionError:
        return await render_page(target, 'system_access_denied', execution=execution)
    except (ValueError, OSError):
        return await render_page(target, 'admin_web_project_error', execution=execution)
    return await render_page(target, 'admin_web_project', context={'data': state}, execution=execution)


@router.message(Command('mini_app'))
async def configure(message: Message):
    await show(message)


@router.callback_query(F.data.in_({'admin_web_project', 'admin_web_blank', 'admin_web_enable', 'admin_web_disable'}))
async def control(callback: CallbackQuery):
    operation = {'admin_web_blank': 'blank', 'admin_web_enable': 'enabled', 'admin_web_disable': 'enabled'}.get(callback.data, 'inspect')
    await show(callback, operation, enabled=callback.data == 'admin_web_enable')
    await callback.answer()
