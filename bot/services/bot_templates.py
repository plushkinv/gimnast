"""File-backed bot configurations, applied through ordinary customization operations."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any

from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission
from database.requests import get_setting, get_user_by_id, set_settings


logger = logging.getLogger(__name__)
TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates"
_ID = re.compile(r"[a-z][a-z0-9_]{0,31}")
_OPERATIONS = frozenset({
    "page.create", "page.update", "page.flow.update", "route.upsert", "setting.set",
    "form.create", "form.field.upsert", "form.revision.update", "form.publish",
    "workflow.create", "workflow.step.upsert", "workflow.revision.update", "workflow.publish",
    "schedule.create", "catalog.group.create", "catalog.product.create_with_offer", "catalog.offer.create",
})


def setup_completed() -> bool:
    return get_setting("bot_setup_completed", "0") == "1"


def template_installation_status(*, root: Path | None = None, snapshot_id: str | None = None) -> dict[str, Any] | None:
    """Read the updater's durable request, including the result retained after rollback."""
    from bot.services import update_rollback as maintenance

    root = root or TEMPLATES_DIR.parent
    if snapshot_id is not None:
        directories = [maintenance._safe_snapshot_dir(root, snapshot_id)]
    else:
        directory = maintenance._pre_update_root(root)
        directories = sorted(directory.glob("*/" + maintenance.SERVICE_REQUEST_FILENAME), reverse=True)
        directories = [path.parent for path in directories]
    for directory in directories:
        path = directory / maintenance.SERVICE_REQUEST_FILENAME
        if not path.is_file():
            continue
        try:
            request = maintenance._load_json(path)
        except maintenance.UpdateRollbackError:
            if not path.exists():
                continue
            raise
        if request.get("customization_operation") != "template":
            continue
        template_id = request["arguments"]["template_id"]
        result = request.get("maintenance_result") or {}
        state = "pending"
        if request.get("maintenance_phase") == "accepted" or request.get("status") in {"success", "failed"}:
            state = "ready" if result.get("success") else "failed"
        return {"template_id": template_id, "snapshot_id": directory.name, "state": state,
                "failure_step": result.get("failure_step", "prepare")}
    return None


