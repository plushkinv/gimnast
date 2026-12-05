"""Private on-demand installation inspection for authenticated Yadreno Admin."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from bot.extensions.manifest import (
    CORE_EXTENSION_API_VERSION,
    ExtensionManifest,
    ExtensionSource,
    discover_extension_sources,
    version_satisfies,
)
from bot.services.installation_build import (
    BASE_COMMIT_SETTING as _BASE_COMMIT_SETTING,
    BASE_RELEASE_SETTING as _BASE_RELEASE_SETTING,
    INSTALLATION_MODE_SETTING as _BUILD_MODE_SETTING,
    LAST_VALIDATION_AT_SETTING as _LAST_VALIDATION_AT_SETTING,
    LAST_VALIDATION_STATUS_SETTING as _LAST_VALIDATION_STATUS_SETTING,
    get_installation_build_status,
    record_installation_validation,
)
from bot.version import BOT_RELEASE, parse_bot_release
from database.requests import (
    get_extension_persistence_inspection,
    get_installation_database_health,
    get_setting,
    has_installation_settings,
    installation_inspection_database,
    is_yadreno_admin_core_changes_enabled,
    list_custom_page_inspection,
    list_custom_route_inspection,
    list_extension_installations,
    list_extension_table_inspection,
    list_form_definition_inspection,
    list_workflow_definition_inspection,
)


INSTALLATION_INSPECTION_CONTRACT_VERSION = 1
INSTALLATION_INSPECTION_SCOPES = frozenset(
    {
        "summary",
        "git",
        "extensions",
        "extension",
        "pages",
        "forms",
        "workflows",
        "diagnostics",
    }
)
EXTENSION_INSPECTION_SECTIONS = frozenset(
    {
        "overview",
        "files",
        "registrations",
        "tables",
        "forms",
        "workflows",
        "dependencies",
        "settings",
        "validation",
    }
)
MAX_INSPECTION_LIMIT = 50
MAX_INSPECTION_RESULT_BYTES = 131_072
MAX_GIT_STATUS_ITEMS = 10_000
PROJECT_ROOT = Path(__file__).resolve().parents[2]
_EXTENSION_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")

def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bounded_int(value: Any, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise TypeError(f"{field} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{field} must be an integer") from exc
    if not minimum <= result <= maximum:
        raise ValueError(f"{field} is outside its supported range")
    return result


def _normalize_request(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("installation inspection arguments must be an object")
    allowed = {
        "scope",
        "cursor",
        "limit",
        "key",
        "section",
        "kind",
        "owner_type",
        "owner_id",
    }
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"unsupported installation inspection fields: {sorted(unknown)}")
    scope = str(value.get("scope") or "summary").strip().casefold()
    if scope not in INSTALLATION_INSPECTION_SCOPES:
        raise ValueError("installation inspection scope is unsupported")
    request = {
        "scope": scope,
        "cursor": _bounded_int(
            value.get("cursor", 0), "cursor", minimum=0, maximum=2_147_483_647
        ),
        "limit": _bounded_int(
            value.get("limit", 20),
            "limit",
            minimum=1,
            maximum=MAX_INSPECTION_LIMIT,
        ),
    }
    if value.get("key") is not None:
        key = str(value["key"]).strip().casefold()
        if not _EXTENSION_ID_RE.fullmatch(key):
            raise ValueError("extension inspection key is invalid")
        request["key"] = key
    if value.get("section") is not None:
        request["section"] = str(value["section"]).strip().casefold()
    if value.get("kind") is not None:
        request["kind"] = str(value["kind"]).strip().casefold()
    if value.get("owner_type") is not None:
        owner_type = str(value["owner_type"]).strip().casefold()
        if owner_type not in {"all", "core", "extension"}:
            raise ValueError("owner_type is invalid")
        request["owner_type"] = owner_type
    if value.get("owner_id") is not None:
        owner_id = str(value["owner_id"]).strip().casefold()
        if not _EXTENSION_ID_RE.fullmatch(owner_id):
            raise ValueError("owner_id is invalid")
        request["owner_id"] = owner_id
        request.setdefault("owner_type", "extension")
    _validate_scope_fields(request)
    return request


def _validate_scope_fields(request: Mapping[str, Any]) -> None:
    scope = str(request["scope"])
    fields = set(request) - {"scope", "cursor", "limit"}
    allowed_by_scope = {
        "summary": set(),
        "git": {"kind"},
        "extensions": set(),
        "extension": {"key", "section"},
        "pages": {"kind"},
        "forms": {"owner_type", "owner_id"},
        "workflows": {"owner_type", "owner_id"},
        "diagnostics": set(),
    }
    unknown = fields - allowed_by_scope[scope]
    if unknown:
        raise ValueError(f"fields are not supported for {scope}: {sorted(unknown)}")
    if scope == "extension":
        if "key" not in request:
            raise ValueError("extension scope requires key")
        section = str(request.get("section") or "overview")
        if section not in EXTENSION_INSPECTION_SECTIONS:
            raise ValueError("extension inspection section is unsupported")
    if scope == "git" and str(request.get("kind") or "changes") not in {
        "changes",
        "commits",
    }:
        raise ValueError("git inspection kind is unsupported")
    if scope == "pages" and str(request.get("kind") or "pages") not in {
        "pages",
        "routes",
    }:
        raise ValueError("page inspection kind is unsupported")
    if "owner_id" in request and request.get("owner_type", "extension") != "extension":
        raise ValueError("owner_id requires owner_type=extension")


def _page(
    scope: str,
    items: Sequence[Mapping[str, Any]],
    *,
    cursor: int,
    total: int,
    **extra: Any,
) -> dict[str, Any]:
    next_cursor = cursor + len(items)
    return {
        "ok": True,
        "contract_version": INSTALLATION_INSPECTION_CONTRACT_VERSION,
        "scope": scope,
        "items": [dict(item) for item in items],
        "cursor": cursor,
        "next_cursor": next_cursor if next_cursor < total else None,
        "total": int(total),
        **extra,
    }


def _git_result(
    project_root: Path, args: Sequence[str], *, timeout: int = 10
) -> tuple[int, str]:
    git = shutil.which("git")
    if not git:
        return 127, ""
    environment = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        environment.pop(key, None)
    try:
        completed = subprocess.run(
            [git, *args],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 126, ""
    return completed.returncode, completed.stdout.rstrip("\r\n")


def _git_value(project_root: Path, args: Sequence[str]) -> str | None:
    code, output = _git_result(project_root, args)
    normalized = output.strip()
    return normalized if code == 0 and normalized else None


def _commit_release(project_root: Path, commit: str | None) -> str:
    if not commit:
        return "unknown"
    subject = _git_value(project_root, ["show", "-s", "--format=%s", commit]) or ""
    return parse_bot_release(subject) or "unknown"


def _git_snapshot(project_root: Path) -> dict[str, Any]:
    settings_available = has_installation_settings()

    def stored_setting(key: str) -> str:
        return str(get_setting(key, "") or "") if settings_available else ""

    resolved_root = project_root.resolve()
    head = _git_value(resolved_root, ["rev-parse", "--verify", "HEAD"])
    branch = _git_value(resolved_root, ["branch", "--show-current"]) or "detached"
    subject = _git_value(resolved_root, ["show", "-s", "--format=%s", "HEAD"]) or ""
    code, status_output = _git_result(
        resolved_root,
        ["status", "--porcelain=v1", "--untracked-files=normal"],
    )
    status_items: list[dict[str, str]] = []
    status_truncated = False
    if code == 0 and status_output:
        lines = status_output.splitlines()
        status_truncated = len(lines) > MAX_GIT_STATUS_ITEMS
        for line in lines[:MAX_GIT_STATUS_ITEMS]:
            if len(line) < 3:
                continue
            status_items.append(
                {
                    "status": line[:2],
                    "path": line[3:][:512],
                }
            )
    tracked_dirty = any(item["status"] != "??" for item in status_items)
    untracked_count = sum(item["status"] == "??" for item in status_items)

    upstream = _git_value(
        resolved_root,
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
    )
    upstream_commit = (
        _git_value(resolved_root, ["rev-parse", "--verify", upstream])
        if upstream
        else None
    )
    stored_base = stored_setting(_BASE_COMMIT_SETTING).strip().casefold()
    base_commit = stored_base if re.fullmatch(r"[0-9a-f]{40,64}", stored_base) else None
    base_source = "stored" if base_commit else "upstream" if upstream_commit else "current_head"
    if base_commit is None:
        base_commit = upstream_commit or head

    user_commit_count = 0
    user_commit_count_known = bool(base_commit and head)
    if base_commit and head and base_commit != head:
        ancestor_code, _ = _git_result(
            resolved_root,
            ["merge-base", "--is-ancestor", base_commit, head],
        )
        if ancestor_code == 0:
            count_text = _git_value(
                resolved_root,
                ["rev-list", "--count", f"{base_commit}..{head}"],
            )
            if count_text and count_text.isdigit():
                user_commit_count = int(count_text)
            else:
                user_commit_count_known = False
        else:
            user_commit_count_known = False
    stored_mode = stored_setting(_BUILD_MODE_SETTING).strip().casefold()
    if stored_mode not in {"", "standard", "individual"}:
        stored_mode = "individual"
    dirty = bool(status_items) or status_truncated or code != 0
    mode = (
        "individual"
        if stored_mode == "individual" or dirty or (base_commit and head and base_commit != head)
        else "standard"
    )
    stored_release = stored_setting(_BASE_RELEASE_SETTING).strip()
    current_release = parse_bot_release(subject) or BOT_RELEASE or "unknown"
    compact_status = get_installation_build_status(resolved_root) if settings_available else {}
    return {
        "available": bool(head and code == 0),
        "project_root": ".",
        "branch": branch,
        "head": head,
        "short_head": head[:12] if head else None,
        "subject": subject[:240],
        "release": current_release,
        "worktree_dirty": dirty,
        "tracked_dirty": tracked_dirty,
        "change_count": len(status_items),
        "change_count_truncated": status_truncated,
        "untracked_count": untracked_count,
        "changes": status_items,
        "upstream": upstream,
        "upstream_commit": upstream_commit,
        "base_commit": base_commit,
        "base_release": stored_release or _commit_release(resolved_root, base_commit),
        "base_source": base_source,
        "user_commit_count": user_commit_count,
        "user_commit_count_known": user_commit_count_known,
        "installation_mode": mode,
        "stored_installation_mode": stored_mode or None,
        "core_changes_allowed": settings_available and bool(is_yadreno_admin_core_changes_enabled()),
        "rollback_ready": bool(compact_status.get("rollback_ready")),
        "last_validation": {
            "status": stored_setting(_LAST_VALIDATION_STATUS_SETTING) or None,
            "at": stored_setting(_LAST_VALIDATION_AT_SETTING) or None,
        },
    }


def _git_commits_page(
    snapshot: Mapping[str, Any], project_root: Path, cursor: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    base = snapshot.get("base_commit")
    head = snapshot.get("head")
    if not base or not head or base == head or not snapshot.get("user_commit_count_known"):
        return [], 0
    total = int(snapshot.get("user_commit_count") or 0)
    code, output = _git_result(
        project_root,
        [
            "log",
            f"{base}..{head}",
            "--format=%H%x09%s",
            f"--skip={cursor}",
            f"--max-count={limit}",
        ],
    )
    if code != 0:
        return [], 0
    items: list[dict[str, Any]] = []
    for line in output.splitlines():
        commit, separator, subject = line.partition("\t")
        if separator and re.fullmatch(r"[0-9a-f]{40,64}", commit):
            items.append({"commit": commit, "subject": subject[:240]})
    return items, total


def _runtime_extension_snapshot() -> dict[str, Any]:
    """Collect current runtime state without publishing settings or operation bodies."""
    from bot.utils.custom_extensions import get_custom_extensions_diagnostics

    diagnostics = get_custom_extensions_diagnostics()
    platform = diagnostics.get("platform_v2") or {}
    return {
        "configured_enabled": bool(diagnostics.get("configured_enabled")),
        "runtime_loader_enabled": bool(diagnostics.get("runtime_loader_enabled")),
        "restart_required": bool(diagnostics.get("restart_required")),
        "directory_status": str(diagnostics.get("directory_status") or "unknown")[:64],
        "last_load": dict(diagnostics.get("last_load") or {}),
        "registrations": {
            str(extension_id): {
                str(kind): [str(name) for name in names]
                for kind, names in dict(registrations).items()
            }
            for extension_id, registrations in dict(
                diagnostics.get("registrations") or {}
            ).items()
        },
        "runtime_sources": {
            str(extension_id): {
                "kind": value.get("kind"),
                "path": value.get("path"),
                "fingerprint": value.get("fingerprint"),
            }
            for extension_id, value in dict(platform.get("sources") or {}).items()
        },
    }


def _extension_context(extension_dir: Path) -> dict[str, Any]:
    sources, failures = discover_extension_sources(extension_dir)
    installations = {
        str(item["extension_id"]): item for item in list_extension_installations()
    }
    runtime = _runtime_extension_snapshot()
    return {
        "sources": {item.manifest.extension_id: item for item in sources},
        "failures": dict(failures),
        "installations": installations,
        "runtime": runtime,
    }


def _manifest_from_context(
    extension_id: str, context: Mapping[str, Any]
) -> ExtensionManifest | None:
    source = context["sources"].get(extension_id)
    return source.manifest if source is not None else None


def _installation_safe(value: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    fields = (
        "extension_id",
        "display_name",
        "version",
        "source_kind",
        "entry_point",
        "status",
        "active_fingerprint",
        "candidate_fingerprint",
        "schema_version",
        "health_status",
        "last_error_code",
        "restart_required",
        "activated_at",
        "last_loaded_at",
        "updated_at",
    )
    return {field: value.get(field) for field in fields}


def _current_discovery(source: ExtensionSource | None) -> dict[str, Any]:
    """Report manifest/file discovery without implying Python validation."""
    return {
        "ok": source is not None,
        "status": "source_discovered" if source else "source_unavailable",
        "fingerprint": source.fingerprint if source else None,
        "python_checked": False,
    }


def _dependency_items(
    extension_id: str, manifest: ExtensionManifest, context: Mapping[str, Any]
) -> list[dict[str, Any]]:
    installed_versions = {
        key: source.manifest.version for key, source in context["sources"].items()
    }
    for key, installation in context["installations"].items():
        installed_versions.setdefault(key, str(installation.get("version") or ""))
    items: list[dict[str, Any]] = []
    for dependency in manifest.dependencies:
        installed = installed_versions.get(dependency.extension_id)
        compatible = bool(
            installed and version_satisfies(installed, dependency.version)
        )
        items.append(
            {
                "direction": "requires",
                "extension_id": dependency.extension_id,
                "version_constraint": dependency.version,
                "optional": bool(dependency.optional),
                "installed_version": installed,
                "compatible": compatible or (dependency.optional and installed is None),
            }
        )
    for other_id, other_source in sorted(context["sources"].items()):
        if other_id == extension_id:
            continue
        for dependency in other_source.manifest.dependencies:
            if dependency.extension_id == extension_id:
                items.append(
                    {
                        "direction": "required_by",
                        "extension_id": other_id,
                        "version_constraint": dependency.version,
                        "optional": bool(dependency.optional),
                        "installed_version": other_source.manifest.version,
                        "compatible": version_satisfies(
                            manifest.version, dependency.version
                        ),
                    }
                )
    return items


def _registration_items(
    extension_id: str, context: Mapping[str, Any]
) -> list[dict[str, str]]:
    registrations = context["runtime"]["registrations"].get(extension_id, {})
    return [
        {"kind": kind, "name": name}
        for kind, names in sorted(registrations.items())
        for name in sorted(names)
    ]


def _settings_items(
    manifest: ExtensionManifest | None, persistence: Mapping[str, Any]
) -> list[dict[str, Any]]:
    configured_settings = set(persistence.get("configured_setting_names") or ())
    configured_secrets = set(persistence.get("configured_secret_names") or ())
    declared_types = {
        str(item.get("key")): str(item.get("type") or "text")
        for item in (manifest.settings if manifest else ())
        if item.get("key")
    }
    secret_names = set(manifest.secrets if manifest else ()) | {
        key for key, kind in declared_types.items() if kind == "secret"
    }
    setting_names = (set(declared_types) | configured_settings) - secret_names
    items = [
        {
            "kind": "setting",
            "name": name,
            "type": declared_types.get(name, "unknown"),
            "declared": name in declared_types if manifest else None,
            "configured": name in configured_settings,
        }
        for name in sorted(setting_names)
    ]
    items.extend(
        {
            "kind": "secret",
            "name": name,
            "declared": name in secret_names if manifest else None,
            "configured": name in configured_secrets,
            "masked": name in configured_secrets,
        }
        for name in sorted(secret_names | configured_secrets)
    )
    return items


def _extension_overview(
    extension_id: str, context: Mapping[str, Any], generated_at: str
) -> dict[str, Any]:
    source: ExtensionSource | None = context["sources"].get(extension_id)
    installation = context["installations"].get(extension_id)
    manifest = source.manifest if source is not None else None
    if source is None and installation is None:
        raise KeyError("extension is not present in current source or installation state")
    persistence = get_extension_persistence_inspection(extension_id)
    registrations = _registration_items(extension_id, context)
    _, form_total = list_form_definition_inspection(
        owner_type="extension", owner_id=extension_id, limit=1
    )
    _, workflow_total = list_workflow_definition_inspection(
        owner_type="extension", owner_id=extension_id, limit=1
    )
    runtime_source = context["runtime"]["runtime_sources"].get(extension_id)
    current_fingerprint = source.fingerprint if source else None
    installed_fingerprint = (
        str(installation.get("active_fingerprint") or "") or None
        if installation
        else None
    )
    runtime_fingerprint = (
        str(runtime_source.get("fingerprint") or "") or None
        if runtime_source
        else None
    )
    return {
        "extension_id": extension_id,
        "display_name": (
            manifest.display_name
            if manifest
            else str(installation.get("display_name") or extension_id)
        ),
        "version": (
            manifest.version if manifest else str(installation.get("version") or "")
        ),
        "source_kind": (
            source.kind if source else str(installation.get("source_kind") or "missing")
        ),
        "source_present": source is not None,
        "loaded": runtime_source is not None,
        "current_fingerprint": current_fingerprint,
        "installed_fingerprint": installed_fingerprint,
        "runtime_fingerprint": runtime_fingerprint,
        "fingerprint_changed": bool(
            current_fingerprint
            and (
                (installed_fingerprint and installed_fingerprint != current_fingerprint)
                or (runtime_fingerprint and runtime_fingerprint != current_fingerprint)
            )
        ),
        "file_count": len(source.files) if source else 0,
        "core_api": manifest.core_api if manifest else None,
        "core_api_version": CORE_EXTENSION_API_VERSION,
        "core_api_compatible": bool(
            manifest
            and version_satisfies(CORE_EXTENSION_API_VERSION, manifest.core_api)
        ),
        "capabilities": sorted(manifest.capabilities) if manifest else [],
        "dependency_count": len(manifest.dependencies) if manifest else 0,
        "registration_counts": {
            kind: sum(1 for item in registrations if item["kind"] == kind)
            for kind in sorted({item["kind"] for item in registrations})
        },
        "schema_version": int(persistence["schema_version"]),
        "table_count": int(persistence["table_count"]),
        "form_count": form_total,
        "workflow_count": workflow_total,
        "setting_count": len(manifest.settings) if manifest else 0,
        "secret_count": len(manifest.secrets) if manifest else 0,
        "installation": _installation_safe(installation),
        "validation": {
            "current_discovery": _current_discovery(source),
            "last_lifecycle": {
                "status": installation.get("status") if installation else None,
                "health_status": installation.get("health_status") if installation else None,
                "error_code": installation.get("last_error_code") if installation else None,
                "validated_or_loaded_at": (
                    installation.get("last_loaded_at")
                    or installation.get("updated_at")
                    if installation
                    else None
                ),
            },
            "observed_at": generated_at,
        },
        "available_sections": sorted(EXTENSION_INSPECTION_SECTIONS),
    }


def _extension_list(context: Mapping[str, Any], generated_at: str) -> list[dict[str, Any]]:
    ids = sorted(set(context["sources"]) | set(context["installations"]))
    items = []
    for extension_id in ids:
        overview = _extension_overview(extension_id, context, generated_at)
        items.append(
            {
                key: overview[key]
                for key in (
                    "extension_id",
                    "display_name",
                    "version",
                    "source_kind",
                    "source_present",
                    "loaded",
                    "current_fingerprint",
                    "installed_fingerprint",
                    "runtime_fingerprint",
                    "fingerprint_changed",
                    "core_api",
                    "core_api_compatible",
                )
            }
        )
    items.extend(
        {
            "extension_id": None,
            "source_name": str(name)[:256],
            "source_present": True,
            "loaded": False,
            "status": "invalid_source",
        }
        for name in sorted(context["failures"])
    )
    return items


def _inspect_extension(
    request: Mapping[str, Any], context: Mapping[str, Any], generated_at: str
) -> dict[str, Any]:
    extension_id = str(request["key"])
    section = str(request.get("section") or "overview")
    cursor = int(request["cursor"])
    limit = int(request["limit"])
    overview = _extension_overview(extension_id, context, generated_at)
    if section == "overview":
        if cursor:
            raise ValueError("extension overview cursor must be zero")
        return {
            "ok": True,
            "contract_version": INSTALLATION_INSPECTION_CONTRACT_VERSION,
            "scope": "extension",
            "section": section,
            "item": overview,
        }
    source: ExtensionSource | None = context["sources"].get(extension_id)
    manifest = source.manifest if source else None
    if manifest is None and section in {"files", "dependencies"}:
        raise KeyError("current extension source is unavailable")
    if section == "files":
        items = [{"path": path} for path in source.files]
        total = len(items)
        items = items[cursor : cursor + limit]
    elif section == "registrations":
        all_items = _registration_items(extension_id, context)
        total = len(all_items)
        items = all_items[cursor : cursor + limit]
    elif section == "tables":
        items, total = list_extension_table_inspection(
            extension_id, offset=cursor, limit=limit
        )
    elif section == "forms":
        items, total = list_form_definition_inspection(
            owner_type="extension",
            owner_id=extension_id,
            offset=cursor,
            limit=limit,
        )
    elif section == "workflows":
        items, total = list_workflow_definition_inspection(
            owner_type="extension",
            owner_id=extension_id,
            offset=cursor,
            limit=limit,
        )
    elif section == "dependencies":
        all_items = _dependency_items(extension_id, manifest, context)
        total = len(all_items)
        items = all_items[cursor : cursor + limit]
    elif section == "settings":
        persistence = get_extension_persistence_inspection(extension_id)
        all_items = _settings_items(manifest, persistence)
        total = len(all_items)
        items = all_items[cursor : cursor + limit]
    else:
        if cursor:
            raise ValueError("extension validation cursor must be zero")
        return {
            "ok": True,
            "contract_version": INSTALLATION_INSPECTION_CONTRACT_VERSION,
            "scope": "extension",
            "section": section,
            "extension_id": extension_id,
            "validation": overview["validation"],
            "source_present": source is not None,
        }
    return _page(
        "extension",
        items,
        cursor=cursor,
        total=total,
        section=section,
        extension_id=extension_id,
        source_present=source is not None,
        declaration_available=manifest is not None,
    )


def _owner_filter(request: Mapping[str, Any]) -> tuple[str | None, str | None]:
    owner_type = str(request.get("owner_type") or "all")
    return (
        None if owner_type == "all" else owner_type,
        str(request["owner_id"]) if request.get("owner_id") else None,
    )


@installation_inspection_database()
def _assemble_installation_snapshot(
    arguments: Mapping[str, Any],
    *,
    project_root: str | Path | None = None,
    extension_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Assemble one current-state snapshot without persisting or caching it."""
    request = _normalize_request(arguments)
    root = Path(project_root) if project_root is not None else PROJECT_ROOT
    if extension_dir is None:
        from bot.utils.custom_extensions import CUSTOM_EXTENSIONS_DIR

        extensions_root = CUSTOM_EXTENSIONS_DIR
    else:
        extensions_root = Path(extension_dir)
    generated_at = _utc_now()
    scope = str(request["scope"])
    cursor = int(request["cursor"])
    limit = int(request["limit"])

    if scope == "summary":
        from database.requests import get_language_inventory
        if cursor:
            raise ValueError("summary cursor must be zero")
        git = _git_snapshot(root)
        extension_context = _extension_context(extensions_root)
        _, page_total = list_custom_page_inspection(limit=1)
        _, route_total = list_custom_route_inspection(limit=1)
        _, form_total = list_form_definition_inspection(limit=1)
        _, workflow_total = list_workflow_definition_inspection(limit=1)
        return {
            "ok": True,
            "contract_version": INSTALLATION_INSPECTION_CONTRACT_VERSION,
            "scope": scope,
            "generated_at": generated_at,
            "release": git["release"],
            "commit": git["head"],
            "database": get_installation_database_health(),
            "localization": get_language_inventory(),
            "installation": {
                "mode": git["installation_mode"],
                "base_release": git["base_release"],
                "base_commit": git["base_commit"],
                "core_changes_allowed": git["core_changes_allowed"],
                "worktree_dirty": git["worktree_dirty"],
                "user_commit_count": git["user_commit_count"],
                "user_commit_count_known": git["user_commit_count_known"],
            },
            "counts": {
                "extensions": len(extension_context["sources"]),
                "invalid_extension_sources": len(extension_context["failures"]),
                "custom_pages": page_total,
                "custom_routes": route_total,
                "forms": form_total,
                "workflows": workflow_total,
            },
            "privacy": {
                "request_scoped": True,
                "snapshot_persisted": False,
                "local_task_history": False,
                "secrets_included": False,
                "personal_data_included": False,
            },
            "available_scopes": sorted(INSTALLATION_INSPECTION_SCOPES),
        }

    if scope == "git":
        snapshot = _git_snapshot(root)
        kind = str(request.get("kind") or "changes")
        if kind == "changes":
            all_items = list(snapshot.pop("changes"))
            total = len(all_items)
            items = all_items[cursor : cursor + limit]
        else:
            snapshot.pop("changes", None)
            items, total = _git_commits_page(snapshot, root, cursor, limit)
        return _page(
            scope,
            items,
            cursor=cursor,
            total=total,
            kind=kind,
            generated_at=generated_at,
            git=snapshot,
        )

    if scope in {"extensions", "extension", "diagnostics"}:
        context = _extension_context(extensions_root)
        if scope == "extensions":
            all_items = _extension_list(context, generated_at)
            total = len(all_items)
            return _page(
                scope,
                all_items[cursor : cursor + limit],
                cursor=cursor,
                total=total,
                generated_at=generated_at,
            )
        if scope == "extension":
            result = _inspect_extension(request, context, generated_at)
            result["generated_at"] = generated_at
            return result
        if cursor:
            raise ValueError("diagnostics cursor must be zero")
        runtime = context["runtime"]
        last_load = runtime["last_load"]
        installation_states: dict[str, int] = {}
        health_states: dict[str, int] = {}
        for item in context["installations"].values():
            state = str(item.get("status") or "unknown")
            health = str(item.get("health_status") or "unknown")
            installation_states[state] = installation_states.get(state, 0) + 1
            health_states[health] = health_states.get(health, 0) + 1
        return {
            "ok": True,
            "contract_version": INSTALLATION_INSPECTION_CONTRACT_VERSION,
            "scope": scope,
            "generated_at": generated_at,
            "database": get_installation_database_health(),
            "extensions": {
                "configured_enabled": runtime["configured_enabled"],
                "runtime_loader_enabled": runtime["runtime_loader_enabled"],
                "restart_required": runtime["restart_required"],
                "directory_status": runtime["directory_status"],
                "current_source_count": len(context["sources"]),
                "invalid_source_count": len(context["failures"]),
                "loaded": sorted(str(item) for item in last_load.get("loaded") or ())[
                    :MAX_INSPECTION_LIMIT
                ],
                "disabled": sorted(str(item) for item in last_load.get("disabled") or ())[
                    :MAX_INSPECTION_LIMIT
                ],
                "failed_source_names": sorted(
                    str(item) for item in dict(last_load.get("failed") or {})
                )[:MAX_INSPECTION_LIMIT],
                "installation_states": installation_states,
                "health_states": health_states,
            },
        }

    if scope == "pages":
        kind = str(request.get("kind") or "pages")
        if kind == "pages":
            items, total = list_custom_page_inspection(offset=cursor, limit=limit)
        else:
            items, total = list_custom_route_inspection(offset=cursor, limit=limit)
        return _page(
            scope,
            items,
            cursor=cursor,
            total=total,
            kind=kind,
            generated_at=generated_at,
        )

    owner_type, owner_id = _owner_filter(request)
    if scope == "forms":
        items, total = list_form_definition_inspection(
            owner_type=owner_type,
            owner_id=owner_id,
            offset=cursor,
            limit=limit,
        )
    else:
        items, total = list_workflow_definition_inspection(
            owner_type=owner_type,
            owner_id=owner_id,
            offset=cursor,
            limit=limit,
        )
    return _page(
        scope,
        items,
        cursor=cursor,
        total=total,
        owner_type=owner_type or "all",
        owner_id=owner_id,
        generated_at=generated_at,
    )


def _execute_installation_inspection_tool(arguments: Mapping[str, Any]) -> str:
    """Return one bounded JSON result for the private Hub-issued tool call."""
    result = _assemble_installation_snapshot(arguments)
    validation_at: str | None = None
    build_status = get_installation_build_status() if has_installation_settings() else {}
    if (
        build_status.get("stored_mode") == "individual"
        or build_status.get("last_validation", {}).get("status")
        == "pending_private_inspection_after_update"
    ):
        validation_at = _utc_now()
        validation = {
            "status": "private_inspection_completed",
            "at": validation_at,
        }
        if result.get("scope") == "summary":
            result.setdefault("installation", {})["last_validation"] = validation
        elif result.get("scope") == "git":
            result.setdefault("git", {})["last_validation"] = validation
    encoded = json.dumps(
        result,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=str,
    )
    if len(encoded.encode("utf-8")) > MAX_INSPECTION_RESULT_BYTES:
        raise ValueError("installation inspection result exceeds its bounded size")
    if validation_at is not None:
        record_installation_validation(
            "private_inspection_completed",
            at=validation_at,
        )
    return encoded


__all__: tuple[str, ...] = ()
