"""Receive trusted Telegram message content into the common private file store."""

import tempfile

from bot.application.files import upload_file
from database.file_storage import MAX_FILE_BYTES


async def store_message_file(message, execution, media_type, media):
    if getattr(media, 'file_size', 0) and media.file_size > MAX_FILE_BYTES:
        raise ValueError('attachment exceeds 20 MiB')
    with tempfile.TemporaryFile() as staged:
        class BoundedWriter:
            def write(self, chunk):
                if staged.tell() + len(chunk) > MAX_FILE_BYTES:
                    raise ValueError('attachment exceeds 20 MiB')
                return staged.write(chunk)

            def seek(self, *args):
                return staged.seek(*args)

            def flush(self):
                staged.flush()

        await message.bot.download(media.file_id, destination=BoundedWriter())
        staged.seek(0)

        async def chunks():
            while chunk := staged.read(65536):
                yield chunk

        defaults = {'photo': 'image/jpeg', 'video': 'video/mp4', 'audio': 'audio/mpeg',
                    'document': 'application/octet-stream'}
        return await upload_file(execution=execution, media_type=media_type,
                                 mime_type=getattr(media, 'mime_type', None) or defaults[media_type],
                                 file_name=getattr(media, 'file_name', None) or 'attachment', chunks=chunks(),
                                 idempotency_key=f'telegram:{message.chat.id}:{message.message_id}:{media_type}')
