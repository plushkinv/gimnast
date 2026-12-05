"""Inspect actual registrations without returning stored application records."""
from __future__ import annotations

from aiohttp import web


def describe_application(extension_id):
    from bot.extensions import registry
    from web_api.openapi import application_schema
    from database.db_installation_inspection import describe_extension_tables

    source = registry.get_active_source(extension_id)
    if source is None:
        raise ValueError('application backend is not loaded')
    application = web.Application()
    routes = []
    for registration in registry.HTTP_ROUTERS.values():
        if registration.extension_id != extension_id:
            continue
        for route in registration.routes:
            path = '/extensions/' + extension_id + route.path
            application.router.add_route(route.method, path, route.handler, **dict(route.kwargs))
            policy = route.handler.__gimnast_http_access__
            routes.append({'method': route.method, 'path': path, 'access': policy.access})
    tables = describe_extension_tables(extension_id)
    return {'extension_id': extension_id, 'version': source.manifest.version,
            'fingerprint': source.fingerprint, 'source_files': list(source.files),
            'routes': routes, 'openapi': application_schema(application),
            'tables': tables, 'total_tables': len(tables),
            'jobs': sorted(source.manifest.jobs),
            'events': sorted(source.manifest.event_subscriptions),
            'python_dependencies': list(source.manifest.python_dependencies)}
