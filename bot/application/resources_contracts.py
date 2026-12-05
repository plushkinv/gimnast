"""Bounded resource identities and explicit scoped role/account assignments."""
from typing import Annotated
from pydantic import Field, model_validator
from bot.application.contracts import PublicModel, Identifier, RequestKey


class ResourceSnapshot(PublicModel):
    id: int
    resource_type: str
    title: str | None
    username: str | None
    chat_id: int
    thread_id: int
    owner_user_id: int
    status: str
    locale: str | None
    timezone: str | None
    last_verified_at: str | None


class ResourceBinding(PublicModel):
    reference: Annotated[str, Field(min_length=1, max_length=200)]


class ScopedPermissionInput(PublicModel):
    permission_key: RequestKey
    principal_actor_id: Identifier | None = None
    principal_role_key: RequestKey | None = None
    scope_key: Annotated[str, Field(max_length=128)] = ''
    assigned: bool

    @model_validator(mode='after')
    def one_principal(self):
        if (self.principal_actor_id is None) == (self.principal_role_key is None):
            raise ValueError('Exactly one principal is required')
        return self


class ScopedPermission(PublicModel):
    id: int
    permission_key: str
    principal_user_id: int | None
    principal_role_key: str | None
    scope_key: str
    created_at: str
