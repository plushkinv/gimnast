"""Managed resource administration reuses existing scoped authorization services."""
from typing import Literal
from bot.application.contracts import Identifier, Page
from bot.application.accounts_contracts import Preferences
from bot.application.resources_contracts import ResourceSnapshot, ResourceBinding, ScopedPermission, ScopedPermissionInput
from bot.application.domain_base import gate, call, acall, public, page, pagination
from bot.application.errors import _input, _required, BusinessError
from bot.application.ports import current_presentation
from bot.services import authorization, locale, telegram_resources
from database import requests as db


class ResourcesAPI:
    def resources(self, *, status='all', offset=0, limit=25) -> Page[ResourceSnapshot]:
        gate(self.execution, 'core.resources.view')
        return page(ResourceSnapshot, call(db.list_managed_resources,
            status=_input(Literal['all', 'active', 'unavailable', 'archived'], status), **pagination(offset, limit)))

    def _resource(self, resource_id, *, mutation=False):
        gate(self.execution, mutation=mutation)
        identifier = _input(Identifier, resource_id)
        call(authorization.require_permission, self.execution.actor_id,
            'core.resources.manage' if mutation else 'core.resources.view', resource_id=identifier)
        return _required(db.get_managed_resource(identifier))

    def resource(self, resource_id) -> ResourceSnapshot:
        return public(ResourceSnapshot, self._resource(resource_id))

    def resource_permissions(self, resource_id) -> Page[ScopedPermission]:
        row = self._resource(resource_id)
        rows = db.list_resource_permissions(row['id'])
        return Page[ScopedPermission](items=tuple(public(ScopedPermission, item) for item in rows), total=len(rows))

    def assign_resource_permission(self, resource_id, **values) -> Page[ScopedPermission]:
        row = self._resource(resource_id, mutation=True)
        body = _input(ScopedPermissionInput, values)
        operation = authorization.grant_scoped_permission if body.assigned else authorization.revoke_scoped_permission
        call(operation, actor_id=self.execution.actor_id, resource_id=row['id'], **body.model_dump(exclude={'assigned'}))
        rows = db.list_resource_permissions(row['id'])
        if body.assigned and not any(item['permission_key'] == body.permission_key
                and item['principal_user_id'] == body.principal_actor_id
                and item['principal_role_key'] == body.principal_role_key
                and item['scope_key'] == body.scope_key for item in rows):
            raise BusinessError('invalid_request')
        return Page[ScopedPermission](items=tuple(public(ScopedPermission, item) for item in rows), total=len(rows))

    def resource_preferences(self, resource_id, **values) -> ResourceSnapshot:
        row = self._resource(resource_id, mutation=True)
        call(locale.set_resource_locale_preferences, row['id'], **_input(Preferences, values).model_dump())
        return public(ResourceSnapshot, db.get_managed_resource(row['id']))

    def archive_resource(self, resource_id) -> ResourceSnapshot:
        row = self._resource(resource_id, mutation=True)
        call(telegram_resources.archive_resource, actor_id=self.execution.actor_id, resource_id=row['id'])
        return public(ResourceSnapshot, db.get_managed_resource(row['id']))

    async def bind_resource(self, **values) -> ResourceSnapshot:
        gate(self.execution, 'core.resources.manage', mutation=True)
        body = _input(ResourceBinding, values)
        port = current_presentation()
        if port is None:
            raise BusinessError('telegram_unavailable')
        result = await acall(port.manage_resource, 'bind', execution=self.execution, reference=body.reference)
        return public(ResourceSnapshot, result)

    async def verify_resource(self, resource_id) -> ResourceSnapshot:
        row = self._resource(resource_id, mutation=True)
        port = current_presentation()
        if port is None:
            raise BusinessError('telegram_unavailable')
        result = await acall(port.manage_resource, 'verify', execution=self.execution, resource_id=row['id'])
        return public(ResourceSnapshot, result)
