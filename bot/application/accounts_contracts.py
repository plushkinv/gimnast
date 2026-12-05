"""Public data models; importing this module performs no application I/O."""
from typing import Annotated, Literal
from pydantic import Field
from bot.application.contracts import PublicModel, AccountSnapshot, Identifier, RequestKey, Page, Pagination, FileSnapshot

class Preferences(PublicModel):
    locale: Annotated[str, Field(max_length=32)] | None
    timezone: Annotated[str, Field(max_length=100)] | None


class AccountCapabilities(PublicModel):
    permissions: tuple[str, ...]


class AccountAdmin(AccountSnapshot):
    created_at: str
    roles: tuple[str, ...]
    merged_into_user_id: int | None = None


class AccountBan(PublicModel):
    banned: bool


class RoleSnapshot(PublicModel):
    role_key: str
    display_name: str
    description: str
    is_system: bool
    permission_keys: tuple[str, ...]


class RoleDefinition(PublicModel):
    role_key: Annotated[str, Field(pattern=r'^[a-z][a-z0-9_.-]{0,63}$')]
    display_name: Annotated[str, Field(min_length=1, max_length=120)]
    description: Annotated[str, Field(max_length=1000)] = ''
    permission_keys: Annotated[list[RequestKey], Field(max_length=200)]


class RoleAssignment(PublicModel):
    assigned: bool


class AccountFilter(PublicModel):
    search: Annotated[str, Field(max_length=120)] = ''
    state: Literal['all', 'available', 'banned', 'bot_blocked'] = 'all'


