"""Strict manifests and source discovery for Extension platform v2."""

from __future__ import annotations

import ast
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from database.db_extensions import normalize_extension_id


CORE_EXTENSION_API_VERSION = "2.0.0"
MANIFEST_FILENAME = "manifest.json"
MAX_EXTENSION_FILES = 500
MAX_EXTENSION_FILE_BYTES = 4 * 1024 * 1024
MAX_EXTENSION_TOTAL_BYTES = 32 * 1024 * 1024

ALLOWED_CAPABILITIES = frozenset(
    {
        "admin.sections",
        "business.actions",
        "business.policies",
        "commerce.pricing",
        "commerce.checkout",
        "commerce.manage",
        "business.read",
        "authorization.guards",
        "events.publish",
        "events.replace",
        "events.subscribe",
        "forms.read",
        "files",
        "support",
        "account.write",
        "marketing.write",
        "jobs.manage",
        "access.manage",
        "forms.write",
        "workflows.write",
        "http.outbound",
        "http.routes",
        "jobs",
        "marketing.audience",
        "marketing.referrals",
        "payments.providers",
        "schema",
        "settings",
        "storage",
        "telegram.callbacks",
        "telegram.commands",
        "telegram.events",
        "telegram.input",
        "telegram.read",
        "telegram.write",
        "ui.actions",
        "ui.page_hooks",
        "ui.presentation",
        "workflows.actions",
    }
)

TELEGRAM_EVENT_TYPES = frozenset(
    {
        "message",
        "edited_message",
        "channel_post",
        "edited_channel_post",
        "callback_query",
        "my_chat_member",
        "chat_member",
    }
)

_VERSION_RE = re.compile(
    r"^(?P<major>0|[1-9][0-9]*)\."
    r"(?P<minor>0|[1-9][0-9]*)\."
    r"(?P<patch>0|[1-9][0-9]*)(?:[-+][0-9A-Za-z.-]+)?$"
)
_LOCAL_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,95}$")
_ENTRY_RE = re.compile(r"^[A-Za-z0-9_./-]+\.py(?::[A-Za-z_][A-Za-z0-9_]*)?$")
_PYTHON_DEP_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"
    r"==[A-Za-z0-9_.+!-]+$"
)


@dataclass(frozen=True)
class ExtensionDependency:
    extension_id: str
    version: str
    optional: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.extension_id,
            "version": self.version,
            "optional": self.optional,
        }


@dataclass(frozen=True)
class ExtensionManifest:
    extension_id: str
    display_name: str
    version: str
    entry: str
    core_api: str
    capabilities: frozenset[str]
    permissions: tuple[dict[str, str], ...]
    telegram_subscriptions: frozenset[str]
    workflow_actions: tuple[str, ...]
    event_subscriptions: tuple[str, ...]
    event_publications: tuple[str, ...]
    jobs: tuple[str, ...]
    admin_sections: tuple[str, ...]
    http_routes: tuple[str, ...]
    outbound_hosts: tuple[str, ...]
    settings: tuple[dict[str, Any], ...]
    secrets: tuple[str, ...]
    schema_version: int
    python_dependencies: tuple[str, ...]
    system_capabilities: tuple[str, ...]
    dependencies: tuple[ExtensionDependency, ...]
    healthcheck: str | None
    payment_providers: tuple[str, ...] = ()
    business_actions: tuple[str, ...] = ()
    business_policies: tuple[str, ...] = ()
    event_reactions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.extension_id,
            "display_name": self.display_name,
            "version": self.version,
            "entry": self.entry,
            "core_api": self.core_api,
            "capabilities": sorted(self.capabilities),
            "permissions": [dict(item) for item in self.permissions],
            "telegram": {"subscriptions": sorted(self.telegram_subscriptions)},
            "workflow_actions": list(self.workflow_actions),
            "events": {
                "subscribe": list(self.event_subscriptions),
                "publish": list(self.event_publications),
                "replace": list(self.event_reactions),
            },
            "jobs": list(self.jobs),
            "admin_sections": list(self.admin_sections),
            "http_routes": list(self.http_routes),
            "http": {"outbound_hosts": list(self.outbound_hosts)},
            "settings": [dict(item) for item in self.settings],
            "secrets": list(self.secrets),
            "schema_version": self.schema_version,
            "python_dependencies": list(self.python_dependencies),
            "system_capabilities": list(self.system_capabilities),
            "dependencies": [item.to_dict() for item in self.dependencies],
            "healthcheck": self.healthcheck,
            "payment_providers": list(self.payment_providers),
            "business_actions": list(self.business_actions),
            "business_policies": list(self.business_policies),
        }


