"""Loader and public API for custom extensions."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import inspect
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

from database.db_installation_inspection import installation_inspection_database as _inspection_database

from bot.extensions import registration as _registration
from bot.application.repository import Sort, Where
from bot.application.errors import BusinessError
from bot.extensions.registration import (
    record_registration as _record_registration,
    require_current_extension as _require_current_extension,
)
from bot.extensions.manifest import (
    ExtensionSource,
    discover_extension_sources,
    load_extension_source,
)
from bot.extensions.runtime_context import (
    CURRENT_EXTENSION as _CURRENT_EXTENSION,
    bind_extension_callable as _bind_extension_callable,
)

logger = logging.getLogger(__name__)

CUSTOM_EXTENSIONS_DIR = Path(__file__).resolve().parents[2] / 'custom_extensions'
CUSTOM_EXTENSIONS_ENABLED_SETTING = 'custom_extensions_enabled'

_TRUE_VALUES = {'1', 'true', 'yes', 'on', 'enabled', 'да', 'вкл'}
_EXTENSION_FILENAME_RE = re.compile(r'^[a-z][a-z0-9_]*\.py$')
_BLOCKED_IMPORT_ROOTS = {'builtins', 'config', 'database', 'sqlite3', 'web_api', 'web_tools'}
_BLOCKED_IMPORT_PREFIXES = {
    'bot.handlers',
    'bot.keyboards',
    'bot.middlewares',
    'bot.services',
    'bot.utils.action_policy',
    'bot.states',
    'bot.utils.action_registry',
    'bot.utils.page_flow',
}
_BLOCKED_IMPORT_MODULES = {'bot', 'bot.utils'}
_ALLOWED_IMPORT_PREFIXES = {'bot.utils.custom_extensions'}
_BLOCKED_DYNAMIC_CODE_CALLS = {'eval', 'exec', 'compile'}
_BLOCKED_IO_CALLS = {'input', 'breakpoint'}
_BLOCKED_INTROSPECTION_CALLS = {'vars', 'dir', 'globals', 'locals'}
_GETATTR_CALLS = {'getattr'}
_DUNDER_GETATTRIBUTE_CALLS = {'__getattribute__'}
_PUBLIC_CUSTOM_EXTENSIONS_API = {
    'BusinessError',
    'Sort',
    'Where',
    'build_callback_data',
    'emit_extension_event',
    'enqueue_extension_job',
    'get_extension_config',
    'get_business_api',
    'get_presentation_api',
    'get_telegram_api',
    'get_telegram_bot',
    'register_business_action',
    'register_business_policy',
    'register_price_calculator',
    'get_extension_repository',
    'get_extension_storage',
    'register_action_policy',
    'register_action_handler',
    'register_access_guard',
    'register_callback_handler',
    'register_command_handler',
    'register_input_handler',
    'register_extension_schema',
    'register_extension_settings',
    'register_admin_action',
    'register_admin_collection',
    'register_admin_selector',
    'register_admin_form',
    'register_admin_section',
    'register_collection_provider',
    'register_payment_provider',
    'register_event_handler',
    'register_health_check',
    'register_job_event_handler',
    'register_job_handler',
    'register_audience_predicate',
    'register_referral_reward_policy',
    'register_telegram_event_handler',
    'register_http_routes',
    'http_access',
    'register_workflow_action',
    'resume_workflow',
    'register_guard',
    'register_page_hook',
    'register_user_access_guard',
}


@dataclass
class CustomExtensionsLoadResult:
    """Summary of downloading files from custom_extensions."""

    loaded: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    disabled: list[str] = field(default_factory=list)
    skipped: bool = False
    reason: str = ''
    loader_enabled: bool = False
    directory_fingerprint: str = ''


_LAST_LOAD_RESULT = CustomExtensionsLoadResult(skipped=True, reason='not_loaded')


def register_guard(name: str, func: Callable) -> None:
    """Registers page/route guard extensions."""
    _ensure_extension_mutation_allowed('register_guard')
    _require_active_capability('authorization.guards')
    guard_name = _require_extension_registry_name(name, 'guard')
    from bot.utils.page_flow import register_page_guard as _register_page_guard
    _register_page_guard(guard_name, _bind_presentation_callable(func))
    from bot.utils.page_flow import mark_page_flow_extension_owner

    extension_id = _CURRENT_EXTENSION.get()
    if extension_id is not None:
        mark_page_flow_extension_owner('guard', guard_name, extension_id)
    _record_registration('guards', guard_name)


def register_access_guard(name: str, func: Callable) -> None:
    """Registers access guard extensions for route/page transitions."""
    register_guard(name, func)


def register_user_access_guard(name: str, func: Callable, *, replace: bool = False) -> None:
    """Registers a global user-area access guard."""
    _ensure_extension_mutation_allowed('register_user_access_guard')
    _require_active_capability('authorization.guards')
    from bot.utils.user_access import register_user_access_guard as _register_user_access_guard

    guard_name = _require_extension_registry_name(name, 'user access guard')
    _require_bool_option(replace, 'replace')
    _register_user_access_guard(guard_name, _bind_presentation_callable(func), replace=replace)
    _record_registration('user_access_guards', guard_name)


def register_page_hook(name: str, func: Callable) -> None:
    """Registers the extension's before-render hook."""
    _ensure_extension_mutation_allowed('register_page_hook')
    _require_active_capability('ui.page_hooks')
    hook_name = _require_extension_registry_name(name, 'page hook')
    from bot.utils.page_flow import register_page_hook as _register_page_hook
    _register_page_hook(hook_name, _bind_presentation_callable(func))
    from bot.utils.page_flow import mark_page_flow_extension_owner

    extension_id = _CURRENT_EXTENSION.get()
    if extension_id is not None:
        mark_page_flow_extension_owner('hook', hook_name, extension_id)
    _record_registration('page_hooks', hook_name)


def register_action_handler(action_value: str, callback_data: str, *, replace: bool = False) -> None:
    """Registers the extension's internal action as action_value -> callback_data."""
    _ensure_extension_mutation_allowed('register_action_handler')
    _require_active_capability('ui.actions')
    action_key = _require_text(action_value, 'action_value').strip()
    callback = _require_text(callback_data, 'callback_data').strip()
    _require_bool_option(replace, 'replace')
    if not action_key.startswith('cmd_ext_'):
        raise ValueError("action_value расширения должен начинаться с cmd_ext_")
    from bot.utils.action_registry import register_action_handler as _register_action_handler
    _register_action_handler(action_key, callback, replace=replace)
    _record_registration('actions', action_key)


def register_callback_handler(
    action_name: str,
    handler: Callable,
    *,
    replace: bool = False,
    bypass_user_access_guard: bool = False,
) -> str:
    """Registers the extension's declarative callback handler."""
    _ensure_extension_mutation_allowed('register_callback_handler')
    _require_active_capability('telegram.callbacks')
    from bot.utils.extension_callbacks import register_extension_callback_handler

    extension_id = _require_current_extension()
    _require_bool_option(replace, 'replace')
    _require_bool_option(bypass_user_access_guard, 'bypass_user_access_guard')
    action_key = register_extension_callback_handler(
        extension_id,
        action_name,
        _bind_extension_callable(handler, surface='telegram'),
        replace=replace,
        bypass_user_access_guard=bypass_user_access_guard,
    )
    _record_registration('callback_handlers', action_key)
    return action_key


def build_callback_data(action_name: str, payload: str | None = None) -> str:
    """Collects callback_data of the current extension into namespace `ext:`."""
    _require_active_capability('telegram.callbacks')
    from bot.utils.extension_callbacks import build_extension_callback_data

    return build_extension_callback_data(_require_current_extension(), action_name, payload)


def register_command_handler(
    command: str,
    description: str,
    handler: Callable,
    *,
    replace: bool = False,
) -> str:
    """Registers the extension's Telegram bot command handler."""
    _ensure_extension_mutation_allowed('register_command_handler')
    _require_active_capability('telegram.commands')
    from bot.utils.extension_commands import register_extension_command_handler

    extension_id = _require_current_extension()
    _require_bool_option(replace, 'replace')
    action_key = register_extension_command_handler(
        extension_id,
        command,
        description,
        _bind_extension_callable(handler, surface='telegram'),
        replace=replace,
    )
    _record_registration('command_handlers', action_key)
    return action_key


def register_action_policy(
    name: str,
    *,
    actions: list[str] | tuple[str, ...] | set[str],
    handler: Callable,
    replace: bool = False,
) -> None:
    """Register an extension-owned semantic action policy."""
    _ensure_extension_mutation_allowed('register_action_policy')
    _require_active_capability('ui.actions')
    from bot.utils.action_policy import register_action_policy as _register_action_policy

    extension_id = _require_current_extension()
    raw_name = _require_text(name, 'action policy name').strip()
    if raw_name.casefold().startswith(f'{extension_id}.'):
        policy_name = raw_name
    else:
        policy_name = f'{extension_id}.{raw_name}'
    _require_bool_option(replace, 'replace')
    _register_action_policy(
        extension_id,
        policy_name,
        actions=tuple(actions) if isinstance(actions, set) else actions,
        handler=_bind_extension_callable(handler, surface='presentation'),
        replace=replace,
    )
    _record_registration('action_policies', policy_name)


def register_extension_schema(extension_id: str, migrations: list[dict]) -> None:
    """Registers and applies the declarative schema of extension tables."""
    _ensure_extension_mutation_allowed('register_extension_schema')
    _require_active_capability('schema')
    from database.requests import register_extension_schema as db_register_extension_schema

    ext_id = _require_current_extension_namespace(extension_id)
    db_register_extension_schema(ext_id, migrations)
    _record_registration('schemas', ext_id)


