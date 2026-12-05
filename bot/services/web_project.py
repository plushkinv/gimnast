"""Administrator operations shared by Telegram and the verified web editor."""
from __future__ import annotations

import hashlib

from bot.services.authorization import require_permission
from web_api.settings import load_settings
from web_tools.project import ProjectStore


def manage_web_project(execution, operation='inspect', *, enabled=None, candidate_id=None, expected_revision=None, root=None):
    actor = execution.require_actor()
    require_permission(actor, 'core.admin.access')
    require_permission(actor, 'core.customization.manage')
    store = ProjectStore() if root is None else ProjectStore(root)
    if operation == 'blank':
        store.create_empty(hashlib.sha256(execution.request_id.encode()).hexdigest()[:32], enabled=True)
    elif operation == 'enabled':
        store.set_enabled(enabled)
    elif operation == 'apply':
        return store.publish(candidate_id, expected_revision,
                             hashlib.sha256(execution.request_id.encode()).hexdigest()[:32], actor_id=actor)
    elif operation != 'inspect':
        raise ValueError('unsupported web project management operation')
    state = store.inspect()
    infrastructure = load_settings(store.root)
    return {**state, 'infrastructure_ready': infrastructure.enabled and infrastructure.ready,
            'can_create': not state['project_exists'], 'can_enable': not state['enabled'],
            'can_disable': state['enabled']}