@dataclass(frozen=True)
class ExtensionSource:
    path: Path
    kind: str
    manifest: ExtensionManifest
    entry_path: Path
    entry_callable: str | None
    fingerprint: str
    files: tuple[str, ...]


def load_extension_source(path: str | Path) -> ExtensionSource:
    """Read and validate one file or package without importing it."""
    unresolved_path = Path(path)
    if unresolved_path.is_symlink():
        raise ValueError("extension source must not be a symbolic link")
    source_path = unresolved_path.resolve()
    if source_path.is_file():
        return _load_file_source(source_path)
    if source_path.is_dir():
        return _load_package_source(source_path)
    raise ValueError("extension source does not exist")


def discover_extension_sources(base_dir: str | Path) -> tuple[list[ExtensionSource], dict[str, str]]:
    """Discover independent sources; a broken candidate does not hide healthy ones."""
    unresolved_root = Path(base_dir)
    if unresolved_root.is_symlink():
        return [], {}
    root = unresolved_root.resolve()
    if not root.is_dir():
        return [], {}
    grouped: dict[str, list[ExtensionSource]] = {}
    failures: dict[str, str] = {}
    candidates = [
        item
        for item in sorted(root.iterdir(), key=lambda item: item.name.casefold())
        if not item.name.startswith(("_", "."))
        and (
            (item.is_file() and item.suffix == ".py")
            or (
                item.is_dir()
                and not (item / ".uninstalled").is_file()
            )
        )
    ]
    for path in candidates:
        try:
            source = load_extension_source(path)
            grouped.setdefault(source.manifest.extension_id, []).append(source)
        except Exception as exc:
            failures[path.name] = _bounded_error(exc)
    sources: list[ExtensionSource] = []
    for extension_id, matches in grouped.items():
        if len(matches) == 1:
            sources.append(matches[0])
            continue
        names = sorted(item.path.name for item in matches)
        for item in matches:
            others = ", ".join(name for name in names if name != item.path.name)
            failures[item.path.name] = (
                f"duplicate extension id {extension_id} also provided by {others}"
            )
    return sources, failures


def sort_extension_sources(sources: Sequence[ExtensionSource]) -> list[ExtensionSource]:
    """Validate dependency compatibility and return deterministic topological order."""
    by_id = {item.manifest.extension_id: item for item in sources}
    dependencies: dict[str, set[str]] = {}
    failures: list[str] = []
    for item in sources:
        ext_id = item.manifest.extension_id
        required: set[str] = set()
        for dependency in item.manifest.dependencies:
            target = by_id.get(dependency.extension_id)
            if target is None:
                if not dependency.optional:
                    failures.append(
                        f"{ext_id}: missing extension dependency {dependency.extension_id}"
                    )
                continue
            if not version_satisfies(target.manifest.version, dependency.version):
                failures.append(
                    f"{ext_id}: dependency {dependency.extension_id} "
                    f"{target.manifest.version} does not satisfy {dependency.version}"
                )
            if not dependency.optional:
                required.add(dependency.extension_id)
        dependencies[ext_id] = required
    if failures:
        raise ValueError("; ".join(sorted(failures)))

    ordered: list[ExtensionSource] = []
    remaining = dict(dependencies)
    while remaining:
        ready = sorted(key for key, value in remaining.items() if not value)
        if not ready:
            raise ValueError(
                "extension dependency cycle: " + ", ".join(sorted(remaining))
            )
        for ext_id in ready:
            ordered.append(by_id[ext_id])
            remaining.pop(ext_id)
            for required in remaining.values():
                required.discard(ext_id)
    return ordered


