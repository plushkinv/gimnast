"""Verify and distribute Hub originals using the accepted request's authority."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

import aiohttp

from bot.application.file_types import validate_file_metadata
from bot.services import temp_files
from bot.services.customizer_uploads import NAMESPACE
from database import db_yadreno_images as receipts

CAPABILITY = 'image_files_v2'
EXTENSIONS = {'image/png': ('.png',), 'image/jpeg': ('.jpg', '.jpeg'), 'image/webp': ('.webp',)}
logger = logging.getLogger(__name__)


class ImageError(ValueError):
    """An original or its authorization is invalid."""


class ImageUnavailable(ImageError):
    """The Hub no longer has a file for this request."""


class HubEvent(dict):
    """The transport, not Hub JSON, supplies the origin."""

    def __init__(self, payload, origin):
        super().__init__(payload)
        self.origin = origin


def valid_download_url(url):
    from bot.services import yadreno_admin as sat
    return isinstance(url, str) and any(
        re.fullmatch(re.escape(origin.rstrip("/")) + r"/files/images/[a-f0-9]{32}", url)
        for origin in sat._hub_origins())


@dataclass(frozen=True)
class HubImage:
    file_id: str
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    download_url: str
    width: int
    height: int

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict):
            raise ImageError("Invalid image descriptor")
        file_id, mime, digest = (value.get(k) for k in ("file_id", "mime_type", "sha256"))
        size, width, height = (value.get(k) for k in ("size_bytes", "width", "height"))
        if (not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", file_id)
                or not isinstance(mime, str) or mime not in EXTENSIONS
                or not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest)
                or any(type(n) is not int or n <= 0 for n in (size, width, height))):
            raise ImageError("Invalid image metadata")
        url = value.get("download_url")
        if not valid_download_url(url):
            raise ImageError("Invalid image download URL")
        name = value.get("filename")
        if (not isinstance(name, str) or not name or len(name) > 200
                or any(c in '/\\:"' or not c.isprintable() for c in name)
                or Path(name).suffix.lower() not in EXTENSIONS[mime]):
            name = file_id + EXTENSIONS[mime][0]
        return cls(file_id, name, mime, size, digest.lower(), url, width, height)


@dataclass(frozen=True)
class ImageAttachment:
    result_id: str
    original: HubImage
    recommended: HubImage

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict) or not isinstance(value.get("result_id"), str):
            raise ImageError("Invalid image attachment")
        if not re.fullmatch(r"[a-f0-9]{32}", value["result_id"]):
            raise ImageError("Invalid image result ID")
        return cls(value["result_id"], HubImage.parse(value.get("original")), HubImage.parse(value.get("recommended")))


def key_id(api_key):
    return hashlib.sha256(api_key.strip().encode()).hexdigest()


@dataclass(frozen=True)
class ImageRequest:
    request_id: int
    installation: str
    origin: str
    author: int
    topic: int

    @classmethod
    def from_binding(cls, request_id, api_key, topic):
        from bot.services import yadreno_admin as sat
        installation = key_id(api_key)
        binding = receipts.get_image_binding(installation, request_id) or {}
        transfer = binding.get('transfer') or {}
        if (not transfer.get('images') or transfer.get('origin') not in sat._hub_origins()
                or binding.get('topic_id') != topic):
            return None
        return cls(request_id, installation, transfer['origin'], binding['telegram_id'], topic)

    @classmethod
    def from_event(cls, event, request_id, api_key, topic):
        if (not isinstance(event, HubEvent) or type(event.get('request_id')) is not int
                or event['request_id'] != request_id or event.get('satellite_type') not in (None, '', 'gimnast')):
            return None
        request = cls.from_binding(request_id, api_key, topic)
        from bot.services import yadreno_admin as sat
        if request and event.origin in sat._hub_origins():
            return cls(request_id, request.installation, event.origin, request.author, topic)
        return None

    def binding(self):
        from bot.services import yadreno_admin as sat
        binding = receipts.get_image_binding(self.installation, self.request_id) or {}
        transfer = binding.get('transfer') or {}
        if (binding.get('telegram_id') != self.author or binding.get('topic_id') != self.topic
                or not transfer.get('images') or transfer.get('origin') not in sat._hub_origins() or self.origin not in sat._hub_origins()):
            raise ImageError('image request authorization changed')
        return binding

    def active_binding(self):
        record = self.binding()
        if not record.get('active'):
            raise ImageError('image operation belongs to a closed request')
        return record

    @asynccontextmanager
    async def download(self, session, api_key, image):
        from bot.services import yadreno_admin as sat
        if (key_id(api_key) != self.installation
                or not valid_download_url(image.download_url)):
            raise ImageError('image request mismatch')
        self.binding()
        with temp_files.temporary_download(NAMESPACE) as stream:
            primary = image.download_url.rsplit("/files/images/", 1)[0]
            origins = (primary, *(origin for origin in sat._hub_origins() if origin != primary))
            for index, origin in enumerate(origins):
                self.binding()
                stream.seek(0)
                stream.truncate()
                try:
                    async with session.get(origin + image.download_url[len(primary):],
                                           allow_redirects=False) as response:
                        if response.status != 200:
                            if response.status in {404, 410}:
                                raise ImageUnavailable('original unavailable')
                            if response.status >= 500 or response.status in {408, 429}:
                                raise aiohttp.ClientConnectionError(f'image download returned {response.status}')
                            raise ImageError(f'image download returned {response.status}')
                        size = 0
                        digest = hashlib.sha256()
                        head = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            size += len(chunk)
                            if size > image.size_bytes:
                                raise ImageError('image size mismatch')
                            head.extend(chunk[:32 - len(head)])
                            stream.write(chunk)
                            digest.update(chunk)
                        if size != image.size_bytes or digest.hexdigest() != image.sha256:
                            raise ImageError('image integrity check failed')
                        try:
                            validate_file_metadata(media_type='photo', mime_type=image.mime_type, file_name=image.filename, head=head)
                        except ValueError as exc:
                            raise ImageError('invalid image format') from exc
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    if index + 1 == len(origins):
                        raise
                else:
                    break
            stream.close()
            self.binding()
            yield Path(stream.name)


def final_attachments(event, request_id, api_key, topic):
    values = event.get('attachments')
    if not values:
        return None, (), 0
    request = ImageRequest.from_event(event, request_id, api_key, topic)
    if request is None:
        return None, (), 0
    if not isinstance(values, list):
        return request, (), 1
    valid, invalid = [], 0
    for value in values:
        try:
            valid.append(asdict(ImageAttachment.parse(value)))
        except ImageError:
            invalid += 1
    saved = receipts.record_final_images(request.installation, request_id, valid)
    return request, tuple(ImageAttachment.parse(entry['image']) for entry in saved.values()), invalid


async def deliver_documents(bot, request, api_key, images):
    """Claim only the Telegram send. Concurrent or ambiguous sends must not be repeated."""
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
    from aiogram.types import FSInputFile
    from bot.adapters.telegram.context import build_telegram_execution_context
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
    from bot.utils.admin import can_use_yadreno_admin

    errors = 0
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=70)) as session:
        for attachment in images:
            image = attachment.recommended
            try:
                binding = request.binding()
                destination = binding['transfer']['destination']
                if not destination or not can_use_yadreno_admin(request.author):
                    break
                state = binding['final_images'][attachment.result_id]['state']
                identity = (request.installation, request.request_id, attachment.result_id)
                if state != 'pending':
                    errors += state in {'unavailable', 'unknown'}
                    continue
                async with request.download(session, api_key, image) as original:
                    if not can_use_yadreno_admin(request.author):
                        break
                    execution = build_telegram_execution_context(telegram_id=request.author, request_id=f'yaa-image:{request.request_id}:{attachment.result_id}')
                    display = await prepare_page_render(bot, 'yaa_generated_image', execution=execution,
                        context={'data': {'original_url': attachment.original.download_url, 'caption': ''}})
                    if not isinstance(display, PreparedPageRender) or display.page_key != 'yaa_generated_image':
                        raise ImageError('Generated photo page unavailable')
                    if not receipts.transition_image_delivery(*identity, 'pending', 'sending'):
                        continue
                    try:
                        message = await bot.send_photo(chat_id=destination[0], message_thread_id=destination[1],
                            photo=FSInputFile(original, filename=image.filename),
                            caption=display.text or None, parse_mode="HTML", reply_markup=display.reply_markup)
                    except TelegramRetryAfter:
                        receipts.transition_image_delivery(*identity, 'sending', 'pending')
                        raise
                    except (TelegramBadRequest, TelegramForbiddenError):
                        receipts.transition_image_delivery(*identity, 'sending', 'unavailable')
                        raise
                    except (Exception, asyncio.CancelledError):
                        receipts.transition_image_delivery(*identity, 'sending', 'unknown')
                        raise
                    receipts.transition_image_delivery(*identity, 'sending', 'sent', message_id=message.message_id)
            except ImageError as exc:
                receipts.transition_image_delivery(request.installation, request.request_id, attachment.result_id,
                                                   'pending', 'unavailable')
                errors += 1
                logger.warning('Original unavailable request=%s: %s', request.request_id, exc)
            except Exception as exc:
                errors += 1
                logger.warning('Original delivery failed request=%s kind=%s', request.request_id, type(exc).__name__)
    return errors
