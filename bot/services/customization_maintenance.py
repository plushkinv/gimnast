"""Run customization mutations through the existing detached updater service."""
from __future__ import annotations
from localization.runtime import ui_text

from pathlib import Path
from typing import Any, Mapping

from bot.services import update_rollback as maintenance


OPERATIONS = frozenset({"candidate", "application", "enable", "disable", "uninstall", "rollback_pending", "reset", "template", "bundle_export", "bundle_import", "backup_restore"})


def schedule_customization_maintenance(
    operation: str, arguments: Mapping[str, Any], *, admin_id: int | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return a durable request identifier; the service performs and reports it."""
    if operation not in OPERATIONS:
        raise ValueError("unsupported customization maintenance operation")
    root = maintenance._resolve_project_root(project_root)
    snapshot = None
    with maintenance.update_operation_lock(root):
        if operation in {'application', 'backup_restore'}:
            for path in maintenance._pre_update_root(root).glob('*/' + maintenance.SERVICE_REQUEST_FILENAME):
                previous = maintenance._load_json(path)
                if previous.get('customization_operation') != operation or previous.get('arguments', {}).get('operation_id') != arguments.get('operation_id'):
                    continue
                if previous['arguments'] != dict(arguments):
                    raise ValueError('application operation identity reused for different input')
                return {'ok': True, 'scheduled': True, 'request_id': previous['snapshot_id'],
                        'operation': operation, 'result': previous.get('maintenance_result'), 'restart_required': False}
        maintenance.require_no_pending_service_request(root)
        maintenance.install_registered_updater_service(project_root=root)
        try:
            snapshot = maintenance.create_pre_update_snapshot(
                update_mode="customization", requested_target=maintenance._current_commit(root),
                actor=str(admin_id) if admin_id is not None else "local administrator", project_root=root,
            )
            unit = maintenance._stage_registered_service_request(
                root, snapshot.snapshot_id, operation="customization", admin_id=admin_id or 0,
                customization_operation=operation, arguments=dict(arguments), start_delay=2,
            )
            result = maintenance._run_command(["systemctl", "start", "--no-block", unit], cwd=root, timeout=30)
            if result.returncode != 0:
                raise maintenance.UpdateRollbackError("Cannot start customization maintenance service")
        except Exception:
            if snapshot is not None:
                maintenance._discard_registered_service_request(root, snapshot.snapshot_id)
                maintenance.discard_prepared_snapshot(snapshot.snapshot_id, project_root=root)
            raise
    return {"ok": True, "scheduled": True, "request_id": snapshot.snapshot_id,
            "operation": operation, "restart_required": False}


def _apply(operation: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Only the detached worker calls this, after stopping both runtime units."""
    from bot.extensions import candidates

    if operation == "candidate":
        return candidates._install_extension_candidate_offline(**arguments)
    if operation == 'application':
        from web_tools.application import activate_application
        return activate_application(**arguments)
    if operation == "backup_restore":
        from bot.services.operations_restore import restore_offline
        return restore_offline(**arguments)
    if operation == "template":
        from bot.services.bot_templates import _apply_template_offline

        return _apply_template_offline(**arguments)
    if operation == "bundle_export":
        from bot.services.bot_bundles import _export_bundle_offline

        return _export_bundle_offline(**arguments)
    if operation == "bundle_import":
        from bot.services.bot_bundles import _import_bundle_offline

        return _import_bundle_offline(**arguments)
    if operation == "reset":
        from bot.services.customization_reset import _run_customization_reset_offline
        with candidates.extension_operation_lock():
            candidates._require_no_pending_activation()
            _run_customization_reset_offline(dry_run=False, create_backup=False, **arguments)
        return {"ok": True}
    functions = {
        "enable": candidates._enable_extension_offline,
        "disable": candidates._disable_extension_offline,
        "uninstall": candidates._uninstall_extension_offline,
        "rollback_pending": candidates._rollback_extension_offline,
    }
    return functions[operation](**arguments)


def _check_applied(operation: str, applied: Mapping[str, Any]) -> None:
    from database.requests import get_extension_installation

    if operation not in {"candidate", "enable"}:
        return
    installation = get_extension_installation(str(applied["extension_id"]))
    expected = applied.get("fingerprint") or applied.get("active_fingerprint")
    statuses = {"enabled", "disabled"} if operation == "candidate" else {"enabled"}
    if (not installation or installation.get("status") not in statuses
            or (expected and installation.get("active_fingerprint") != expected)):
        raise maintenance.UpdateRollbackError("Extension startup did not accept the requested version")


def verify_customization_startup(load_result: Any, *, project_root: str | Path) -> None:
    """Each process proves its own registrations before acknowledging readiness."""
    from web_tools.application import verify_runtime
    path = maintenance._update_health_path(Path(project_root))
    health = maintenance._load_json(path) if path.is_file() else {}
    verify_runtime(project_root, refresh_environment=(health.get('status') == 'pending'
        and health.get('refresh_application_environment') is True))
    if not path.is_file():
        return
    expected_sources = health.get("required_extensions")
    if health.get("status") == "accepted" or not expected_sources:
        return
    from bot.extensions.registry import get_active_source
    from database.requests import get_extension_installation

    for expected in expected_sources:
        extension_id = str(expected["extension_id"])
        installation = get_extension_installation(extension_id) or {}
        loaded = extension_id in load_result.loaded
        if expected.get("allow_disabled") is True and installation.get("status") == "disabled" and not loaded:
            continue
        source = get_active_source(extension_id)
        if not loaded or source is None or source.fingerprint != expected["fingerprint"]:
            raise maintenance.UpdateRollbackError("This runtime did not load the requested extension version")


def perform_customization_maintenance(
    snapshot_id: str, *, project_root: str | Path, service_name: str,
) -> maintenance.UpdateExecutionResult:
    """Keep business writers stopped or behind the paired startup gate until finality."""
    from bot.extensions import candidates

    root = maintenance._resolve_project_root(project_root)
    request_path = maintenance._safe_snapshot_dir(root, snapshot_id) / maintenance.SERVICE_REQUEST_FILENAME
    with maintenance.update_operation_lock(root, wait_seconds=30):
        request = maintenance._load_json(request_path)
        operation = request.get("customization_operation")
        arguments = request.get("arguments")
        if operation not in OPERATIONS or not isinstance(arguments, dict):
            raise maintenance.UpdateRollbackError("Invalid customization maintenance request")
        admin_id = int(request.get("admin_id") or 0) or None

        def retain_rollback_point() -> None:
            if operation != "bundle_export" and request.get("maintenance_result", {}).get("success") is True:
                manifest = maintenance._load_manifest(request_path.parent)
                if manifest["update"]["status"] == "prepared":
                    maintenance.mark_snapshot_applied(snapshot_id, project_root=root)

        if request.get("maintenance_phase") == "accepted":
            saved = request["maintenance_result"]
            retain_rollback_point()
            return maintenance.UpdateExecutionResult(bool(saved["success"]), str(saved["message"]), snapshot_id,
                                                     rolled_back=not saved["success"])
        health_path = maintenance._update_health_path(root)
        health = maintenance._load_json(health_path) if health_path.is_file() else {}
        # Acceptance is a durable commit point: never restore a snapshot after
        # ordinary traffic may have resumed, even if the service died before exit.
        if health.get("snapshot_id") == snapshot_id and health.get("status") == "accepted":
            saved = request["maintenance_result"]
            request["maintenance_phase"] = "accepted"
            maintenance._atomic_write_json(request_path, request)
            retain_rollback_point()
            return maintenance.UpdateExecutionResult(bool(saved["success"]), str(saved["message"]), snapshot_id,
                                                     rolled_back=not saved["success"])

        snapshot = maintenance._load_prepared_snapshot(snapshot_id, project_root=root)
        mutating = request.get("maintenance_phase") == "mutating"
        applied: dict[str, Any] = {}

        def save_result(success: bool, message: str, *, bundle_error: str | None = None) -> maintenance.UpdateExecutionResult:
            result = maintenance.UpdateExecutionResult(success, message, snapshot_id, rolled_back=not success)
            request["maintenance_result"] = {"success": success, "message": message}
            if operation == "template" and not success:
                request["maintenance_result"]["failure_step"] = failure_step
            maintenance._atomic_write_json(request_path, request)
            maintenance._write_update_result(
                root, admin_id=admin_id, status="success" if success else "rolled_back", message=message,
                snapshot_id=snapshot_id, target_commit=snapshot.source_commit,
                operation="template" if operation == "template" else "customization",
                artifact_path=applied.get("artifact_path") if success else None,
                bundle_error=bundle_error,
            )
            return result

        def start_and_check(required_extensions: list[dict[str, Any]] | None = None) -> None:
            maintenance._prepare_update_health(root, snapshot_id=snapshot_id, target_commit=snapshot.source_commit,
                                              required_extensions=required_extensions)
            maintenance._start_runtime_services(service_name, project_root=root)
            if not maintenance._wait_for_update_health(
                service_name, project_root=root, snapshot_id=snapshot_id, target_commit=snapshot.source_commit,
            ):
                raise maintenance.UpdateRollbackError("Customization startup was not acknowledged")

        failure_step = "prepare"
        try:
            maintenance._stop_runtime_services(service_name, project_root=root)
            if mutating:
                raise maintenance.UpdateRollbackError("Interrupted customization operation requires recovery")
            if operation == 'application' and admin_id is not None:
                from bot.services.authorization import require_permission
                require_permission(admin_id, 'core.admin.access')
                require_permission(admin_id, 'core.customization.manage')
                require_permission(admin_id, 'core.extensions.manage')
            with candidates.extension_operation_lock():
                candidates._require_no_pending_activation(
                    rollback_extension_id=arguments.get("extension_id") if operation == "rollback_pending" else None,
                )
                maintenance._refresh_pre_update_snapshot(snapshot, project_root=root)
            maintenance._prepare_update_health(root, snapshot_id=snapshot_id, target_commit=snapshot.source_commit)
            request["maintenance_phase"] = "mutating"
            maintenance._atomic_write_json(request_path, request)
            mutating = True
            if operation == "template":
                arguments = {**arguments, "backup_path": str(snapshot.snapshot_dir / maintenance.DATABASE_BACKUP_FILENAME)}
            if operation == "bundle_export":
                arguments = {**arguments, "project_root": str(root),
                             "backup_path": str(snapshot.snapshot_dir / maintenance.DATABASE_BACKUP_FILENAME)}
            if operation in {"bundle_import", "backup_restore"}:
                arguments = {**arguments, "project_root": str(root)}
            if operation == 'application':
                arguments = {**arguments, 'project_root': str(root)}
            failure_step = "apply"
            applied = _apply(operation, arguments)
            if applied.get("ok") is False:
                raise maintenance.UpdateRollbackError("Customization validation or application failed")
            expected = applied.get("required_extensions")
            if operation in {"candidate", "enable"}:
                expected = [{"extension_id": applied["extension_id"],
                            "fingerprint": applied.get("fingerprint") or applied["active_fingerprint"],
                            "allow_disabled": operation == "candidate"}]
            failure_step = "startup"
            start_and_check(expected)
            _check_applied(operation, applied)
            message = (ui_text('runtime.6f33d3a23b24', p0=f"{applied['artifact_path']}")
                       if operation == "bundle_export" else
                       ui_text('runtime.ebbf92471868', p0=f'{snapshot_id}'))
            result = save_result(True, message)
        except Exception as exc:
            # Stop is strict: if either unit cannot stop, retain the admission
            # marker and do not touch the database or extension files.
            maintenance._stop_runtime_services(service_name, project_root=root)
            request["maintenance_error"] = type(exc).__name__
            maintenance._atomic_write_json(request_path, request)
            if mutating:
                with candidates.extension_operation_lock():
                    manifest = maintenance._load_manifest(snapshot.snapshot_dir)
                    saved_database = maintenance._ensure_inside(
                        snapshot.snapshot_dir / maintenance.DATABASE_BACKUP_FILENAME, snapshot.snapshot_dir,
                    )
                    if maintenance._sha256_file(saved_database) != manifest["database"]["sha256"]:
                        raise maintenance.UpdateRollbackError("Customization snapshot database checksum failed")
                    maintenance._restore_database_atomically(
                        saved_database, maintenance._database_path(root),
                    )
                    maintenance._restore_snapshot_files(snapshot.snapshot_dir, root)
            start_and_check()
            from bot.services.bot_bundles import bundle_error_code

            result = save_result(False, ui_text('runtime.0e210dd44eae', p0=f'{snapshot_id}'),
                                 bundle_error=bundle_error_code(exc) if operation in {"bundle_export", "bundle_import"} else None)
        maintenance._accept_update_health(root, snapshot_id=snapshot_id, target_commit=snapshot.source_commit)
        request["maintenance_phase"] = "accepted"
        maintenance._atomic_write_json(request_path, request)
        retain_rollback_point()
        return result