def normalize_manifest(
    value: Mapping[str, Any],
    *,
    expected_id: str,
    default_entry: str,
) -> ExtensionManifest:
    if not isinstance(value, Mapping):
        raise TypeError("extension manifest must be an object")
    data = dict(value)
    allowed = {
        "id",
        "display_name",
        "version",
        "entry",
        "core_api",
        "capabilities",
        "permissions",
        "telegram",
        "workflow_actions",
        "events",
        "jobs",
        "admin_sections",
        "http_routes",
        "http",
        "settings",
        "secrets",
        "schema_version",
        "python_dependencies",
        "system_capabilities",
        "dependencies",
        "healthcheck",
        "payment_providers",
        "business_actions",
        "business_policies",
    }
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"unknown extension manifest fields: {sorted(unknown)}")
    ext_id = normalize_extension_id(data.get("id") or expected_id)
    if ext_id != normalize_extension_id(expected_id):
        raise ValueError("extension manifest id does not match its source name")
    display_name = _text(
        data.get("display_name") or ext_id,
        "extension display name",
        maximum=160,
    )
    version = _version(data.get("version"))
    entry = _entry(data.get("entry") or default_entry)
    core_api = _text(
        data.get("core_api"),
        "required Core API",
        maximum=128,
    )
    if not version_satisfies(CORE_EXTENSION_API_VERSION, core_api):
        raise ValueError(
            f"Core API {CORE_EXTENSION_API_VERSION} does not satisfy {core_api}"
        )

    capabilities = frozenset(
        _sequence_of_keys(
            data.get("capabilities", []),
            "extension capabilities",
        )
    )
    unsupported = capabilities - ALLOWED_CAPABILITIES
    if unsupported:
        raise ValueError(f"unsupported extension capabilities: {sorted(unsupported)}")
    permissions = _permissions(data.get("permissions", []), ext_id)
    telegram = data.get("telegram", {})
    if telegram is None:
        telegram = {}
    if not isinstance(telegram, Mapping):
        raise TypeError("manifest.telegram must be an object")
    unknown_telegram = set(telegram) - {"subscriptions"}
    if unknown_telegram:
        raise ValueError(f"unknown manifest.telegram fields: {sorted(unknown_telegram)}")
    telegram_subscriptions = frozenset(
        _sequence_of_keys(telegram.get("subscriptions", []), "Telegram subscriptions")
    )
    unsupported_events = telegram_subscriptions - TELEGRAM_EVENT_TYPES
    if unsupported_events:
        raise ValueError(f"unsupported Telegram subscriptions: {sorted(unsupported_events)}")

    event_data = data.get("events", {})
    if event_data is None:
        event_data = {}
    if not isinstance(event_data, Mapping):
        raise TypeError("manifest.events must be an object")
    unknown_events = set(event_data) - {"subscribe", "publish", "replace"}
    if unknown_events:
        raise ValueError(f"unknown manifest.events fields: {sorted(unknown_events)}")

    workflow_actions = _sequence_of_keys(
        data.get("workflow_actions", []), "workflow actions"
    )
    business_actions = _sequence_of_keys(data.get("business_actions", []), "business actions")
    business_policies = _sequence_of_keys(data.get("business_policies", []), "business policies")
    event_subscriptions = _event_types(
        event_data.get("subscribe", []), "event subscriptions", allow_wildcard=True
    )
    event_publications = _event_types(
        event_data.get("publish", []), "event publications", allow_wildcard=False
    )
    from bot.services.domain_events import EVENT_REACTION_TYPES

    event_reactions = _sequence_of_keys(event_data.get("replace", []), "event reactions")
    if set(event_reactions) - EVENT_REACTION_TYPES.keys():
        raise ValueError("manifest declares an unsupported core reaction")
    jobs = _sequence_of_keys(data.get("jobs", []), "extension jobs")
    admin_sections = _sequence_of_keys(
        data.get("admin_sections", []), "admin sections"
    )
    http_routes = _sequence_of_keys(data.get("http_routes", []), "extension http_routes")
    payment_providers = _sequence_of_keys(
        data.get("payment_providers", []), "extension payment providers"
    )
    http_data = data.get("http", {})
    if http_data is None:
        http_data = {}
    if not isinstance(http_data, Mapping):
        raise TypeError("manifest.http must be an object")
    unknown_http = set(http_data) - {"outbound_hosts"}
    if unknown_http:
        raise ValueError(f"unknown manifest.http fields: {sorted(unknown_http)}")
    outbound_hosts = _outbound_hosts(http_data.get("outbound_hosts", []))
    raw_settings = _object_sequence(
        data.get("settings", []), "extension settings"
    )
    from bot.utils.extension_settings import normalize_extension_settings_fields

    settings = tuple(normalize_extension_settings_fields(raw_settings))
    secrets = _sequence_of_keys(data.get("secrets", []), "extension secrets")
    setting_types = {
        str(item["key"]): str(item["type"])
        for item in settings
    }
    undeclared_secret_settings = sorted(
        key
        for key, field_type in setting_types.items()
        if field_type == "secret" and key not in secrets
    )
    if undeclared_secret_settings:
        raise ValueError(
            "secret settings must be declared in manifest.secrets: "
            + ", ".join(undeclared_secret_settings)
        )
    non_secret_declarations = sorted(
        key
        for key in secrets
        if key in setting_types and setting_types[key] != "secret"
    )
    if non_secret_declarations:
        raise ValueError(
            "manifest.secrets conflicts with non-secret settings: "
            + ", ".join(non_secret_declarations)
        )
    schema_version = data.get("schema_version", 0)
    if (
        isinstance(schema_version, bool)
        or not isinstance(schema_version, int)
        or not 0 <= schema_version <= 1_000_000
    ):
        raise ValueError("extension schema_version is invalid")
    python_dependencies = tuple(
        _python_dependency(item)
        for item in _string_sequence(
            data.get("python_dependencies", []), "Python dependencies"
        )
    )
    system_capabilities = tuple(
        _sequence_of_keys(
            data.get("system_capabilities", []), "system capabilities"
        )
    )
    dependencies = _dependencies(data.get("dependencies", []), ext_id)
    healthcheck = data.get("healthcheck")
    if healthcheck is not None:
        healthcheck = _callable_name(healthcheck, "extension healthcheck")

    _require_capability(capabilities, telegram_subscriptions, "telegram.events")
    _require_capability(capabilities, workflow_actions, "workflows.actions")
    _require_capability(capabilities, business_actions, "business.actions")
    _require_capability(capabilities, business_policies, "business.policies")
    _require_capability(capabilities, event_subscriptions, "events.subscribe")
    _require_capability(capabilities, event_publications, "events.publish")
    _require_capability(capabilities, event_reactions, "events.replace")
    _require_capability(capabilities, jobs, "jobs")
    _require_capability(capabilities, admin_sections, "admin.sections")
    _require_capability(capabilities, http_routes, "http.routes")
    _require_capability(capabilities, payment_providers, "payments.providers")
    _require_capability(capabilities, outbound_hosts, "http.outbound")
    _require_capability(capabilities, settings, "settings")
    _require_capability(capabilities, secrets, "settings")
    if schema_version:
        _require_capability(capabilities, (schema_version,), "schema")

    return ExtensionManifest(
        extension_id=ext_id,
        display_name=display_name,
        version=version,
        entry=entry,
        core_api=core_api,
        capabilities=capabilities,
        permissions=permissions,
        telegram_subscriptions=telegram_subscriptions,
        workflow_actions=workflow_actions,
        event_subscriptions=event_subscriptions,
        event_publications=event_publications,
        jobs=jobs,
        admin_sections=admin_sections,
        http_routes=http_routes,
        outbound_hosts=outbound_hosts,
        settings=settings,
        secrets=secrets,
        schema_version=int(schema_version),
        python_dependencies=python_dependencies,
        system_capabilities=system_capabilities,
        dependencies=dependencies,
        healthcheck=healthcheck,
        payment_providers=payment_providers,
        business_actions=business_actions,
        business_policies=business_policies,
        event_reactions=event_reactions,
    )