def get_extension_storage(extension_id: str):
    """Returns the extension's namespaced storage/repository API."""
    _require_active_capability('storage')
    from database.requests import get_extension_storage as db_get_extension_storage

    return db_get_extension_storage(_require_current_extension_namespace(extension_id))


def register_extension_settings(fields: list[dict]) -> list[dict]:
    """Registers admin-editable settings for the current extension."""
    _ensure_extension_mutation_allowed('register_extension_settings')
    _require_active_capability('settings')
    from bot.utils.extension_settings import register_extension_settings as _register_extension_settings

    extension_id = _require_current_extension()
    normalized = _register_extension_settings(extension_id, fields)
    _record_registration('settings', extension_id)
    return normalized


def get_extension_config() -> dict[str, Any]:
    """Return ordinary settings; use get_business_api().secret(name) for a key."""
    _require_active_capability('settings')
    from bot.utils.extension_settings import get_extension_config as _get_extension_config

    return _get_extension_config(_require_current_extension())


def get_business_api():
    from bot.extensions.business import get_business_api as get_api

    return get_api()


def get_presentation_api():
    from bot.extensions.presentation import get_presentation_api as get_api

    return get_api()


def get_telegram_api():
    from bot.extensions.telegram import get_telegram_api as get_api

    return get_api()


def get_telegram_bot():
    """Borrow the current process Bot; its session and polling belong to Core."""
    from bot.extensions.telegram import get_telegram_bot as get_bot

    return get_bot()


def register_business_action(*args, **kwargs):
    from bot.extensions.business import register_business_action as register

    return register(*args, **kwargs)


def register_business_policy(*args, **kwargs):
    from bot.extensions.business import register_business_policy as register

    return register(*args, **kwargs)


def register_price_calculator(*args, **kwargs):
    from bot.extensions.pricing import register_price_calculator as register

    return register(*args, **kwargs)


def get_extension_repository(extension_id: str | None = None):
    from bot.extensions.api import get_extension_repository as get_repository

    return get_repository(extension_id)


def emit_extension_event(*args, **kwargs):
    from bot.extensions.api import emit_extension_event as emit

    return emit(*args, **kwargs)


def enqueue_extension_job(*args, **kwargs):
    from bot.extensions.api import enqueue_extension_job as enqueue

    return enqueue(*args, **kwargs)


async def resume_workflow(*args, **kwargs):
    from bot.extensions.api import resume_workflow as resume

    return await resume(*args, **kwargs)


def register_input_handler(*args, **kwargs):
    from bot.extensions.api import register_input_handler as register

    return register(*args, **kwargs)


def register_telegram_event_handler(*args, **kwargs):
    from bot.extensions.api import register_telegram_event_handler as register

    return register(*args, **kwargs)


def register_event_handler(*args, **kwargs):
    from bot.extensions.api import register_event_handler as register

    return register(*args, **kwargs)


def register_job_event_handler(*args, **kwargs):
    from bot.extensions.api import register_job_event_handler as register

    return register(*args, **kwargs)


def register_workflow_action(*args, **kwargs):
    from bot.extensions.api import register_workflow_action as register

    return register(*args, **kwargs)


def register_job_handler(*args, **kwargs):
    from bot.extensions.api import register_job_handler as register

    return register(*args, **kwargs)


def register_admin_section(*args, **kwargs):
    from bot.extensions.api import register_admin_section as register

    return register(*args, **kwargs)


def register_admin_action(*args, **kwargs):
    from bot.extensions.api import register_admin_action as register

    return register(*args, **kwargs)


def register_admin_collection(*args, **kwargs):
    from bot.extensions.api import register_admin_collection as register

    return register(*args, **kwargs)


def register_admin_selector(*args, **kwargs):
    from bot.extensions.api import register_admin_selector as register

    return register(*args, **kwargs)


def register_admin_form(*args, **kwargs):
    from bot.extensions.api import register_admin_form as register

    return register(*args, **kwargs)


def http_access(*args, **kwargs):
    from web_api.protocol import http_access as declare
    return declare(*args, **kwargs)


def register_http_routes(*args, **kwargs):
    from bot.extensions.api import register_http_routes as register

    return register(*args, **kwargs)


def register_collection_provider(*args, **kwargs):
    from bot.extensions.api import register_collection_provider as register

    return register(*args, **kwargs)


def register_payment_provider(*args, **kwargs):
    from bot.extensions.api import register_payment_provider as register

    return register(*args, **kwargs)


def register_audience_predicate(
    predicate_key: str,
    handler: Callable,
    *,
    replace: bool = False,
) -> str:
    """Register one bounded synchronous audience predicate."""
    _ensure_extension_mutation_allowed('register_audience_predicate')
    _require_active_capability('marketing.audience')
    _require_bool_option(replace, 'replace')
    extension_id = _require_current_extension()
    from bot.services.marketing_extensions import register_audience_predicate as register

    key = register(
        extension_id,
        predicate_key,
        _bind_extension_callable(handler, surface='policy'),
        replace=replace,
    )
    _record_registration('audience_predicates', key)
    return key


def register_referral_reward_policy(
    policy_key: str,
    handler: Callable,
    *,
    replace: bool = False,
) -> str:
    """Register one bounded idempotent referral reward policy."""
    _ensure_extension_mutation_allowed('register_referral_reward_policy')
    _require_active_capability('marketing.referrals')
    _require_bool_option(replace, 'replace')
    extension_id = _require_current_extension()
    from bot.services.marketing_extensions import register_referral_reward_policy as register

    key = register(
        extension_id,
        policy_key,
        _bind_extension_callable(handler, surface='business'),
        replace=replace,
    )
    _record_registration('referral_reward_policies', key)
    return key


def register_health_check(*args, **kwargs):
    from bot.extensions.api import register_health_check as register

    return register(*args, **kwargs)


def is_custom_extensions_enabled() -> bool:
    """Returns whether loading custom extensions is enabled."""
    from database.requests import get_setting

    return _as_bool(get_setting(CUSTOM_EXTENSIONS_ENABLED_SETTING, '0'))


def load_custom_extensions(
    extensions_dir: str | Path | None = None,
    *,
    enabled: bool | None = None,
) -> CustomExtensionsLoadResult:
    """Load compatible file/package extensions in dependency order."""
    _ensure_extension_mutation_allowed('load_custom_extensions')
    global _LAST_LOAD_RESULT

    if enabled is None:
        enabled = is_custom_extensions_enabled()
    base_dir = Path(extensions_dir) if extensions_dir is not None else CUSTOM_EXTENSIONS_DIR
    result = CustomExtensionsLoadResult(
        loader_enabled=bool(enabled),
        directory_fingerprint=_extension_directory_fingerprint(base_dir),
    )
    if not enabled:
        result.skipped = True
        result.reason = 'disabled'
        _LAST_LOAD_RESULT = result
        return result
    if not base_dir.exists():
        result.skipped = True
        result.reason = 'directory_missing'
        _LAST_LOAD_RESULT = result
        return result
    if base_dir.is_symlink():
        result.skipped = True
        result.reason = 'unsafe_symlink'
        _LAST_LOAD_RESULT = result
        return result
    if not base_dir.is_dir():
        result.skipped = True
        result.reason = 'not_directory'
        _LAST_LOAD_RESULT = result
        return result

    sources, discovery_failures = discover_extension_sources(base_dir)
    result.failed.update(discovery_failures)
    from database.requests import (
        extension_runtime_available,
        get_extension_installation,
    )

    persist_lifecycle = extension_runtime_available()

    active_sources: list[ExtensionSource] = []
    for source in sources:
        installation = (
            get_extension_installation(source.manifest.extension_id)
            if persist_lifecycle
            else None
        )
        if installation and installation.get('status') in {'disabled', 'uninstalled'}:
            result.disabled.append(source.manifest.extension_id)
            continue
        active_sources.append(source)
    ordered_sources, dependency_failures = _order_extension_sources(active_sources)
    result.failed.update(dependency_failures)

    for source in ordered_sources:
        extension_id = source.manifest.extension_id
        unavailable_dependencies = sorted(
            dependency.extension_id
            for dependency in source.manifest.dependencies
            if not dependency.optional
            and dependency.extension_id not in result.loaded
        )
        if unavailable_dependencies:
            result.failed[source.path.name] = (
                'extension dependency failed to activate: '
                + ', '.join(unavailable_dependencies)
            )
            continue
        registry_snapshot = _snapshot_runtime_registries()
        previous_registrations = _clone_extension_registrations(
            _registration.REGISTRATIONS.get(extension_id)
        )
        previous_installation = (
            get_extension_installation(extension_id) if persist_lifecycle else None
        )
        pending_activation = bool(
            previous_installation
            and previous_installation.get('status') == 'pending'
        )
        load_status = 'pending' if pending_activation else 'enabled'
        rollback_snapshot = str(
            (previous_installation or {}).get('rollback_snapshot') or ''
        )
        extension_token = _CURRENT_EXTENSION.set(extension_id)
        try:
            _remove_extension_runtime_registrations(extension_id)
            _registration.REGISTRATIONS.pop(extension_id, None)
            _registration.REGISTRATIONS[extension_id] = {
                item: set() for item in _registration.REGISTRATION_KINDS
            }
            from bot.extensions.registry import activate_extension_source
            from bot.utils.extension_settings import (
                register_extension_settings as register_settings,
            )
            from database.requests import (
                sync_extension_permissions,
                upsert_extension_installation,
            )

            activate_extension_source(source)
            if persist_lifecycle:
                upsert_extension_installation(
                    extension_id,
                    display_name=source.manifest.display_name,
                    version=source.manifest.version,
                    source_kind=source.kind,
                    entry_point=source.manifest.entry,
                    manifest=source.manifest.to_dict(),
                    status=load_status,
                    active_fingerprint=source.fingerprint,
                    candidate_fingerprint=(source.fingerprint if pending_activation else ''),
                    rollback_snapshot=rollback_snapshot,
                    schema_version=source.manifest.schema_version,
                    health_status='unknown',
                    restart_required=pending_activation,
                )
                sync_extension_permissions(
                    extension_id,
                    list(source.manifest.permissions),
                )
            if source.manifest.settings:
                register_settings(extension_id, list(source.manifest.settings))
                _record_registration('settings', extension_id)
            module = _load_extension_source_module(source)
            _register_manifest_healthcheck(source, module)
            if persist_lifecycle:
                upsert_extension_installation(
                    extension_id,
                    display_name=source.manifest.display_name,
                    version=source.manifest.version,
                    source_kind=source.kind,
                    entry_point=source.manifest.entry,
                    manifest=source.manifest.to_dict(),
                    status=load_status,
                    active_fingerprint=source.fingerprint,
                    candidate_fingerprint=(source.fingerprint if pending_activation else ''),
                    rollback_snapshot=rollback_snapshot,
                    schema_version=source.manifest.schema_version,
                    health_status='healthy',
                    restart_required=pending_activation,
                    loaded=True,
                )
        except Exception as exc:
            _discard_extension_source_modules(source)
            _restore_runtime_registries(registry_snapshot)
            if previous_registrations is not None:
                _registration.REGISTRATIONS[extension_id] = previous_registrations
            else:
                _registration.REGISTRATIONS.pop(extension_id, None)
            if persist_lifecycle:
                _restore_extension_installation_after_load_failure(
                    source,
                    previous_installation,
                    exc,
                )
            result.failed[source.path.name] = type(exc).__name__
            logger.warning(
                "Extension load failed: source=%s extension=%s error=%s",
                source.path.name,
                extension_id,
                type(exc).__name__,
            )
            continue
        finally:
            _CURRENT_EXTENSION.reset(extension_token)
        result.loaded.append(extension_id)

    _LAST_LOAD_RESULT = result
    return result


