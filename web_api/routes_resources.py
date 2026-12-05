"""Permission-checked management of existing Telegram resource bindings."""
from aiohttp_pydantic.oas.typing import r200
from typing import Literal
from bot.application.contracts import Identifier, Offset, Limit, Page
from bot.application.accounts_contracts import Preferences
from bot.application.resources_contracts import ResourceSnapshot, ResourceBinding, ScopedPermission, ScopedPermissionInput
from bot.application.ports import presentation_scope
from .protocol import http_access
from .routes_common import routes, typed, api, response, EmptyInput


@routes.get('/api/v1/admin/resources', name='resources.list')
@typed
@http_access('user')
async def resources(request, offset: Offset = 0, limit: Limit = 25, status: Literal['all', 'active', 'archived', 'unavailable'] = 'all') -> r200[Page[ResourceSnapshot]]:
    return response(api(request).resources(offset=offset, limit=limit, status=status))


@routes.get('/api/v1/admin/resources/{resource_id}', name='resources.get')
@typed
@http_access('user')
async def resource(request, resource_id: Identifier, /) -> r200[ResourceSnapshot]:
    return response(api(request).resource(resource_id))


@routes.post('/api/v1/admin/resources', name='resources.bind')
@typed
@http_access('user')
async def bind(request, body: ResourceBinding) -> r200[ResourceSnapshot]:
    with presentation_scope(request.app['gimnast_web'].presentation):
        return response(await api(request).bind_resource(**body.model_dump()))


@routes.post('/api/v1/admin/resources/{resource_id}/verify', name='resources.verify')
@typed
@http_access('user')
async def verify(request, resource_id: Identifier, /, body: EmptyInput) -> r200[ResourceSnapshot]:
    with presentation_scope(request.app['gimnast_web'].presentation):
        return response(await api(request).verify_resource(resource_id))


@routes.post('/api/v1/admin/resources/{resource_id}/archive', name='resources.archive')
@typed
@http_access('user')
async def archive(request, resource_id: Identifier, /, body: EmptyInput) -> r200[ResourceSnapshot]:
    return response(api(request).archive_resource(resource_id))


@routes.put('/api/v1/admin/resources/{resource_id}/preferences', name='resources.preferences')
@typed
@http_access('user')
async def preferences(request, resource_id: Identifier, /, body: Preferences) -> r200[ResourceSnapshot]:
    return response(api(request).resource_preferences(resource_id, **body.model_dump()))


@routes.get('/api/v1/admin/resources/{resource_id}/permissions', name='resources.permissions')
@typed
@http_access('user')
async def permissions(request, resource_id: Identifier, /) -> r200[Page[ScopedPermission]]:
    return response(api(request).resource_permissions(resource_id))


@routes.put('/api/v1/admin/resources/{resource_id}/permissions', name='resources.assign')
@typed
@http_access('user')
async def assign(request, resource_id: Identifier, /, body: ScopedPermissionInput) -> r200[Page[ScopedPermission]]:
    return response(api(request).assign_resource_permission(resource_id, **body.model_dump()))