def version_satisfies(version: str, constraint: str) -> bool:
    """Evaluate a small deterministic SemVer range used by local manifests."""
    current = _version_tuple(_version(version))
    expression = str(constraint or "").strip()
    if expression in {"", "*"}:
        return True
    for raw_clause in expression.split(","):
        clause = raw_clause.strip()
        if not clause:
            continue
        operator = "=="
        target_text = clause
        for candidate in (">=", "<=", "!=", "==", "~", "^", ">", "<", "="):
            if clause.startswith(candidate):
                operator = candidate
                target_text = clause[len(candidate):].strip()
                break
        target = _version_tuple(_constraint_version(target_text))
        if operator in {"=", "=="} and current != target:
            return False
        if operator == "!=" and current == target:
            return False
        if operator == ">=" and current < target:
            return False
        if operator == "<=" and current > target:
            return False
        if operator == ">" and current <= target:
            return False
        if operator == "<" and current >= target:
            return False
        if operator == "~" and not (
            current >= target and current < (target[0], target[1] + 1, 0)
        ):
            return False
        if operator == "^":
            ceiling = (
                (target[0] + 1, 0, 0)
                if target[0]
                else (0, target[1] + 1, 0)
                if target[1]
                else (0, 0, target[2] + 1)
            )
            if not target <= current < ceiling:
                return False
    return True


