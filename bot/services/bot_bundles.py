"""Prepared-bot export/import through the existing stopped maintenance lifecycle."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile

from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission
from bot.services import update_rollback as maintenance
from bot.services.operations_backup import iter_persistent_extension_files, write_platform_archive
from bot.services.bot_bundle_archive import IMPORT_CONTRACT, unpack_bot_bundle
from database.requests import get_setting, get_user_by_id


_BUNDLE_ERRORS = frozenset({
    "bundle_requires_initial_setup", "bundle_private_chat_required", "bundle_changed",
    "bundle_download_failed", "bundle_media_download_failed", "bundle_media_upload_failed",
    "bundle_administrator_role_conflict", "bundle_extensions_incompatible", "bundle_extension_missing",
    "bundle_too_large", "bundle_schema_incompatible", "bundle_incompatible",
})


def bundle_error_code(error: Exception) -> str:
    value = str(error) if isinstance(error, ValueError) else ""
    return value if value in _BUNDLE_ERRORS else "bundle_invalid"


def bundle_error_context(code: str) -> dict:
    safe = code if code in _BUNDLE_ERRORS else "bundle_invalid"
    return {"bundle_error": True, safe: True}


def schedule_bundle_export(*, execution: ExecutionContext) -> dict:
    require_permission(execution.require_actor(), "core.system.manage")
    from bot.services.customization_maintenance import schedule_customization_maintenance

    user = get_user_by_id(execution.actor_id) or {}
    if not user.get("telegram_id"):
        raise ValueError("bundle export requires a Telegram recipient")
    return schedule_customization_maintenance(
        "bundle_export", {"execution_record": execution.to_record()}, admin_id=user["telegram_id"],
    )


def _import_authority(execution: ExecutionContext) -> dict:
    require_permission(execution.require_actor(), "core.system.manage")
    require_permission(execution.require_actor(), "core.extensions.manage")
    user = get_user_by_id(execution.actor_id) or {}
    if not user.get("telegram_id") or execution.source_metadata.get("chat_id") != user["telegram_id"]:
        raise ValueError("bundle_private_chat_required")
    if get_setting("bot_setup_completed", "0") == "1":
        raise ValueError("bundle_requires_initial_setup")
    return user


def _bundle_path(relative_path: str) -> Path:
    from bot.services.temp_files import resolve_temp_relative_path

    path = resolve_temp_relative_path(relative_path)
    if path.parent.name != "bot_bundles" or path.suffix != ".zip":
        raise ValueError("bundle_path_invalid")
    return path


def _inspect_bundle(path: Path) -> dict:
    from bot.extensions.compatibility_check import inspect_extension_compatibility

    fingerprint = maintenance._sha256_file(path)
    with unpack_bot_bundle(path) as (root, manifest):
        if not inspect_extension_compatibility(root / "custom_extensions")["ok"]:
            raise ValueError("bundle_extensions_incompatible")
        return {"fingerprint": fingerprint, "created_at": manifest.get("created_at", ""),
                "core_commit": manifest.get("core_commit", ""), "media_count": len(manifest["media"]),
                "file_count": len(manifest["files"])}


async def review_bundle_import(*, execution: ExecutionContext, artifact_path: str) -> dict:
    _import_authority(execution)
    return await asyncio.to_thread(_inspect_bundle, _bundle_path(artifact_path))


async def receive_bundle_document(bot, document, *, execution: ExecutionContext) -> str:
    """Store an explicitly supplied Telegram ZIP before preview and confirmation."""
    from bot.services.temp_files import _namespace_dir, _artifact_name, temp_relative_path

    _import_authority(execution)
    path = _namespace_dir("bot_bundles") / _artifact_name("import", ".zip")
    try:
        with path.open("xb") as output:
            await bot.download(document, destination=output, timeout=60)
        path.chmod(0o600)
        return temp_relative_path(path)
    except Exception:
        path.unlink(missing_ok=True)
        raise ValueError("bundle_download_failed") from None


def schedule_bundle_import(*, execution: ExecutionContext, artifact_path: str, fingerprint: str) -> dict:
    from bot.services.customization_maintenance import schedule_customization_maintenance

    user = _import_authority(execution)
    if maintenance._sha256_file(_bundle_path(artifact_path)) != fingerprint:
        raise ValueError("bundle_changed")
    return schedule_customization_maintenance("bundle_import", {
        "execution_record": execution.to_record(), "artifact_path": artifact_path, "fingerprint": fingerprint,
    }, admin_id=user["telegram_id"])


def _export_bundle_offline(*, execution_record: dict, backup_path: str, project_root: str) -> dict:
    """Called after the existing maintenance runner stops both writers."""
    from database.db_bot_bundles import prepare_bundle_database
    from bot.services.temp_files import _namespace_dir, temp_relative_path
    from bot.adapters.telegram.bot_bundles import run_media_transfer

    execution = ExecutionContext.from_record(execution_record)
    require_permission(execution.require_actor(), "core.system.manage")
    root = maintenance._resolve_project_root(project_root)
    output_root = _namespace_dir("bot_bundles")
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=output_root) as staging:
        database_path = Path(staging) / "gimnast.db"
        maintenance._copy_database(Path(backup_path), database_path)
        info = prepare_bundle_database(database_path)
        recipient = (get_user_by_id(execution.actor_id) or {}).get("telegram_id")
        if not recipient:
            raise ValueError("bundle_administrator_unavailable")
        media, media_entries = asyncio.run(run_media_transfer(
            "export", database_path=database_path, directory=Path(staging) / "media", project_root=root,
            recipient=recipient,
        ))
        maintenance._check_database_integrity(database_path)
        entries = list(iter_persistent_extension_files(root / "custom_extensions"))
        created_at = maintenance._isoformat_utc(maintenance._utc_now())
        manifest = {
            "format_version": 1, "kind": "prepared_bot_bundle", "project": "gimnast",
            "created_at": created_at, "core_commit": maintenance._current_commit(root), **info,
            "database": {"file": "database/gimnast.db", "sha256": maintenance._sha256_file(database_path)},
            "files": {(Path("custom_extensions") / relative).as_posix(): maintenance._sha256_file(source)
                      for source, relative in entries},
            "media": media,
            "excluded": ["config.py", ".env", "extension_secrets", "stock provider credentials", "Hub installation state"],
            "import_contract": IMPORT_CONTRACT,
        }
        manifest["files"].update({f"media/{relative.as_posix()}": maintenance._sha256_file(source)
                                  for source, relative in media_entries})
        archive_path = output_root / (Path(backup_path).parent.name + "__prepared_bot.zip")
        temporary_archive = Path(staging) / "bundle.zip"
        from web_tools.distribution import export_project
        from web_tools.paths import canonical
        project = export_project(root)
        extra_entries = []
        if project is not None:
            project_path = Path(staging) / 'web-project.json'
            project_path.write_bytes(canonical(project))
            manifest['files']['web/project.json'] = maintenance._sha256_file(project_path)
            extra_entries.append((project_path, 'web/project.json'))
        write_platform_archive(temporary_archive, database_path, entries, manifest,
                               media_entries=media_entries, extra_entries=extra_entries)
        # The importer checks the same format before publishing the artifact.
        with unpack_bot_bundle(temporary_archive):
            pass
        temporary_archive.replace(archive_path)
    return {"ok": True, "artifact_path": temp_relative_path(archive_path)}


def _import_bundle_offline(*, execution_record: dict, artifact_path: str, fingerprint: str, project_root: str) -> dict:
    """Promote one prepared installation under stopped maintenance and full rollback."""
    from bot.adapters.telegram.bot_bundles import run_media_transfer
    from bot.extensions.compatibility_check import inspect_extension_compatibility
    from bot.extensions.manifest import discover_extension_sources, sort_extension_sources
    from database.db_bot_bundles import capture_bundle_destination, prepare_bundle_import

    execution = ExecutionContext.from_record(execution_record)
    user = _import_authority(execution)
    destination = capture_bundle_destination(execution.actor_id)
    root = maintenance._resolve_project_root(project_root)
    archive = _bundle_path(artifact_path)
    if maintenance._sha256_file(archive) != fingerprint:
        raise ValueError("bundle_changed")
    with unpack_bot_bundle(archive) as (staging, manifest):
        extension_root = staging / "custom_extensions"
        if not inspect_extension_compatibility(extension_root)["ok"]:
            raise ValueError("bundle_extensions_incompatible")
        sources, failures = discover_extension_sources(extension_root)
        if failures:
            raise ValueError("bundle_extensions_incompatible")
        database_path = staging / "database" / "gimnast.db"
        installation = prepare_bundle_import(database_path, destination, fingerprint=fingerprint)
        active = [source for source in sources if installation["states"].get(source.manifest.extension_id)
                  not in {"disabled", "uninstalled"}] if installation["enabled"] else []
        active = sort_extension_sources(active)
        expected = [{"extension_id": source.manifest.extension_id, "fingerprint": source.fingerprint}
                    for source in active]
        if installation["enabled"] and any(
            status == "enabled" and key not in {item["extension_id"] for item in expected}
            for key, status in installation["states"].items()
        ):
            raise ValueError("bundle_extension_missing")
        from bot.application import python_environment
        dependencies = python_environment.application_requirements(root, [source.manifest for source in active])
        environment = python_environment.prepare_environment(root, dependencies)
        asyncio.run(run_media_transfer("import", database_path=database_path, root=staging,
                                       media=manifest["media"], recipient=user["telegram_id"]))
        maintenance._check_database_integrity(database_path)
        extensions_archive = staging / maintenance.EXTENSIONS_BACKUP_FILENAME
        metadata = maintenance._backup_custom_extensions(extension_root, extensions_archive)
        maintenance._restore_custom_extensions_atomically(extensions_archive, metadata, project_root=root)
        # The ordinary Web installer must see the imported business settings.
        # Both writers are stopped; outer maintenance restores DB/extensions/Web
        # together if validation, promotion or paired startup fails.
        maintenance._restore_database_atomically(database_path, maintenance._database_path(root))
        python_environment.activate_environment(root, environment)
        if 'web/project.json' in manifest['files']:
            from web_tools.project import ProjectStore
            from web_tools.package import strict_json
            store = ProjectStore(root)
            store.install(strict_json((staging / 'web/project.json').read_bytes()), expected_revision=store.revision(),
                          expected_publication=store.state()['published'], operation_id=fingerprint[:32], enabled=True)
    return {"ok": True, "required_extensions": expected}


async def send_bundle_document(bot, telegram_id: int, relative_path: str) -> None:
    from aiogram.types import FSInputFile
    from bot.adapters.telegram.context import build_telegram_execution_context
    from bot.services.temp_files import resolve_temp_relative_path
    from bot.utils.page_renderer import PreparedPageRender, prepare_page_render
    from bot.utils.text import send_media_or_text

    execution = build_telegram_execution_context(telegram_id=telegram_id, request_id="bundle-export")
    require_permission(execution.require_actor(), "core.system.manage")
    path = resolve_temp_relative_path(relative_path)
    if path.parent.name != "bot_bundles":
        raise ValueError("bundle artifact is outside its export namespace")
    local_only = path.stat().st_size > 50 * 1024 * 1024
    prepared = await prepare_page_render(
        bot, "admin_bot_bundle_document", execution=execution,
        context={"data": {"local_only": local_only, "artifact_path": relative_path}},
        media_policy="runtime",
        runtime_media=None if local_only else FSInputFile(path), runtime_media_type="document",
    )
    if not isinstance(prepared, PreparedPageRender) or prepared.page_key != "admin_bot_bundle_document":
        raise ValueError("bundle document page is unavailable")
    await send_media_or_text(bot, chat_id=telegram_id, text=prepared.text, media=prepared.media,
                             media_type=prepared.media_type, reply_markup=prepared.reply_markup)