def template_status_page(status: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Provide safe page data for both the interactive and restart notification paths."""
    template_id = status["template_id"]
    state = status["state"]
    data = {"is_shop": template_id == "commerce", "template_id": template_id,
            "snapshot_id": status.get("snapshot_id", "")}
    if state == "ready" and data["is_shop"]:
        from bot.services.catalog import catalog_summary
        data["first_product"] = catalog_summary()["products_current"] == 0
        data["has_products"] = not data["first_product"]
    if state == "failed":
        data["failure_" + status["failure_step"]] = True
    page = {"pending": "admin_bot_template_scheduled", "ready": "admin_bot_template_ready",
            "failed": "admin_bot_template_failed"}[state]
    return page, data


def complete_telegram_setup(*, execution) -> None:
    """Finish base setup without selecting or installing a product template."""
    require_permission(execution.require_actor(), 'core.admin.access')
    require_permission(execution.require_actor(), 'core.customization.manage')
    progress = template_installation_status()
    if progress and progress["state"] == "pending":
        raise ValueError("template_installation_pending")
    set_settings({'bot_setup_completed': '1'})


def load_template(template_id: str, *, language: str | None = None, directory: Path | None = None) -> dict[str, Any]:
    if not isinstance(template_id, str) or not _ID.fullmatch(template_id):
        raise ValueError("invalid bot template id")
    directory = TEMPLATES_DIR if directory is None else directory
    path = directory / f"{template_id}.json"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 96 * 1024 * 1024:
        raise ValueError("bot template is missing or exceeds its size limit")
    raw = path.read_bytes()
    package = json.loads(raw)
    from localization import text
    from database.requests import get_installation_locale
    language = language or get_installation_locale()
    def localize(value):
        if isinstance(value, dict):
            if set(value) == {'$text'}:
                return text(value['$text'], language, namespace='templates')
            return {key: localize(item) for key, item in value.items()}
        return [localize(item) for item in value] if isinstance(value, list) else value
    package = localize(package)
    raw += json.dumps(package, ensure_ascii=False, sort_keys=True).encode()
    fields = {"schema_version", "id", "version", "title", "description", "changes", "operations", "required_extensions", "web"}
    if not isinstance(package, dict) or set(package) - fields:
        raise ValueError("invalid bot template object")
    if package.get("schema_version") != 1 or package.get("id") != template_id:
        raise ValueError("unsupported bot template schema or identity")
    for field, limit in (("version", 64), ("title", 120), ("description", 1200)):
        value = package.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"invalid bot template {field}")
    changes = package.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 20 or any(
        not isinstance(item, str) or not item.strip() or len(item) > 240 for item in changes
    ):
        raise ValueError("template must describe its configuration changes")
    operations = package.get("operations")
    if not isinstance(operations, list) or not 1 <= len(operations) <= 500:
        raise ValueError("template requires a bounded list of operations")
    aliases: set[str] = set()
    for operation in operations:
        if not isinstance(operation, dict) or operation.get("operation") not in _OPERATIONS:
            raise ValueError("unsupported template operation")
        alias = operation.get("as")
        if alias is not None:
            if not isinstance(alias, str) or not _ID.fullmatch(alias) or alias in aliases:
                raise ValueError("invalid or repeated operation alias")
            aliases.add(alias)
        if operation["operation"] == "setting.set":
            from bot.services.yadreno_admin_customization_tools import CUSTOM_SETTING_KEYS

            if operation.get("key") not in CUSTOM_SETTING_KEYS:
                raise ValueError("template setting is not customizable")
    dependencies = package.setdefault("required_extensions", [])
    if not isinstance(dependencies, list) or len(dependencies) > 50 or any(
        not isinstance(item, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", item) for item in dependencies
    ):
        raise ValueError("invalid template extension dependencies")
    if 'web' in package:
        from web_tools.distribution import blank_package, commerce_package, unpack
        from web_tools.paths import canonical
        if package['web'] == {'builtin': 'blank'}:
            package['web'] = blank_package(directory.parent)
        elif package['web'] == {'builtin': 'commerce'}:
            package['web'] = commerce_package(directory.parent)
        unpack(package['web'])
        raw += canonical(package['web'])
    package["fingerprint"] = hashlib.sha256(raw).hexdigest()
    return package


def list_templates() -> list[dict[str, Any]]:
    items = []
    for path in sorted(TEMPLATES_DIR.glob("*.json")):
        try:
            items.append(load_template(path.stem))
        except (ValueError, OSError, UnicodeError):
            logger.warning("Ignoring invalid bot template: %s", path.name)
    return items


def missing_template_extensions(package: dict[str, Any]) -> list[str]:
    from database.requests import get_extension_installation

    missing = []
    for extension_id in package["required_extensions"]:
        installation = get_extension_installation(extension_id)
        if get_setting("custom_extensions_enabled", "0") != "1" or not installation or installation["status"] != "enabled":
            missing.append(extension_id)
    return missing


def _receipt(request_id: str, fingerprint: str) -> dict[str, Any] | None:
    if not isinstance(request_id, str) or re.fullmatch(r"[a-f0-9]{32}", request_id) is None:
        raise ValueError("invalid template application request")
    saved = get_setting(f"bot_template_request.{request_id}")
    if saved is None:
        return None
    result = json.loads(saved)
    if result["fingerprint"] != fingerprint:
        raise ValueError("template application request was reused for different content")
    return result


def schedule_template_application(
    template_id: str, *, fingerprint: str, request_id: str, execution: ExecutionContext,
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.admin.access")
    previous = _receipt(request_id, fingerprint)
    if previous is not None:
        return previous
    package = load_template(template_id)
    if package["fingerprint"] != fingerprint or missing_template_extensions(package):
        raise ValueError("template changed or requires installed enabled extensions")
    from bot.services.customization_maintenance import schedule_customization_maintenance

    account = get_user_by_id(execution.actor_id) or {}
    return schedule_customization_maintenance("template", {
        "template_id": template_id, "fingerprint": fingerprint,
        "request_id": request_id, "execution_record": execution.to_record(),
    }, admin_id=account.get("telegram_id"))


def _resolve_references(value: Any, results: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if set(value) == {"$ref"}:
            path = value["$ref"]
            if not isinstance(path, str):
                raise ValueError("template reference must be a path")
            parts = path.split(".")
            current = results[parts[0]]
            for part in parts[1:]:
                current = current[int(part)] if isinstance(current, list) else current[part]
            return json.loads(json.dumps(current))
        return {key: _resolve_references(item, results) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_references(item, results) for item in value]
    return value


def _apply_template_offline(
    template_id: str, *, fingerprint: str, request_id: str, execution_record: dict[str, Any],
    backup_path: str | None = None,
) -> dict[str, Any]:
    """Called only by maintenance while both runtimes are stopped and snapshotted."""
    from bot.services.yadreno_admin_customization_tools import apply_customization, customization_maintenance_backup

    execution = ExecutionContext.from_record(execution_record)
    require_permission(execution.require_actor(), "core.admin.access")
    previous = _receipt(request_id, fingerprint)
    if previous is not None:
        return previous
    package = load_template(template_id)
    if package["fingerprint"] != fingerprint or missing_template_extensions(package):
        raise ValueError("template changed or extension dependencies are unavailable")
    if package["required_extensions"]:
        from bot.utils.custom_extensions import load_custom_extensions

        loaded = load_custom_extensions()
        if not set(package["required_extensions"]).issubset(loaded.loaded):
            raise ValueError("required template extensions failed to load")
    results: dict[str, Any] = {}
    web_store = None
    if 'web' in package:
        from web_tools.project import ProjectStore
        web_store = ProjectStore(TEMPLATES_DIR.parent)
        web_before = web_store.revision(), web_store.state()['published']
    with customization_maintenance_backup(backup_path):
        for operation in package["operations"]:
            arguments = _resolve_references({key: value for key, value in operation.items() if key != "as"}, results)
            result = json.loads(apply_customization(arguments, execution=execution))
            if result.get("ok") is not True:
                raise ValueError(f"template operation failed: {operation['operation']}")
            if "as" in operation:
                results[operation["as"]] = result["state"]
        if web_store is not None:
            web_store.install(package['web'], expected_revision=web_before[0], expected_publication=web_before[1],
                              operation_id=request_id, enabled=True)
    receipt = {"ok": True, "template_id": template_id, "version": package["version"],
               "fingerprint": fingerprint, "request_id": request_id}
    encoded = json.dumps(receipt, ensure_ascii=False)
    set_settings({"bot_setup_completed": "1", "bot_template_selection": encoded,
                  f"bot_template_request.{request_id}": encoded})
    return receipt