def _load_file_source(path: Path) -> ExtensionSource:
    if not re.fullmatch(r"[a-z][a-z0-9_]*\.py", path.name):
        raise ValueError("invalid extension filename")
    sidecar = path.with_suffix(".manifest.json")
    manifest_data: Mapping[str, Any] | None = None
    if sidecar.is_file():
        manifest_data = _read_manifest_json(sidecar)
    else:
        manifest_data = _manifest_literal(path)
    if manifest_data is None:
        raise ValueError("extension file requires an explicit manifest")
    manifest = normalize_manifest(
        manifest_data or {},
        expected_id=path.stem,
        default_entry=path.name,
    )
    entry_path, callable_name = _resolve_entry(path.parent, manifest.entry)
    if entry_path != path:
        raise ValueError("a file extension entry must reference its source file")
    files = [path]
    if sidecar.is_file():
        files.append(sidecar)
    return ExtensionSource(
        path=path,
        kind="file",
        manifest=manifest,
        entry_path=entry_path,
        entry_callable=callable_name,
        fingerprint=_fingerprint(files, base=path.parent),
        files=tuple(item.name for item in files),
    )


def _load_package_source(path: Path) -> ExtensionSource:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", path.name):
        raise ValueError("invalid extension package directory name")
    manifest_path = path / MANIFEST_FILENAME
    manifest = normalize_manifest(
        _read_manifest_json(manifest_path),
        expected_id=path.name,
        default_entry="main.py",
    )
    entry_path, callable_name = _resolve_entry(path, manifest.entry)
    files = _package_files(path)
    if entry_path not in files:
        raise ValueError("extension entry must belong to the validated package source")
    relative_files = tuple(item.relative_to(path).as_posix() for item in files)
    return ExtensionSource(
        path=path,
        kind="package",
        manifest=manifest,
        entry_path=entry_path,
        entry_callable=callable_name,
        fingerprint=_fingerprint(files, base=path),
        files=relative_files,
    )


def _read_manifest_json(path: Path) -> Mapping[str, Any]:
    if not path.is_file() or path.is_symlink():
        raise ValueError("extension manifest.json is missing or unsafe")
    if path.stat().st_size > 256 * 1024:
        raise ValueError("extension manifest exceeds its bounded size")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("extension manifest is invalid JSON") from exc
    if not isinstance(value, Mapping):
        raise ValueError("extension manifest must be a JSON object")
    return value


def _manifest_literal(path: Path) -> Mapping[str, Any] | None:
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise ValueError("extension source cannot be parsed") from exc
    values: list[Mapping[str, Any]] = []
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(item, ast.Name) and item.id == "EXTENSION_MANIFEST" for item in targets):
            continue
        try:
            value = ast.literal_eval(node.value)
        except (TypeError, ValueError) as exc:
            raise ValueError("EXTENSION_MANIFEST must be a literal object") from exc
        if not isinstance(value, Mapping):
            raise ValueError("EXTENSION_MANIFEST must be a literal object")
        values.append(value)
    if len(values) > 1:
        raise ValueError("EXTENSION_MANIFEST is declared more than once")
    return values[0] if values else None


