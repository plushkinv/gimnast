"""Public data models; importing this module performs no application I/O."""
from typing import Annotated, Literal
from pydantic import Field
from bot.application.contracts import PublicModel, AccountSnapshot, Identifier, RequestKey, Page, Pagination, FileSnapshot

class SupportThread(PublicModel):
    id: int
    user_id: int
    public_order_id: str | None
    assigned_admin_id: int | None
    status: Literal['open', 'closed']
    created_at: str
    updated_at: str
    last_message_at: str


class SupportMessage(PublicModel):
    id: int
    thread_id: int
    sender_type: Literal['user', 'admin']
    sender_user_id: int
    text_html: str
    created_at: str
    files: tuple[FileSnapshot, ...]


class SupportMessageInput(PublicModel):
    idempotency_key: RequestKey
    text: Annotated[str, Field(max_length=12000)] = ''
    file_ids: Annotated[list[Annotated[str, Field(pattern=r'^[a-f0-9]{32}$')]], Field(max_length=10)] = []


class SupportCreate(SupportMessageInput):
    public_order_id: RequestKey | None = None


class SupportAdminCreate(SupportCreate):
    user_id: Identifier


class SupportStatus(PublicModel):
    status: Literal['open', 'closed']
    expected_status: Literal['open', 'closed']


class SupportClaim(PublicModel):
    status: Literal['claimed', 'already_mine', 'assigned_other', 'not_found']