@_inspection_database()
def get_custom_extensions_diagnostics(
    extensions_dir: str | Path | None = None,
    *,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Return diagnostics, retaining initialized operation-ledger maintenance."""
    from database.requests import get_setting, has_installation_settings

    configured_value = get_setting(CUSTOM_EXTENSIONS_ENABLED_SETTING, '0') if has_installation_settings() else '0'
    if enabled is None:
        enabled = _as_bool(configured_value)

    base_dir = Path(extensions_dir) if extensions_dir is not None else CUSTOM_EXTENSIONS_DIR
    directory_status = _extension_directory_status(base_dir)
    files = _scan_extension_files(base_dir) if directory_status == 'ok' else []
    current_fingerprint = _extension_directory_fingerprint(base_dir)
    configured_enabled = bool(enabled)
    runtime_loader_enabled = bool(_LAST_LOAD_RESULT.loader_enabled)
    restart_required = configured_enabled != runtime_loader_enabled
    if configured_enabled and (
        current_fingerprint != _LAST_LOAD_RESULT.directory_fingerprint
    ):
        restart_required = True
    from bot.utils.extension_settings import get_all_extension_settings
    from bot.utils.page_flow import get_page_flow_runtime_diagnostics
    from bot.extensions.registry import registry_diagnostics
    from database.requests import (
        list_extension_core_operations,
        list_extension_installations,
        list_extension_permissions,
        list_extension_secret_keys,
    )

    installations = list_extension_installations()
    extension_state = []
    for item in installations:
        extension_id = str(item['extension_id'])
        safe_item = {
            key: value
            for key, value in item.items()
            if key not in {'manifest_json'}
        }
        safe_item['permissions'] = list_extension_permissions(extension_id)
        safe_item['secrets'] = {
            key: True for key in list_extension_secret_keys(extension_id)
        }
        extension_state.append(safe_item)

    return {
        'enabled': configured_enabled,
        'configured_value': configured_value,
        'configured_enabled': configured_enabled,
        'runtime_loader_enabled': runtime_loader_enabled,
        'restart_required': restart_required,
        'directory': str(base_dir),
        'directory_status': directory_status,
        'files': files,
        'last_load': _load_result_to_dict(_LAST_LOAD_RESULT),
        'registrations': _registrations_snapshot(),
        'registry_totals': _registry_totals(),
        'page_flow_runtime': get_page_flow_runtime_diagnostics(),
        'settings': get_all_extension_settings(),
        'platform_v2': registry_diagnostics(),
        'installations': extension_state,
        'recent_operations': [
            {
                key: value
                for key, value in item.items()
                if key not in {
                    'claim_token',
                    'request_json',
                    'request',
                    'result_json',
                    'result',
                }
            }
            for item in list_extension_core_operations(limit=25)
        ],
    }


def validate_custom_extension_file(path: str | Path) -> dict[str, Any]:
    """Statically checks one extension file without registering runtime points."""
    extension_path = Path(path)
    try:
        if not extension_path.is_file():
            raise ValueError('not_file')
        if not _EXTENSION_FILENAME_RE.fullmatch(extension_path.name):
            raise ValueError('invalid_filename')
        _validate_extension_source(extension_path)
        source = extension_path.read_text(encoding='utf-8')
        tree = ast.parse(source, filename=str(extension_path))
        _validate_static_extension_declarations(tree, extension_path.stem)
    except Exception as exc:
        return {
            'file': extension_path.name,
            'ok': False,
            'error': str(exc),
        }
    return {
        'file': extension_path.name,
        'ok': True,
        'error': '',
    }


def validate_custom_extension_candidate(path: str | Path) -> dict[str, Any]:
    """Statically validate a v2 file/package candidate without importing it."""
    candidate = Path(path)
    try:
        source = load_extension_source(candidate)
        for relative in source.files:
            source_file = (
                source.path.parent / relative
                if source.kind == 'file'
                else source.path / relative
            )
            if source_file.suffix != '.py':
                continue
            _validate_extension_source(
                source_file,
                package_root=source.path if source.kind == 'package' else None,
            )
            tree = ast.parse(
                source_file.read_text(encoding='utf-8'),
                filename=str(source_file),
            )
            _validate_static_extension_declarations(
                tree,
                source.manifest.extension_id,
            )
    except Exception as exc:
        return {
            'file': candidate.name,
            'ok': False,
            'error': str(exc),
        }
    return {
        'file': candidate.name,
        'ok': True,
        'error': '',
        'extension_id': source.manifest.extension_id,
        'kind': source.kind,
        'version': source.manifest.version,
        'fingerprint': source.fingerprint,
        'manifest': source.manifest.to_dict(),
        'files': list(source.files),
    }


def validate_custom_extensions_dir(extensions_dir: str | Path | None = None) -> dict[str, Any]:
    """Statically checks the extension directory without downloading files."""
    base_dir = Path(extensions_dir) if extensions_dir is not None else CUSTOM_EXTENSIONS_DIR
    directory_status = _extension_directory_status(base_dir)
    if directory_status != 'ok':
        return {
            'ok': False,
            'directory': str(base_dir),
            'directory_status': directory_status,
            'files': [],
        }
    files = [
        validate_custom_extension_candidate(path)
        for path in sorted(base_dir.iterdir(), key=lambda item: item.name.casefold())
        if not path.name.startswith(('_', '.'))
        and (
            (path.is_file() and path.suffix == '.py')
            or (path.is_dir() and not (path / '.uninstalled').is_file())
        )
    ]
    return {
        'ok': all(item['ok'] for item in files),
        'directory': str(base_dir),
        'directory_status': directory_status,
        'files': files,
    }


def _load_extension_module(path: Path) -> ModuleType:
    _validate_extension_source(path)

    module_name = f"_custom_extensions_{path.stem}_{abs(hash(path.resolve()))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"не удалось создать spec для {path.name}")

    module = ModuleType(module_name)
    module.__file__ = str(path)
    module.__package__ = ""
    sys.modules[module_name] = module
    try:
        source = path.read_text(encoding="utf-8")
        exec(compile(source, str(path), "exec"), module.__dict__)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def _load_extension_source_module(source: ExtensionSource) -> ModuleType:
    """Validate every Python file and import one file/package entry safely."""
    if source.kind == 'file':
        module = _load_extension_module(source.entry_path)
    else:
        for relative in source.files:
            path = source.path / relative
            if path.suffix == '.py':
                _validate_extension_source(path, package_root=source.path)
        module_root = (
            f"_custom_extensions_{source.manifest.extension_id}_"
            f"{source.fingerprint[:12]}"
        )
        package = ModuleType(module_root)
        package.__file__ = str(source.path / '__init__.py')
        package.__package__ = module_root
        package.__path__ = [str(source.path)]
        sys.modules[module_root] = package
        relative_entry = source.entry_path.relative_to(source.path).with_suffix('')
        module_suffix = '.'.join(relative_entry.parts)
        module_name = f"{module_root}.{module_suffix}"
        spec = importlib.util.spec_from_file_location(module_name, source.entry_path)
        if spec is None or spec.loader is None:
            sys.modules.pop(module_root, None)
            raise ImportError('cannot create extension package entry spec')
        module = importlib.util.module_from_spec(spec)
        module.__package__ = module_name.rpartition('.')[0]
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            for name in list(sys.modules):
                if name == module_root or name.startswith(f'{module_root}.'):
                    sys.modules.pop(name, None)
            raise
    if source.entry_callable:
        initializer = getattr(module, source.entry_callable, None)
        if not callable(initializer):
            raise ValueError('extension entry callable is unavailable')
        value = initializer()
        if inspect.isawaitable(value):
            close = getattr(value, 'close', None)
            if callable(close):
                close()
            raise TypeError('extension entry callable must be synchronous')
    return module


def _register_manifest_healthcheck(
    source: ExtensionSource,
    module: ModuleType,
) -> None:
    """Bind the named manifest healthcheck when code did not register it itself."""
    name = source.manifest.healthcheck
    if name is None:
        return
    handler = getattr(module, name, None)
    if not callable(handler):
        raise ValueError('extension manifest healthcheck is unavailable')
    from bot.extensions.registry import HEALTH_CHECKS, register_health_check

    if source.manifest.extension_id in HEALTH_CHECKS:
        return
    register_health_check(_bind_extension_callable(handler))


def _order_extension_sources(
    sources: list[ExtensionSource],
) -> tuple[list[ExtensionSource], dict[str, str]]:
    """Isolate missing/incompatible dependencies and order the healthy graph."""
    from bot.extensions.manifest import version_satisfies

    remaining = {item.manifest.extension_id: item for item in sources}
    failures: dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        for extension_id, source in list(remaining.items()):
            for dependency in source.manifest.dependencies:
                target = remaining.get(dependency.extension_id)
                if target is None:
                    if dependency.optional:
                        continue
                    failures[source.path.name] = (
                        f'missing extension dependency {dependency.extension_id}'
                    )
                    remaining.pop(extension_id, None)
                    changed = True
                    break
                if not version_satisfies(
                    target.manifest.version,
                    dependency.version,
                ):
                    failures[source.path.name] = (
                        f'extension dependency {dependency.extension_id} '
                        f'{target.manifest.version} does not satisfy {dependency.version}'
                    )
                    remaining.pop(extension_id, None)
                    changed = True
                    break

    dependencies = {
        extension_id: {
            dependency.extension_id
            for dependency in source.manifest.dependencies
            if not dependency.optional
            if dependency.extension_id in remaining
        }
        for extension_id, source in remaining.items()
    }
    ordered: list[ExtensionSource] = []
    while dependencies:
        ready = sorted(
            extension_id
            for extension_id, required in dependencies.items()
            if not required
        )
        if not ready:
            for extension_id in sorted(dependencies):
                source = remaining[extension_id]
                failures[source.path.name] = 'extension dependency cycle'
            break
        for extension_id in ready:
            ordered.append(remaining[extension_id])
            dependencies.pop(extension_id)
            for required in dependencies.values():
                required.discard(extension_id)
    return ordered, failures


def _restore_extension_installation_after_load_failure(
    source: ExtensionSource,
    previous: dict[str, Any] | None,
    exc: Exception,
) -> None:
    from database.requests import (
        sync_extension_permissions,
        upsert_extension_installation,
    )

    try:
        if previous:
            previous_manifest = previous.get('manifest') or {}
            sync_extension_permissions(
                source.manifest.extension_id,
                list(previous_manifest.get('permissions') or []),
            )
            upsert_extension_installation(
                source.manifest.extension_id,
                display_name=str(previous['display_name']),
                version=str(previous['version']),
                source_kind=str(previous['source_kind']),
                entry_point=str(previous['entry_point']),
                manifest=previous_manifest,
                status=str(previous['status']),
                active_fingerprint=str(previous.get('active_fingerprint') or ''),
                candidate_fingerprint=str(previous.get('candidate_fingerprint') or ''),
                rollback_snapshot=str(previous.get('rollback_snapshot') or ''),
                schema_version=int(previous.get('schema_version') or 0),
                health_status='degraded',
                last_error_code='load_failed',
                last_error_detail=type(exc).__name__,
                restart_required=bool(previous.get('restart_required')),
            )
            return
        upsert_extension_installation(
            source.manifest.extension_id,
            display_name=source.manifest.display_name,
            version=source.manifest.version,
            source_kind=source.kind,
            entry_point=source.manifest.entry,
            manifest=source.manifest.to_dict(),
            status='failed',
            candidate_fingerprint=source.fingerprint,
            schema_version=source.manifest.schema_version,
            health_status='failed',
            last_error_code='load_failed',
            last_error_detail=type(exc).__name__,
        )
    except Exception:
        logger.exception(
            'Cannot persist extension load failure: extension=%s',
            source.manifest.extension_id,
        )


def _validate_relative_import(node: ast.ImportFrom, path: Path, package_root: Path) -> None:
    """Keep package imports out of mutable data and excluded cache directories."""
    parents = path.relative_to(package_root).parent.parts
    ascend = node.level - 1
    if ascend > len(parents):
        raise ValueError("relative import escapes the extension package")
    base = parents[:len(parents) - ascend]
    module = base + tuple((node.module or '').split('.')) if node.module else base
    targets = [module, *(module + (alias.name,) for alias in node.names)]
    if any(
        (parts and parts[0] == 'data') or '__pycache__' in parts
        for parts in targets
    ):
        raise ValueError("extension imports must belong to validated package source")


def _validate_extension_source(path: Path, *, package_root: Path | None = None) -> None:
    """Rejects standard attempts to bypass the public extension API through direct access to the database."""
    source = path.read_text(encoding='utf-8')
    tree = ast.parse(source, filename=str(path))
    dynamic_import_names = {'__import__', 'import_module'}
    dynamic_code_names = set(_BLOCKED_DYNAMIC_CODE_CALLS)
    io_names = set(_BLOCKED_IO_CALLS)
    introspection_names = set(_BLOCKED_INTROSPECTION_CALLS)
    getattr_names = set(_GETATTR_CALLS)
    dunder_getattribute_names = set(_DUNDER_GETATTRIBUTE_CALLS)
    constant_string_names: dict[str, str] = {}
    public_custom_extensions_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == '__builtins__':
            raise ValueError(
                "extensions cannot access the builtins registry; use the public extension API"
            )
        if isinstance(node, ast.Attribute) and node.attr.startswith('_'):
            raise ValueError(
                "extensions cannot access private attributes; use the public extension API"
            )
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_public_custom_extensions_import(alias.name):
                    if not alias.asname:
                        raise ValueError(
                            "import bot.utils.custom_extensions должен использовать alias public API"
                        )
                    public_custom_extensions_aliases.add(alias.asname)
                    continue
                _raise_if_blocked_import(alias.name)
            continue

        if isinstance(node, ast.ImportFrom):
            if node.level:
                if package_root is None:
                    raise ValueError("relative imports require an extension package")
                _validate_relative_import(node, path, package_root)
            public_from_bot_utils = _is_allowed_public_custom_extensions_import_from(node)
            public_from_api_module = _is_public_custom_extensions_import_from(node)
            if not public_from_bot_utils and not public_from_api_module:
                _raise_if_blocked_import(node.module or '')
            for alias in node.names:
                if public_from_api_module:
                    _raise_if_private_custom_extensions_api_name(alias.name)
                _raise_if_blocked_import(f"{node.module or ''}.{alias.name}")
                if public_from_bot_utils and alias.name == 'custom_extensions':
                    public_custom_extensions_aliases.add(alias.asname or alias.name)
            _collect_dynamic_import_aliases(node, dynamic_import_names)
            _collect_dynamic_code_aliases(node, dynamic_code_names)
            _collect_introspection_aliases(node, introspection_names)
            _collect_getattr_aliases(node, getattr_names)
            continue

        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            _collect_constant_string_assignment_aliases(node, constant_string_names)
            _collect_dynamic_import_assignment_aliases(
                node,
                dynamic_import_names,
                constant_string_names,
            )
            _collect_dynamic_code_assignment_aliases(
                node,
                dynamic_code_names,
                constant_string_names,
            )
            _collect_blocked_io_assignment_aliases(
                node,
                io_names,
                constant_string_names,
            )
            _collect_introspection_assignment_aliases(
                node,
                introspection_names,
                constant_string_names,
            )
            _collect_getattr_assignment_aliases(
                node,
                getattr_names,
                constant_string_names,
            )
            _collect_dunder_getattribute_assignment_aliases(
                node,
                dunder_getattribute_names,
                getattr_names,
                constant_string_names,
            )
            continue

        if (
            isinstance(node, ast.Call)
            and _is_custom_extensions_dynamic_import(
                node,
                dynamic_import_names,
                constant_string_names,
            )
        ):
            raise ValueError(
                "dynamic import bot.utils.custom_extensions запрещён; используйте static public API import"
            )
        if (
            isinstance(node, ast.Call)
            and _is_blocked_dynamic_import(node, dynamic_import_names, constant_string_names)
        ):
            _raise_if_blocked_import('database')
        if (
            isinstance(node, ast.Attribute)
            and _is_public_custom_extensions_alias(node.value, public_custom_extensions_aliases)
        ):
            _raise_if_private_custom_extensions_api_name(node.attr)
        if isinstance(node, ast.Call) and _is_getattr_reference(
            node.func,
            getattr_names,
            constant_string_names,
        ):
            attribute = (
                _resolve_static_string(node.args[1], constant_string_names)
                if len(node.args) >= 2
                else None
            )
            if attribute is None or attribute.startswith('_'):
                raise ValueError(
                    "extensions cannot use dynamic or private attribute access"
                )
        if isinstance(node, ast.Call) and _is_introspection_reference(
            node.func,
            introspection_names,
            constant_string_names,
        ):
            raise ValueError("extensions cannot use vars/dir introspection")
        if isinstance(node, ast.Call) and _is_dunder_getattribute_reference(
            node.func,
            dunder_getattribute_names,
            getattr_names,
            constant_string_names,
        ):
            raise ValueError("extensions cannot use __getattribute__ directly")
        if (
            isinstance(node, ast.Call)
            and _is_blocked_custom_extensions_getattr(
                node,
                public_custom_extensions_aliases,
                getattr_names,
                constant_string_names,
            )
        ):
            raise ValueError("расширениям доступен только public API bot.utils.custom_extensions")
        if (
            isinstance(node, ast.Call)
            and _is_blocked_custom_extensions_dunder_getattribute(
                node,
                public_custom_extensions_aliases,
                dunder_getattribute_names,
                constant_string_names,
            )
        ):
            raise ValueError("расширениям запрещён introspection private API bot.utils.custom_extensions")
        if (
            isinstance(node, ast.Call)
            and _is_blocked_custom_extensions_introspection(
                node,
                public_custom_extensions_aliases,
                introspection_names,
                constant_string_names,
            )
        ):
            raise ValueError("расширениям запрещён introspection private API bot.utils.custom_extensions")
        if (
            isinstance(node, ast.Call)
            and _is_blocked_dynamic_code_call(node, dynamic_code_names, constant_string_names)
        ):
            raise ValueError(
                "расширениям запрещены eval/exec/compile; используйте public extension API"
            )
        if isinstance(node, ast.Call) and _is_blocked_io_call(
            node,
            io_names,
            constant_string_names,
        ):
            raise ValueError(
                "extensions cannot use direct process or file I/O; "
                "use the public extension API"
            )


def _validate_static_extension_declarations(tree: ast.AST, extension_id: str) -> None:
    """Checks obvious static public API calls without executing extension code."""
    from bot.utils.action_registry import normalize_callback_data
    from bot.utils.action_policy import normalize_action_policy_actions
    from bot.utils.extension_callbacks import normalize_extension_action_name
    from bot.utils.extension_commands import (
        normalize_extension_command_description,
        validate_extension_command_availability,
    )
    from bot.utils.extension_settings import normalize_extension_settings_fields
    from database.db_extensions import normalize_extension_id, validate_extension_schema_migrations

    expected_extension_id = normalize_extension_id(extension_id)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = _static_call_name(node.func)
        if func_name == 'register_callback_handler' and node.args:
            action_name = _literal_string_arg(node.args[0])
            if action_name is not None:
                normalize_extension_action_name(action_name)
        elif func_name == 'register_action_policy':
            for keyword in node.keywords:
                if keyword.arg != 'actions':
                    continue
                actions = _literal_value_arg(keyword.value)
                if actions is not None:
                    normalize_action_policy_actions(actions)
                break
        elif func_name == 'register_command_handler':
            command = _literal_string_arg(node.args[0]) if node.args else None
            if command is None:
                command = _literal_keyword_string_arg(node, 'command')
            if command is not None:
                validate_extension_command_availability(command)
            description = None
            if len(node.args) >= 2:
                description = _literal_string_arg(node.args[1])
            if description is None:
                description = _literal_keyword_string_arg(node, 'description')
            if description is not None:
                normalize_extension_command_description(description)
        elif func_name == 'register_action_handler' and node.args:
            action_value = _literal_string_arg(node.args[0])
            if action_value is not None and not action_value.strip().startswith('cmd_ext_'):
                raise ValueError("action_value расширения должен начинаться с cmd_ext_")
            if len(node.args) >= 2:
                callback_data = _literal_string_arg(node.args[1])
                if callback_data is not None:
                    normalize_callback_data(callback_data, 'callback_data')
        elif func_name == 'register_extension_schema' and node.args:
            schema_extension_id = _literal_string_arg(node.args[0])
            if schema_extension_id is not None and normalize_extension_id(schema_extension_id) != expected_extension_id:
                raise ValueError('extension_id schema должен совпадать с именем extension-файла')
            if len(node.args) >= 2:
                migrations = _literal_value_arg(node.args[1])
                if migrations is not None:
                    validate_extension_schema_migrations(expected_extension_id, migrations)
        elif func_name == 'register_extension_settings' and node.args:
            fields = _literal_value_arg(node.args[0])
            if fields is not None:
                normalize_extension_settings_fields(fields)


def _static_call_name(func: ast.AST) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ''


def _literal_string_arg(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _literal_keyword_string_arg(node: ast.Call, name: str) -> str | None:
    for keyword in node.keywords:
        if keyword.arg == name:
            return _literal_string_arg(keyword.value)
    return None


def _literal_value_arg(node: ast.AST) -> Any | None:
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None


def _raise_if_blocked_import(module_name: str) -> None:
    if _is_blocked_import_module(module_name):
        raise ValueError(
            "расширениям запрещён прямой импорт sqlite3/database/sys/internal registries/core runtime modules; "
            "используйте public extension API"
        )


def _is_allowed_public_custom_extensions_import_from(node: ast.ImportFrom) -> bool:
    return (
        str(node.module or '').casefold() == 'bot.utils'
        and bool(node.names)
        and all(alias.name == 'custom_extensions' for alias in node.names)
    )


def _is_public_custom_extensions_import(module_name: str) -> bool:
    return str(module_name or '').strip().casefold() == 'bot.utils.custom_extensions'


def _is_public_custom_extensions_import_from(node: ast.ImportFrom) -> bool:
    return str(node.module or '').casefold() == 'bot.utils.custom_extensions'


def _raise_if_private_custom_extensions_api_name(name: str) -> None:
    if name == '*' or name not in _PUBLIC_CUSTOM_EXTENSIONS_API:
        raise ValueError("расширениям доступен только public API bot.utils.custom_extensions")


def _is_public_custom_extensions_alias(node: ast.AST, aliases: set[str]) -> bool:
    return isinstance(node, ast.Name) and node.id in aliases


def _is_blocked_custom_extensions_getattr(
    node: ast.Call,
    aliases: set[str],
    getattr_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    if not _is_getattr_reference(node.func, getattr_names, constant_string_names) or len(node.args) < 2:
        return False
    if not _is_public_custom_extensions_alias(node.args[0], aliases):
        return False
    attr_name = _resolve_static_string(node.args[1], constant_string_names)
    return attr_name not in _PUBLIC_CUSTOM_EXTENSIONS_API


def _is_blocked_custom_extensions_dunder_getattribute(
    node: ast.Call,
    aliases: set[str],
    dunder_getattribute_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    if not node.args or not _is_public_custom_extensions_alias(node.args[0], aliases):
        return False
    if isinstance(node.func, ast.Attribute):
        return node.func.attr in _DUNDER_GETATTRIBUTE_CALLS
    if isinstance(node.func, ast.Name):
        return node.func.id in dunder_getattribute_names
    if isinstance(node.func, ast.Subscript):
        return _is_subscript_dunder_getattribute_reference(node.func, constant_string_names)
    return False


def _is_blocked_custom_extensions_introspection(
    node: ast.Call,
    aliases: set[str],
    introspection_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    if not _is_introspection_reference(node.func, introspection_names, constant_string_names):
        return False
    return bool(node.args) and _is_public_custom_extensions_alias(node.args[0], aliases)


def _collect_dynamic_import_aliases(node: ast.ImportFrom, names: set[str]) -> None:
    module_name = str(node.module or '')
    if module_name == 'importlib':
        for alias in node.names:
            if alias.name == 'import_module':
                names.add(alias.asname or alias.name)
    if module_name == 'builtins':
        for alias in node.names:
            if alias.name == '__import__':
                names.add(alias.asname or alias.name)


def _collect_dynamic_code_aliases(node: ast.ImportFrom, names: set[str]) -> None:
    module_name = str(node.module or '')
    if module_name != 'builtins':
        return
    for alias in node.names:
        if alias.name in _BLOCKED_DYNAMIC_CODE_CALLS:
            names.add(alias.asname or alias.name)


def _collect_introspection_aliases(node: ast.ImportFrom, names: set[str]) -> None:
    module_name = str(node.module or '')
    if module_name != 'builtins':
        return
    for alias in node.names:
        if alias.name in _BLOCKED_INTROSPECTION_CALLS:
            names.add(alias.asname or alias.name)


def _collect_getattr_aliases(node: ast.ImportFrom, names: set[str]) -> None:
    module_name = str(node.module or '')
    if module_name != 'builtins':
        return
    for alias in node.names:
        if alias.name in _GETATTR_CALLS:
            names.add(alias.asname or alias.name)


def _collect_dynamic_import_assignment_aliases(
    node: ast.Assign | ast.AnnAssign,
    names: set[str],
    constant_string_names: dict[str, str],
) -> None:
    value = node.value
    if value is None or not _is_dynamic_import_reference(value, names, constant_string_names):
        return

    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)


def _collect_dynamic_code_assignment_aliases(
    node: ast.Assign | ast.AnnAssign,
    names: set[str],
    constant_string_names: dict[str, str],
) -> None:
    value = node.value
    if value is None or not _is_dynamic_code_reference(value, names, constant_string_names):
        return

    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)


def _collect_blocked_io_assignment_aliases(
    node: ast.Assign | ast.AnnAssign,
    names: set[str],
    constant_string_names: dict[str, str],
) -> None:
    value = node.value
    if value is None or not _is_blocked_io_reference(
        value,
        names,
        constant_string_names,
    ):
        return
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)


def _collect_introspection_assignment_aliases(
    node: ast.Assign | ast.AnnAssign,
    names: set[str],
    constant_string_names: dict[str, str],
) -> None:
    value = node.value
    if value is None or not _is_introspection_reference(value, names, constant_string_names):
        return

    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)


def _collect_getattr_assignment_aliases(
    node: ast.Assign | ast.AnnAssign,
    names: set[str],
    constant_string_names: dict[str, str],
) -> None:
    value = node.value
    if value is None or not _is_getattr_reference(value, names, constant_string_names):
        return

    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)


def _collect_dunder_getattribute_assignment_aliases(
    node: ast.Assign | ast.AnnAssign,
    names: set[str],
    getattr_names: set[str],
    constant_string_names: dict[str, str],
) -> None:
    value = node.value
    if value is None or not _is_dunder_getattribute_reference(
        value,
        names,
        getattr_names,
        constant_string_names,
    ):
        return

    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        if isinstance(target, ast.Name):
            names.add(target.id)


def _collect_constant_string_assignment_aliases(
    node: ast.Assign | ast.AnnAssign,
    names: dict[str, str],
) -> None:
    value = node.value
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        resolved_value = value.value
    elif isinstance(value, ast.Name) and value.id in names:
        resolved_value = names[value.id]
    else:
        resolved_value = None

    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for target in targets:
        if not isinstance(target, ast.Name):
            continue
        if resolved_value is None:
            names.pop(target.id, None)
        else:
            names[target.id] = resolved_value


def _is_dynamic_import_reference(
    node: ast.AST,
    dynamic_import_names: set[str],
    constant_string_names: dict[str, str] | None = None,
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in dynamic_import_names
    if isinstance(node, ast.Attribute):
        return node.attr in {'import_module', '__import__'}
    if isinstance(node, ast.Subscript):
        return _is_subscript_dynamic_import_reference(node, constant_string_names or {})
    if isinstance(node, ast.Call):
        return _is_getattr_dynamic_import_reference(node, constant_string_names or {})
    return False


def _is_dynamic_code_reference(
    node: ast.AST,
    dynamic_code_names: set[str],
    constant_string_names: dict[str, str] | None = None,
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in dynamic_code_names
    if isinstance(node, ast.Attribute):
        return node.attr in _BLOCKED_DYNAMIC_CODE_CALLS
    if isinstance(node, ast.Subscript):
        return _is_subscript_dynamic_code_reference(node, constant_string_names or {})
    if isinstance(node, ast.Call):
        return _is_getattr_dynamic_code_reference(node, constant_string_names or {})
    return False


def _is_blocked_io_reference(
    node: ast.AST,
    io_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in io_names
    if isinstance(node, ast.Attribute):
        return node.attr in _BLOCKED_IO_CALLS
    if isinstance(node, ast.Subscript) and _is_builtins_reference(node.value):
        return _resolve_static_string(node.slice, constant_string_names) in _BLOCKED_IO_CALLS
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == 'getattr'
        and len(node.args) >= 2
    ):
        return _resolve_static_string(node.args[1], constant_string_names) in _BLOCKED_IO_CALLS
    return False


def _is_blocked_io_call(
    node: ast.Call,
    io_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    return _is_blocked_io_reference(node.func, io_names, constant_string_names)


def _is_introspection_reference(
    node: ast.AST,
    introspection_names: set[str],
    constant_string_names: dict[str, str] | None = None,
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in introspection_names
    if isinstance(node, ast.Attribute):
        return node.attr in _BLOCKED_INTROSPECTION_CALLS
    if isinstance(node, ast.Subscript):
        return _is_subscript_introspection_reference(node, constant_string_names or {})
    if isinstance(node, ast.Call):
        return _is_getattr_introspection_reference(node, constant_string_names or {})
    return False


def _is_getattr_reference(
    node: ast.AST,
    getattr_names: set[str],
    constant_string_names: dict[str, str] | None = None,
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in getattr_names
    if isinstance(node, ast.Attribute):
        return node.attr in _GETATTR_CALLS
    if isinstance(node, ast.Subscript):
        return _is_subscript_getattr_reference(node, constant_string_names or {})
    if isinstance(node, ast.Call):
        return _is_getattr_getattr_reference(node, constant_string_names or {})
    return False


def _is_dunder_getattribute_reference(
    node: ast.AST,
    dunder_getattribute_names: set[str],
    getattr_names: set[str],
    constant_string_names: dict[str, str] | None = None,
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in dunder_getattribute_names
    if isinstance(node, ast.Attribute):
        return node.attr in _DUNDER_GETATTRIBUTE_CALLS
    if isinstance(node, ast.Subscript):
        return _is_subscript_dunder_getattribute_reference(node, constant_string_names or {})
    if isinstance(node, ast.Call):
        return _is_getattr_dunder_getattribute_reference(
            node,
            getattr_names,
            constant_string_names or {},
        )
    return False


def _is_blocked_dynamic_import(
    node: ast.Call,
    dynamic_import_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    func = node.func
    return _is_dynamic_import_reference(
        func,
        dynamic_import_names,
        constant_string_names,
    )


def _is_custom_extensions_dynamic_import(
    node: ast.Call,
    dynamic_import_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    func = node.func
    if not _is_dynamic_import_reference(func, dynamic_import_names, constant_string_names) or not node.args:
        return False

    module_name = _resolve_static_string(node.args[0], constant_string_names)
    return _is_public_custom_extensions_import(module_name or '')


def _is_blocked_import_module(module_name: str) -> bool:
    value = str(module_name or '').strip().casefold()
    if not value:
        return False
    if any(value == prefix or value.startswith(f'{prefix}.') for prefix in _ALLOWED_IMPORT_PREFIXES):
        return False
    if value == 'bot' or value.startswith('bot.'):
        return True
    if value in _BLOCKED_IMPORT_MODULES:
        return True
    root = value.split('.', 1)[0]
    if root in _BLOCKED_IMPORT_ROOTS:
        return True
    return any(
        value == prefix or value.startswith(f'{prefix}.')
        for prefix in _BLOCKED_IMPORT_PREFIXES
    )


def _is_blocked_dynamic_code_call(
    node: ast.Call,
    dynamic_code_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    return _is_dynamic_code_reference(node.func, dynamic_code_names, constant_string_names)


def _is_getattr_dynamic_import_reference(node: ast.Call, constant_string_names: dict[str, str]) -> bool:
    if not isinstance(node.func, ast.Name) or node.func.id != 'getattr' or len(node.args) < 2:
        return False
    attr_name = _resolve_static_string(node.args[1], constant_string_names)
    return attr_name in {'import_module', '__import__'}


def _is_subscript_dynamic_import_reference(node: ast.Subscript, constant_string_names: dict[str, str]) -> bool:
    if not _is_builtins_reference(node.value):
        return False
    item_name = _resolve_static_string(node.slice, constant_string_names)
    return item_name == '__import__'


def _is_getattr_dynamic_code_reference(node: ast.Call, constant_string_names: dict[str, str]) -> bool:
    if not isinstance(node.func, ast.Name) or node.func.id != 'getattr' or len(node.args) < 2:
        return False
    attr_name = _resolve_static_string(node.args[1], constant_string_names)
    return attr_name in _BLOCKED_DYNAMIC_CODE_CALLS


def _is_subscript_dynamic_code_reference(node: ast.Subscript, constant_string_names: dict[str, str]) -> bool:
    if not _is_builtins_reference(node.value):
        return False
    item_name = _resolve_static_string(node.slice, constant_string_names)
    return item_name in _BLOCKED_DYNAMIC_CODE_CALLS


def _is_getattr_introspection_reference(node: ast.Call, constant_string_names: dict[str, str]) -> bool:
    if not isinstance(node.func, ast.Name) or node.func.id != 'getattr' or len(node.args) < 2:
        return False
    attr_name = _resolve_static_string(node.args[1], constant_string_names)
    return attr_name in _BLOCKED_INTROSPECTION_CALLS


def _is_subscript_introspection_reference(node: ast.Subscript, constant_string_names: dict[str, str]) -> bool:
    if not _is_builtins_reference(node.value):
        return False
    item_name = _resolve_static_string(node.slice, constant_string_names)
    return item_name in _BLOCKED_INTROSPECTION_CALLS


def _is_getattr_getattr_reference(node: ast.Call, constant_string_names: dict[str, str]) -> bool:
    if not isinstance(node.func, ast.Name) or node.func.id != 'getattr' or len(node.args) < 2:
        return False
    attr_name = _resolve_static_string(node.args[1], constant_string_names)
    return attr_name in _GETATTR_CALLS


def _is_getattr_dunder_getattribute_reference(
    node: ast.Call,
    getattr_names: set[str],
    constant_string_names: dict[str, str],
) -> bool:
    if not _is_getattr_reference(node.func, getattr_names, constant_string_names) or len(node.args) < 2:
        return False
    attr_name = _resolve_static_string(node.args[1], constant_string_names)
    return attr_name in _DUNDER_GETATTRIBUTE_CALLS


def _is_subscript_dunder_getattribute_reference(node: ast.Subscript, constant_string_names: dict[str, str]) -> bool:
    item_name = _resolve_static_string(node.slice, constant_string_names)
    return item_name in _DUNDER_GETATTRIBUTE_CALLS


def _is_subscript_getattr_reference(node: ast.Subscript, constant_string_names: dict[str, str]) -> bool:
    if not _is_builtins_reference(node.value):
        return False
    item_name = _resolve_static_string(node.slice, constant_string_names)
    return item_name in _GETATTR_CALLS


def _is_builtins_reference(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == '__builtins__'


def _resolve_static_string(node: ast.AST, names: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return names.get(node.id)
    return None


def _ensure_extension_mutation_allowed(operation: str) -> None:
    """Keep semantic action policies declarative and side-effect free."""
    from bot.utils.action_policy import ensure_action_policy_mutation_allowed

    ensure_action_policy_mutation_allowed(operation)


def _require_active_capability(capability: str) -> None:
    """Keep direct validation helpers compatible while gating loaded code."""
    extension_id = _CURRENT_EXTENSION.get()
    if extension_id is None:
        return
    from bot.extensions.registry import require_capability

    require_capability(capability, extension_id=extension_id)


def _require_current_extension_namespace(extension_id: str) -> str:
    from database.requests import normalize_extension_id

    ext_id = normalize_extension_id(extension_id)
    current_extension = _CURRENT_EXTENSION.get()
    if current_extension is None:
        return ext_id

    current_id = normalize_extension_id(current_extension)
    if ext_id != current_id:
        raise ValueError('extension_id должен совпадать с именем текущего расширения')
    return ext_id


def _require_extension_registry_name(name: str, kind: str) -> str:
    registry_name = _require_text(name, f'{kind} name').strip()
    if not registry_name.casefold().startswith('ext_'):
        raise ValueError(f"{kind} расширения должен начинаться с ext_")
    return registry_name


def _require_extension_owned_registry_name(name: str, kind: str) -> str:
    from database.requests import normalize_extension_id

    registry_name = _require_text(name, f'{kind} name').strip()
    normalized_name = registry_name.casefold()
    if normalized_name.startswith(('ext_', 'ext.')):
        return registry_name

    current_extension = _CURRENT_EXTENSION.get()
    if current_extension is not None:
        current_id = normalize_extension_id(current_extension)
        if normalized_name.startswith(f'{current_id}.'):
            return registry_name

    raise ValueError(
        f"{kind} расширения должен начинаться с ext_, ext. "
        "или namespace текущего расширения"
    )


def _require_text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} должен быть строкой")
    return value


def _require_bool_option(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} должен быть bool")
    return value




def _bind_presentation_callable(func: Callable) -> Callable:
    """Adapt the internal two-argument page contract to display data only."""
    bound = _bind_extension_callable(func, surface="presentation")

    async def invoke(target, context):
        from bot.extensions.registry import _json_mapping
        from bot.extensions.runtime_context import current_execution, extension_execution_context

        execution = current_execution()
        with extension_execution_context(execution, surface="presentation"):
            value = bound(_json_mapping(context, "extension presentation context"))
            if inspect.isawaitable(value):
                value = await value
            return value
    return invoke


def _extension_directory_status(base_dir: Path) -> str:
    if not base_dir.exists():
        return 'directory_missing'
    if base_dir.is_symlink():
        return 'unsafe_symlink'
    if not base_dir.is_dir():
        return 'not_directory'
    return 'ok'


def _scan_extension_files(base_dir: Path) -> list[dict[str, str]]:
    files: list[dict[str, str]] = []
    for path in sorted(base_dir.iterdir(), key=lambda item: item.name.casefold()):
        if not (path.is_dir() or path.suffix == '.py'):
            continue
        if path.name.startswith(('_', '.')):
            status = 'ignored_private'
        elif path.is_dir() and (path / '.uninstalled').is_file():
            status = 'uninstalled_data'
        else:
            try:
                source = load_extension_source(path)
            except Exception:
                status = 'invalid'
            else:
                files.append({
                    'file': path.name,
                    'extension': source.manifest.extension_id,
                    'status': 'candidate',
                    'kind': source.kind,
                    'version': source.manifest.version,
                    'fingerprint': source.fingerprint,
                })
                continue
        files.append({
            'file': path.name,
            'extension': path.stem,
            'status': status,
        })
    return files


def _extension_directory_fingerprint(base_dir: Path) -> str:
    """Hash executable extension sources, excluding candidates and mutable data."""
    digest = hashlib.sha256()
    status = _extension_directory_status(base_dir)
    digest.update(status.encode('utf-8'))
    if status != 'ok':
        return digest.hexdigest()
    sources, failures = discover_extension_sources(base_dir)
    for source in sorted(sources, key=lambda item: item.manifest.extension_id):
        digest.update(source.path.name.encode('utf-8'))
        digest.update(source.fingerprint.encode('ascii'))
    for name, error in sorted(failures.items()):
        digest.update(name.encode('utf-8'))
        digest.update(error.encode('utf-8', errors='replace'))
    return digest.hexdigest()


def _load_result_to_dict(result: CustomExtensionsLoadResult) -> dict[str, Any]:
    return {
        'loaded': list(result.loaded),
        'failed': dict(result.failed),
        'disabled': list(result.disabled),
        'skipped': bool(result.skipped),
        'reason': str(result.reason or ''),
        'loader_enabled': bool(result.loader_enabled),
        'directory_fingerprint': str(result.directory_fingerprint or ''),
    }


def _registrations_snapshot() -> dict[str, dict[str, list[str]]]:
    snapshot: dict[str, dict[str, list[str]]] = {}
    for extension_name, registrations in sorted(_registration.REGISTRATIONS.items()):
        snapshot[extension_name] = {
            kind: sorted(value for value in registrations.get(kind, set()) if value)
            for kind in _registration.REGISTRATION_KINDS
        }
    return snapshot


def _clone_extension_registrations(
    registrations: dict[str, set[str]] | None,
) -> dict[str, set[str]] | None:
    if registrations is None:
        return None
    return {
        kind: set(registrations.get(kind, set()))
        for kind in _registration.REGISTRATION_KINDS
    }


def _remove_extension_runtime_registrations(extension_id: str) -> None:
    registrations = _registration.REGISTRATIONS.get(extension_id) or {
        item: set() for item in _registration.REGISTRATION_KINDS
    }

    from bot.utils import page_flow
    from bot.utils.action_policy import remove_action_policies
    from bot.utils.action_registry import ACTION_REGISTRY
    from bot.utils.extension_callbacks import remove_extension_callback_handlers
    from bot.utils.extension_commands import remove_extension_command_handlers
    from bot.utils.extension_settings import remove_extension_settings
    from bot.utils.user_access import remove_user_access_guards
    from bot.extensions.registry import get_active_source, remove_extension_registrations
    from bot.services.domain_events import remove_extension_event_consumers
    from bot.worker.registry import remove_extension_job_handlers
    from bot.utils.action_registry import SYSTEM_COLLECTIONS
    from bot.services.marketing_extensions import remove_marketing_extension_registrations

    for name in registrations.get('actions', set()):
        ACTION_REGISTRY.pop(name, None)
    remove_action_policies(registrations.get('action_policies', set()))
    for name in registrations.get('guards', set()):
        page_flow.remove_page_flow_registration('guard', name)
    for name in registrations.get('page_hooks', set()):
        page_flow.remove_page_flow_registration('hook', name)
    remove_extension_callback_handlers(extension_id, registrations.get('callback_handlers', set()))
    remove_extension_command_handlers(extension_id, registrations.get('command_handlers', set()))
    remove_user_access_guards(registrations.get('user_access_guards', set()))
    if registrations.get('settings'):
        remove_extension_settings(extension_id)
    for name in registrations.get('collection_providers', set()):
        SYSTEM_COLLECTIONS.pop(name, None)
    active_source = get_active_source(extension_id)
    remove_extension_event_consumers(extension_id)
    remove_extension_job_handlers(extension_id)
    remove_marketing_extension_registrations(extension_id)
    remove_extension_registrations(extension_id)
    if active_source is not None:
        _discard_extension_source_modules(active_source)


def _discard_extension_source_modules(source: ExtensionSource) -> None:
    if source.kind == 'file':
        module_root = (
            f"_custom_extensions_{source.entry_path.stem}_"
            f"{abs(hash(source.entry_path.resolve()))}"
        )
    else:
        module_root = (
            f"_custom_extensions_{source.manifest.extension_id}_"
            f"{source.fingerprint[:12]}"
        )
    for module_name in list(sys.modules):
        if module_name == module_root or module_name.startswith(module_root + '.'):
            sys.modules.pop(module_name, None)


def _snapshot_runtime_registries() -> dict[str, Any]:
    from bot.utils import page_flow
    from bot.utils.action_policy import ACTION_POLICIES
    from bot.utils.action_registry import ACTION_REGISTRY
    from bot.utils.extension_callbacks import EXTENSION_ACCESS_CHECK_CALLBACKS, EXTENSION_CALLBACK_HANDLERS
    from bot.utils.extension_commands import EXTENSION_COMMAND_DEFINITIONS, EXTENSION_COMMAND_HANDLERS
    from bot.utils.extension_settings import EXTENSION_SETTINGS
    from bot.utils.user_access import USER_ACCESS_GUARDS
    from bot.extensions.registry import snapshot_registry_state
    from bot.services.domain_events import CORE_EVENT_CONSUMERS
    from bot.worker.registry import JOB_HANDLERS
    from bot.utils.action_registry import SYSTEM_COLLECTIONS
    from bot.services.marketing_extensions import snapshot_marketing_extension_registries

    return {
        'actions': dict(ACTION_REGISTRY),
        'action_policies': {
            name: dict(registration)
            for name, registration in ACTION_POLICIES.items()
        },
        'guards': dict(page_flow.PAGE_GUARDS),
        'page_hooks': dict(page_flow.PAGE_HOOKS),
        'page_flow_runtime': page_flow.snapshot_page_flow_runtime_state(),
        'callback_handlers': dict(EXTENSION_CALLBACK_HANDLERS),
        'access_check_callbacks': set(EXTENSION_ACCESS_CHECK_CALLBACKS),
        'command_handlers': dict(EXTENSION_COMMAND_HANDLERS),
        'command_definitions': dict(EXTENSION_COMMAND_DEFINITIONS),
        'user_access_guards': dict(USER_ACCESS_GUARDS),
        'settings': {
            extension_id: [dict(field) for field in fields]
            for extension_id, fields in EXTENSION_SETTINGS.items()
        },
        'extension_v2': snapshot_registry_state(),
        'event_consumers': dict(CORE_EVENT_CONSUMERS),
        'job_handlers': dict(JOB_HANDLERS),
        'system_collections': dict(SYSTEM_COLLECTIONS),
        'marketing_extensions': snapshot_marketing_extension_registries(),
    }


def _restore_runtime_registries(snapshot: dict[str, Any]) -> None:
    from bot.utils import page_flow
    from bot.utils.action_policy import ACTION_POLICIES
    from bot.utils.action_registry import ACTION_REGISTRY
    from bot.utils.extension_callbacks import EXTENSION_ACCESS_CHECK_CALLBACKS, EXTENSION_CALLBACK_HANDLERS
    from bot.utils.extension_commands import EXTENSION_COMMAND_DEFINITIONS, EXTENSION_COMMAND_HANDLERS
    from bot.utils.extension_settings import EXTENSION_SETTINGS
    from bot.utils.user_access import USER_ACCESS_GUARDS
    from bot.extensions.registry import restore_registry_state
    from bot.services.domain_events import CORE_EVENT_CONSUMERS
    from bot.worker.registry import JOB_HANDLERS
    from bot.utils.action_registry import SYSTEM_COLLECTIONS
    from bot.services.marketing_extensions import restore_marketing_extension_registries

    ACTION_REGISTRY.clear()
    ACTION_REGISTRY.update(snapshot['actions'])
    ACTION_POLICIES.clear()
    ACTION_POLICIES.update(snapshot.get('action_policies', {}))
    page_flow.PAGE_GUARDS.clear()
    page_flow.PAGE_GUARDS.update(snapshot['guards'])
    page_flow.PAGE_HOOKS.clear()
    page_flow.PAGE_HOOKS.update(snapshot['page_hooks'])
    page_flow.restore_page_flow_runtime_state(snapshot.get('page_flow_runtime', {}))
    EXTENSION_CALLBACK_HANDLERS.clear()
    EXTENSION_CALLBACK_HANDLERS.update(snapshot['callback_handlers'])
    EXTENSION_ACCESS_CHECK_CALLBACKS.clear()
    EXTENSION_ACCESS_CHECK_CALLBACKS.update(snapshot.get('access_check_callbacks', set()))
    EXTENSION_COMMAND_HANDLERS.clear()
    EXTENSION_COMMAND_HANDLERS.update(snapshot.get('command_handlers', {}))
    EXTENSION_COMMAND_DEFINITIONS.clear()
    EXTENSION_COMMAND_DEFINITIONS.update(snapshot.get('command_definitions', {}))
    USER_ACCESS_GUARDS.clear()
    USER_ACCESS_GUARDS.update(snapshot.get('user_access_guards', {}))
    EXTENSION_SETTINGS.clear()
    EXTENSION_SETTINGS.update(snapshot.get('settings', {}))
    restore_registry_state(snapshot.get('extension_v2', {}))
    CORE_EVENT_CONSUMERS.clear()
    CORE_EVENT_CONSUMERS.update(snapshot.get('event_consumers', {}))
    JOB_HANDLERS.clear()
    JOB_HANDLERS.update(snapshot.get('job_handlers', {}))
    SYSTEM_COLLECTIONS.clear()
    SYSTEM_COLLECTIONS.update(snapshot.get('system_collections', {}))
    restore_marketing_extension_registries(snapshot.get('marketing_extensions', {}))


def _registry_totals() -> dict[str, int]:
    from bot.utils import page_flow
    from bot.utils.action_policy import ACTION_POLICIES
    from bot.utils.action_registry import ACTION_REGISTRY
    from bot.utils.extension_callbacks import EXTENSION_CALLBACK_HANDLERS
    from bot.utils.extension_commands import EXTENSION_COMMAND_DEFINITIONS
    from bot.utils.extension_settings import EXTENSION_SETTINGS
    from bot.utils.user_access import USER_ACCESS_GUARDS
    from bot.extensions.registry import ADMIN_SECTIONS, registry_diagnostics
    from bot.services.domain_events import CORE_EVENT_CONSUMERS
    from bot.worker.registry import JOB_HANDLERS
    from bot.services.marketing_extensions import AUDIENCE_PREDICATES, REFERRAL_REWARD_POLICIES

    v2 = registry_diagnostics()
    return {
        'actions': len(ACTION_REGISTRY),
        'business_actions': len(v2['business_actions']),
        'business_policies': len(v2['business_policies']),
        'action_policies': len(ACTION_POLICIES),
        'guards': len(page_flow.PAGE_GUARDS),
        'page_hooks': len(page_flow.PAGE_HOOKS),
        'callback_handlers': len(EXTENSION_CALLBACK_HANDLERS),
        'command_handlers': len(EXTENSION_COMMAND_DEFINITIONS),
        'input_handlers': len(v2['input_handlers']),
        'user_access_guards': len(USER_ACCESS_GUARDS),
        'settings': sum(len(fields) for fields in EXTENSION_SETTINGS.values()),
        'event_handlers': sum(
            1 for name in CORE_EVENT_CONSUMERS if name.startswith('ext.')
        ),
        'jobs': sum(
            1 for item in JOB_HANDLERS.values() if item.owner_type == 'extension'
        ),
        'telegram_subscriptions': len(v2['telegram_subscriptions']),
        'workflow_actions': len(v2['workflow_actions']),
        'admin_sections': len(v2['admin_sections']),
        'admin_actions': sum(len(item.actions) for item in ADMIN_SECTIONS.values()),
        'admin_collections': len(v2['admin_collections']),
        'admin_forms': len(v2['admin_forms']),
        'http_routes': len(v2['http_routes']),
        'collection_providers': len(v2['collection_providers']),
        'payment_providers': len(v2['payment_providers']),
        'health_checks': len(v2['health_checks']),
        'audience_predicates': len(AUDIENCE_PREDICATES),
        'referral_reward_policies': len(REFERRAL_REWARD_POLICIES),
    }


def reset_custom_extensions_runtime() -> dict[str, dict[str, int]]:
    """Removes all currently registered custom extension runtime objects."""
    global _LAST_LOAD_RESULT

    before = _registry_totals()
    for extension_id in list(_registration.REGISTRATIONS):
        _remove_extension_runtime_registrations(extension_id)
        _registration.REGISTRATIONS.pop(extension_id, None)
    from bot.utils.page_flow import reset_page_flow_runtime_health

    reset_page_flow_runtime_health()
    for module_name in list(sys.modules):
        if module_name.startswith('_custom_extensions_'):
            sys.modules.pop(module_name, None)
    _LAST_LOAD_RESULT = CustomExtensionsLoadResult(skipped=True, reason='reset')
    after = _registry_totals()
    return {'before': before, 'after': after}


def _as_bool(value: object) -> bool:
    return str(value or '').strip().casefold() in _TRUE_VALUES


__all__ = [
    'BusinessError',
    'Sort',
    'Where',
    'CUSTOM_EXTENSIONS_DIR',
    'CUSTOM_EXTENSIONS_ENABLED_SETTING',
    'CustomExtensionsLoadResult',
    'build_callback_data',
    'emit_extension_event',
    'enqueue_extension_job',
    'get_custom_extensions_diagnostics',
    'get_extension_config',
    'get_business_api',
    'get_presentation_api',
    'get_telegram_api',
    'get_telegram_bot',
    'register_business_action',
    'register_business_policy',
    'register_price_calculator',
    'get_extension_repository',
    'get_extension_storage',
    'is_custom_extensions_enabled',
    'load_custom_extensions',
    'register_action_policy',
    'register_action_handler',
    'register_access_guard',
    'register_callback_handler',
    'register_command_handler',
    'register_input_handler',
    'register_extension_schema',
    'register_extension_settings',
    'register_admin_action',
    'register_admin_collection',
    'register_admin_selector',
    'register_admin_form',
    'register_admin_section',
    'register_collection_provider',
    'register_payment_provider',
    'register_audience_predicate',
    'register_referral_reward_policy',
    'register_event_handler',
    'register_health_check',
    'register_job_event_handler',
    'register_job_handler',
    'register_telegram_event_handler',
    'register_http_routes',
    'http_access',
    'register_workflow_action',
    'resume_workflow',
    'register_guard',
    'register_page_hook',
    'register_user_access_guard',
    'reset_custom_extensions_runtime',
    'validate_custom_extension_file',
    'validate_custom_extension_candidate',
    'validate_custom_extensions_dir',
]