def _package_files(root: Path) -> list[Path]:
    data_root = root / "data"
    if data_root.exists() and data_root.is_symlink():
        raise ValueError("extension data directory must not be a symbolic link")
    files: list[Path] = []
    total = 0
    for item in sorted(root.rglob("*")):
        relative = item.relative_to(root)
        if item.is_symlink():
            raise ValueError("extension package must not contain symbolic links")
        if relative.parts and relative.parts[0] == "data":
            # Mutable installation data is neither executable package code nor
            # part of the version fingerprint. The scoped files facade checks
            # it independently on every access.
            continue
        if "__pycache__" in relative.parts or item.suffix in {".pyc", ".pyo"}:
            continue
        if item.is_dir():
            continue
        resolved = item.resolve()
        if root.resolve() not in resolved.parents:
            raise ValueError("extension package path escapes its directory")
        size = item.stat().st_size
        if size > MAX_EXTENSION_FILE_BYTES:
            raise ValueError(f"extension file is too large: {item.name}")
        total += size
        files.append(item)
        if len(files) > MAX_EXTENSION_FILES or total > MAX_EXTENSION_TOTAL_BYTES:
            raise ValueError("extension package exceeds its bounded size")
    if not files:
        raise ValueError("extension package is empty")
    return files


def _resolve_entry(root: Path, entry: str) -> tuple[Path, str | None]:
    path_text, separator, callable_name = entry.partition(":")
    candidate = (root / path_text).resolve()
    root_resolved = root.resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise ValueError("extension entry escapes its package")
    if not candidate.is_file() or candidate.is_symlink() or candidate.suffix != ".py":
        raise ValueError("extension entry Python file is missing or unsafe")
    return candidate, callable_name if separator else None


