import logging
from typing import Any, Dict, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message

from bot.application.context import ExecutionContext
from bot.adapters.telegram.locale import recipient_execution_context
from bot.extensions.runtime_context import extension_execution_context
from bot.services.authorization import permission_recipients
from bot.services import support as support_state
from database.requests import (
    get_support_admin_notifications,
    get_support_claim_cleanup_mode,
    mark_support_admin_notifications_inactive,
    get_user_by_id,
)

from bot.utils.page_renderer import (
    PreparedPageRender,
    prepare_page_render,
)
from bot.utils.text import get_message_text_for_storage, send_media_or_text

logger = logging.getLogger(__name__)

async def extract_support_payload(message: Message, execution: ExecutionContext) -> Optional[Dict[str, Any]]:
    """Persist trusted incoming bytes; stored content never depends on Telegram IDs."""
    from bot.adapters.telegram.files import store_message_file

    file_ids = []
    for kind in ('photo', 'document', 'video', 'audio', 'animation'):
        media = getattr(message, kind, None)
        if media:
            media = media[-1] if kind == 'photo' else media
            stored = await store_message_file(message, execution, 'document' if kind == 'animation' else kind, media)
            file_ids.append(stored['file_id'])
            break
    if not file_ids and not message.text:
        return None
    return {'text_html': get_message_text_for_storage(message, 'html'), 'file_ids': tuple(file_ids)}


def support_page_data(user: Dict[str, Any], *, thread: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Expose only support card facts; stored pages own labels and layout."""
    return {
        "user": {"id": int(user["id"]), "telegram_id": user.get("telegram_id"),
                 "username": str(user.get("username") or "").lstrip("@"),
                 "name": " ".join(str(user.get(key) or "").strip() for key in ("first_name", "last_name")).strip()},
        "thread_id": thread.get("id") if thread else None,
        "order_public_id": thread.get("public_order_id") if thread else None,
        "assigned_admin_id": thread.get("assigned_admin_id") if thread else None,
    }

async def consume_support_notification(context):
    """Deliver persisted content to one recipient under the existing delivery receipt."""
    from aiogram.types import BufferedInputFile
    from bot.services.domain_events import EventConsumerResult, EventDeliveryError
    from database.requests import get_support_message, get_support_thread, record_support_admin_notification
    from bot.application.files import read_file

    recipient_id = int(context.consumer_key.removeprefix('core.support_notifications.'))
    if recipient_id not in support_state.notification_recipients(context.envelope):
        return EventConsumerResult('skipped')
    recipient = get_user_by_id(recipient_id)
    if not recipient or recipient['is_banned'] or recipient.get('telegram_id') is None:
        return EventConsumerResult('skipped')
    if context.bot is None:
        raise EventDeliveryError('support_bot_missing', 'Telegram delivery is unavailable.', retryable=True)
    message = get_support_message(context.envelope.payload['message_id'])
    thread = get_support_thread(message['thread_id'])
    user = get_user_by_id(thread['user_id'])
    chat_id = int(recipient['telegram_id'])
    execution = recipient_execution_context(context.execution, chat_id)
    page_key = 'support_reply' if message['sender_type'] == 'admin' else 'admin_support_card'
    with extension_execution_context(execution, bot=context.bot, surface='presentation'):
        prepared = await prepare_page_render(context.bot, page_key, execution=execution,
            context={'support_thread_id': thread['id'], 'telegram_id': chat_id,
                     'data': {**support_page_data(user, thread=thread), 'is_reply': thread['assigned_admin_id'] is not None}})
        valid_page = isinstance(prepared, PreparedPageRender) and prepared.page_key == page_key
        if not valid_page and message['sender_type'] != 'admin':
            raise EventDeliveryError('support_page_unavailable', 'Support page is unavailable.', retryable=True)
        reply_markup = prepared.reply_markup if valid_page and message['sender_type'] == 'admin' else None
        delivered = None
        if message['text_html']:
            from bot.utils.text_contract import split_telegram_html
            chunks = split_telegram_html(message['text_html'])
            for index, chunk in enumerate(chunks):
                delivered = await send_media_or_text(context.bot, chat_id=chat_id, text=chunk,
                    reply_markup=reply_markup if not message['files'] and index == len(chunks) - 1 else None)
        for index, attachment in enumerate(message['files']):
            stored = read_file(attachment['file_id'], execution=execution)
            delivered = await context.bot.send_document(chat_id=chat_id,
                document=BufferedInputFile(stored['content'], filename=stored['file_name']),
                reply_markup=reply_markup if index == len(message['files']) - 1 else None)
        card = delivered
        if valid_page and (prepared.text or prepared.media):
            card = await send_media_or_text(context.bot, chat_id=chat_id, text=prepared.text,
                media=prepared.media, media_type=prepared.media_type, reply_markup=prepared.reply_markup)
        if getattr(card, 'message_id', None) is None:
            raise EventDeliveryError('support_notice_unconfirmed', 'Support notice was not confirmed.', retryable=True)
        if message['sender_type'] == 'user' and thread['assigned_admin_id'] is None:
            record_support_admin_notification(thread['id'], recipient_id, chat_id=chat_id,
                card_message_id=card.message_id, copy_message_id=getattr(delivered, 'message_id', None))
    return EventConsumerResult()


async def cleanup_claimed_admin_notifications(
    bot: Bot,
    *,
    thread_id: int,
    claimed_admin_id: int,
) -> None:
    """Removes the reply or message button from admins who did not accept the dialogue."""
    notifications = get_support_admin_notifications(
        thread_id,
        exclude_admin_id=claimed_admin_id,
        active_only=True,
    )
    if not notifications:
        return

    mode = get_support_claim_cleanup_mode()
    affected_admin_ids = []

    for notification in notifications:
        admin_id = int(notification["admin_user_id"])
        chat_id = int(notification["chat_id"])
        affected_admin_ids.append(admin_id)
        card_message_id = notification.get("card_message_id")
        copy_message_id = notification.get("copy_message_id")

        if mode == "delete_message":
            for message_id in (card_message_id, copy_message_id):
                if not message_id:
                    continue
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=int(message_id))
                except TelegramBadRequest as e:
                    logger.debug(
                        "Не удалось удалить уведомление поддержки %s у админа %s: %s",
                        message_id,
                        admin_id,
                        e,
                    )
                except Exception as e:
                    logger.warning(
                        "Ошибка удаления уведомления поддержки %s у админа %s: %s",
                        message_id,
                        admin_id,
                        e,
                    )
            continue

        if card_message_id:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=chat_id,
                    message_id=int(card_message_id),
                    reply_markup=None,
                )
            except TelegramBadRequest as e:
                logger.debug(
                    "Не удалось убрать кнопку поддержки у админа %s: %s",
                    admin_id,
                    e,
                )
            except Exception as e:
                logger.warning(
                    "Ошибка очистки кнопки поддержки у админа %s: %s",
                    admin_id,
                    e,
                )

    mark_support_admin_notifications_inactive(thread_id, sorted(set(affected_admin_ids)))
