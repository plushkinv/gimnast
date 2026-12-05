"""Resolve a retained common media asset immediately before Telegram delivery."""
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile, FSInputFile
from database.db_files import get_asset_file_record
from database.file_storage import read_file_content


def media_input(value):
    record = get_asset_file_record(value)
    return BufferedInputFile(read_file_content(record), filename=record['file_name']) if record else value


async def uploaded_media_id(bot, recipient, message, kind):
    """Read this bot's reusable media reference and retire the staging message."""
    try:
        attachment = message.photo[-1] if kind == 'photo' and message.photo else getattr(message, kind, None)
        if not getattr(attachment, 'file_id', None):
            raise ValueError('media upload did not return a file ID')
        return attachment.file_id
    finally:
        try:
            await bot.delete_message(chat_id=recipient, message_id=message.message_id)
        except TelegramAPIError:
            pass


async def upload_page_photo(original, filename, recipient):
    from bot.application.ports import current_presentation
    bot = getattr(current_presentation(), 'bot', None)
    if bot is None:
        raise ValueError('page photo transport unavailable')
    message = await bot.send_photo(chat_id=recipient, photo=FSInputFile(original, filename=filename),
                                   disable_notification=True)
    return await uploaded_media_id(bot, recipient, message, 'photo')