def _fingerprint(paths: Sequence[Path], *, base: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda item: item.relative_to(base).as_posix()):
        digest.update(path.relative_to(base).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _text(value: object, field: str, *, maximum: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a string")
    normalized = value.strip()
    if not normalized or len(normalized) > maximum:
        raise ValueError(f"{field} is invalid")
    return normalized


def _version(value: object) -> str:
    text = _text(value, "extension version", maximum=64)
    if not _VERSION_RE.fullmatch(text):
        raise ValueError("extension version must be semantic major.minor.patch")
    return text


def _version_tuple(value: str) -> tuple[int, int, int]:
    match = _VERSION_RE.fullmatch(value)
    if match is None:
        raise ValueError("invalid semantic version")
    return tuple(int(match.group(item)) for item in ("major", "minor", "patch"))


def _constraint_version(value: str) -> str:
    normalized = str(value or "").strip()
    if re.fullmatch(r"0|[1-9][0-9]*", normalized):
        normalized += ".0.0"
    elif re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", normalized):
        normalized += ".0"
    return _version(normalized)


def _entry(value: object) -> str:
    text = _text(value, "extension entry", maximum=256).replace("\\", "/")
    if not _ENTRY_RE.fullmatch(text) or text.startswith(("/", "./")):
        raise ValueError("extension entry is invalid")
    if any(part in {"", ".", ".."} for part in text.partition(":")[0].split("/")):
        raise ValueError("extension entry is invalid")
    return text


def _string_sequence(value: object, field: str) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError(f"{field} must be a list")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{field} must contain non-empty strings")
        result.append(item.strip())
    if len(result) != len(set(result)):
        raise ValueError(f"{field} contains duplicates")
    return tuple(result)


def _sequence_of_keys(value: object, field: str) -> tuple[str, ...]:
    result = tuple(item.casefold() for item in _string_sequence(value, field))
    if any(not _LOCAL_KEY_RE.fullmatch(item) for item in result):
        raise ValueError(f"{field} contains an invalid identifier")
    if len(result) != len(set(result)):
        raise ValueError(f"{field} contains duplicates")
    return result


def _object_sequence(value: object, field: str) -> tuple[dict[str, Any], ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError(f"{field} must be a list")
    result: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise TypeError(f"{field} must contain objects")
        result.append(dict(item))
    return tuple(result)


def _permissions(value: object, extension_id: str) -> tuple[dict[str, str], ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError("extension permissions must be a list")
    prefix = f"{extension_id}."
    result: dict[str, str] = {}
    for item in value:
        if isinstance(item, str):
            local = item.strip().casefold()
            description = f"Permission declared by extension {extension_id}."
        elif isinstance(item, Mapping):
            local = str(item.get("key") or "").strip().casefold()
            description = _text(
                item.get("description"),
                "extension permission description",
                maximum=500,
            )
            unknown = set(item) - {"key", "description"}
            if unknown:
                raise ValueError(f"unknown extension permission fields: {sorted(unknown)}")
        else:
            raise TypeError("extension permission must be a string or object")
        full = local if local.startswith(prefix) else f"{prefix}{local}"
        if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", full):
            raise ValueError("extension permission key is invalid")
        if not full.startswith(prefix):
            raise ValueError("extension permission must use its own namespace")
        if full in result:
            raise ValueError("extension permission is declared more than once")
        result[full] = description
    return tuple(
        {"key": key, "description": description}
        for key, description in sorted(result.items())
    )


def _event_types(value: object, field: str, *, allow_wildcard: bool) -> tuple[str, ...]:
    result = _string_sequence(value, field)
    for item in result:
        if item == "*" and allow_wildcard:
            continue
        if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", item):
            raise ValueError(f"{field} contains an invalid event type")
    return tuple(item.casefold() for item in result)


def _dependencies(value: object, extension_id: str) -> tuple[ExtensionDependency, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise TypeError("extension dependencies must be a list")
    result: dict[str, ExtensionDependency] = {}
    for item in value:
        if isinstance(item, str):
            dep_id = normalize_extension_id(item)
            version = "*"
            optional = False
        elif isinstance(item, Mapping):
            unknown = set(item) - {"id", "version", "optional"}
            if unknown:
                raise ValueError(f"unknown extension dependency fields: {sorted(unknown)}")
            dep_id = normalize_extension_id(item.get("id"))
            version = str(item.get("version") or "*").strip()
            optional = item.get("optional", False)
            if not isinstance(optional, bool):
                raise TypeError("extension dependency optional must be bool")
            if version != "*":
                version_satisfies("0.0.0", version)
        else:
            raise TypeError("extension dependency must be a string or object")
        if dep_id == extension_id:
            raise ValueError("extension cannot depend on itself")
        if dep_id in result:
            raise ValueError("extension dependency is declared more than once")
        result[dep_id] = ExtensionDependency(dep_id, version, optional)
    return tuple(result[key] for key in sorted(result))


def _python_dependency(value: str) -> str:
    if not _PYTHON_DEP_RE.fullmatch(value):
        raise ValueError("Python dependency declaration is invalid")
    return value.replace(" ", "")


def _outbound_hosts(value: object) -> tuple[str, ...]:
    hosts = _string_sequence(value, "HTTP outbound hosts")
    result: list[str] = []
    for raw in hosts:
        host = raw.strip().rstrip(".").casefold()
        wildcard = host.startswith("*.")
        candidate = host[2:] if wildcard else host
        if (
            not candidate
            or len(candidate) > 253
            or ".." in candidate
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", candidate)
        ):
            raise ValueError("HTTP outbound host is invalid")
        result.append(("*." if wildcard else "") + candidate)
    if len(result) != len(set(result)):
        raise ValueError("HTTP outbound hosts contain duplicates")
    return tuple(result)


def _callable_name(value: object, field: str) -> str:
    text = _text(value, field, maximum=128)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", text):
        raise ValueError(f"{field} is invalid")
    return text


def _require_capability(
    capabilities: frozenset[str],
    declarations: Sequence[Any] | frozenset[Any],
    capability: str,
) -> None:
    if declarations and capability not in capabilities:
        raise ValueError(f"manifest declarations require capability {capability}")


def _bounded_error(exc: Exception) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:1200]


__all__ = [
    "ALLOWED_CAPABILITIES",
    "CORE_EXTENSION_API_VERSION",
    "ExtensionDependency",
    "ExtensionManifest",
    "ExtensionSource",
    "MANIFEST_FILENAME",
    "TELEGRAM_EVENT_TYPES",
    "discover_extension_sources",
    "load_extension_source",
    "normalize_manifest",
    "sort_extension_sources",
    "version_satisfies",
]
