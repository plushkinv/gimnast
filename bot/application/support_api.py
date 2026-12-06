"""Typed account-owned support operations shared by all adapters."""

from html import escape
from typing import Annotated, Literal

from pydantic import Field

from bot.application.contracts import PublicModel, Identifier, RequestKey, Page, Pagination, FileSnapshot
from bot.application.errors import _business_call, _input, _required
from bot.services import support


from bot.application.support_contracts import SupportThread, SupportMessage, SupportMessageInput, SupportCreate, SupportAdminCreate, SupportStatus, SupportClaim


def project(model, row):
    return model(**{key: row[key] for key in model.model_fields})


def message(row):
    return SupportMessage(**{key: row[key] for key in SupportMessage.model_fields if key != 'files'},
                          files=tuple(FileSnapshot(**item) for item in row['files']))


class SupportAPI:
    def admin_support_threads(self, *, offset=0, limit=25, user_id=None) -> Page[SupportThread]:
        from bot.application.domain_base import gate
        gate(self.execution, 'core.support.manage')
        return self.support_threads(offset=offset, limit=limit, user_id=user_id)

    def support_threads(self, *, offset=0, limit=25, user_id=None, public_order_id=None) -> Page[SupportThread]:
        page = _input(Pagination, {'offset': offset, 'limit': limit})
        order_key = _input(RequestKey, public_order_id) if public_order_id is not None else None
        rows, count = _business_call(support.list_support_threads, self.execution, user_id=user_id, public_order_id=order_key,
                                    **page.model_dump())
        return Page[SupportThread](items=tuple(project(SupportThread, row) for row in rows),
                                   total=count)

    def support_thread(self, thread_id: int) -> SupportThread:
        row = _required(_business_call(support.get_support_thread, self.execution, _input(Identifier, thread_id)))
        return project(SupportThread, row)

    def support_messages(self, thread_id, *, offset=0, limit=25) -> Page[SupportMessage]:
        page = _input(Pagination, {'offset': offset, 'limit': limit})
        rows, count = _business_call(support.list_support_messages, self.execution, _input(Identifier, thread_id),
                                    **page.model_dump())
        return Page[SupportMessage](items=tuple(message(row) for row in rows), total=count)

    def create_support(self, **values) -> SupportThread:
        return self._create_support(_input(SupportCreate, values))

    def admin_create_support(self, **values) -> SupportThread:
        from bot.services.authorization import require_permission
        _business_call(require_permission, self.execution.require_actor(), 'core.support.manage')
        return self._create_support(_input(SupportAdminCreate, values))

    def _create_support(self, body):
        from database.requests import get_order_record
        order = _required(get_order_record(public_order_id=body.public_order_id)) if body.public_order_id else None
        row = _required(_business_call(support.create_support_thread, self.execution,
            user_id=getattr(body, 'user_id', None), order_id=order['id'] if order else None,
            content=support.SupportContent(escape(body.text), tuple(body.file_ids)), idempotency_key=body.idempotency_key))
        return project(SupportThread, row)

    def send_support_message(self, thread_id, *, as_admin=False, **values) -> SupportMessage:
        from database.requests import get_support_message
        body = _input(SupportMessageInput, values)
        message_id = _business_call(support.record_support_message, self.execution, _input(Identifier, thread_id),
            support.SupportContent(escape(body.text), tuple(body.file_ids)), as_admin=as_admin,
            idempotency_key=body.idempotency_key)
        return message(get_support_message(message_id))

    def claim_support(self, thread_id) -> SupportClaim:
        return SupportClaim(status=_business_call(support.claim_support_thread, self.execution, _input(Identifier, thread_id)))

    def release_support(self, thread_id) -> SupportThread:
        _business_call(support.release_support_thread_assignment, self.execution, _input(Identifier, thread_id))
        return self.support_thread(thread_id)

    def set_support_status(self, thread_id, **values) -> SupportThread:
        body = _input(SupportStatus, values)
        return project(SupportThread, _business_call(support.set_support_thread_status, self.execution,
                                                     _input(Identifier, thread_id), **body.model_dump()))
