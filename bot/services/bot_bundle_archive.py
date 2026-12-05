"""Read the prepared-bot ZIP using explicit paths and the shared backup checks."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import zipfile

from bot.services import update_rollback as maintenance
from bot.services.temp_files import _namespace_dir
from database.db_bot_bundles import bundle_media_references, validate_bundle_database
from database.migrations import LATEST_VERSION


MEDIA_TYPES = frozenset({"photo", "video", "animation", "document"})
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 20_000
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
IMPORT_CONTRACT = "core_media_destination_identity"


def _member_path(name: str) -> PurePosixPath:
    if not isinstance(name, str) or not name or len(name) > 512 or "\\" in name or ":" in name:
        raise ValueError("bundle_member_invalid")
    parts = name.split("/")
    if any(part in {"", ".", ".."} or part.endswith((".", " ")) for part in parts):
        raise ValueError("bundle_member_invalid")
    path = PurePosixPath(name)
    application_file = len(parts) == 3 and parts[:2] == ['database', 'gimnast.db.files'] and re.fullmatch(r'[a-f0-9]{32}', parts[2])
    if not application_file and name not in {"manifest.json", "database/gimnast.db", "web/project.json"} and (
        len(parts) < 2 or parts[0] not in {"custom_extensions", "media"}
    ):
        raise ValueError("bundle_member_invalid")
    return path


def _read_manifest(bundle: zipfile.ZipFile) -> dict:
    infos = bundle.infolist()
    if len(infos) > MAX_MEMBERS or sum(info.file_size for info in infos) > MAX_UNPACKED_BYTES:
        raise ValueError("bundle_too_large")
    seen = set()
    for info in infos:
        _member_path(info.filename)
        mode = stat.S_IFMT(info.external_attr >> 16)
        if info.filename in seen or info.is_dir() or mode not in {0, stat.S_IFREG} or info.flag_bits & 1:
            raise ValueError("bundle_member_invalid")
        seen.add(info.filename)
    if "manifest.json" not in seen or bundle.getinfo("manifest.json").file_size > MAX_MANIFEST_BYTES:
        raise ValueError("bundle_manifest_invalid")
    manifest = json.loads(bundle.read("manifest.json"))
    if not isinstance(manifest, dict) or any(manifest.get(key) != expected for key, expected in {
        "format_version": 1, "kind": "prepared_bot_bundle", "project": "gimnast",
        "schema_version": LATEST_VERSION, "identity_policy": "destination_administrator",
        "import_contract": IMPORT_CONTRACT,
    }.items()):
        raise ValueError("bundle_incompatible")
    database = manifest.get("database")
    files = manifest.get("files")
    media = manifest.get("media")
    if not isinstance(database, dict) or database.get("file") != "database/gimnast.db":
        raise ValueError("bundle_manifest_invalid")
    if not isinstance(files, dict) or not isinstance(media, dict):
        raise ValueError("bundle_manifest_invalid")
    hashes = {"database/gimnast.db": database.get("sha256"), **files}
    if set(hashes) | {"manifest.json"} != seen or "database/gimnast.db" in files or "manifest.json" in files:
        raise ValueError("bundle_members_mismatch")
    if any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value) for value in hashes.values()):
        raise ValueError("bundle_manifest_invalid")
    for key, entry in media.items():
        if not isinstance(key, str) or not re.fullmatch(r"m[0-9]+", key) or not isinstance(entry, dict):
            raise ValueError("bundle_media_invalid")
        path = entry.get("file")
        filename = entry.get("filename")
        if (not isinstance(path, str) or path not in files or not path.startswith("media/")
                or entry.get("type") not in MEDIA_TYPES or not isinstance(filename, str)
                or not filename or len(filename) > 160 or any(c in filename for c in "/\\\x00\r\n")):
            raise ValueError("bundle_media_invalid")
    if {item["file"] for item in media.values()} != {name for name in files if name.startswith("media/")}:
        raise ValueError("bundle_media_invalid")
    return manifest


@contextmanager
def unpack_bot_bundle(archive_path: Path):
    """Extract verified regular members into a private, disposable directory."""
    with tempfile.TemporaryDirectory(prefix=".unpack-", dir=_namespace_dir("bot_bundles")) as temporary:
        root = Path(temporary)
        with zipfile.ZipFile(archive_path) as bundle:
            manifest = _read_manifest(bundle)
            hashes = {"database/gimnast.db": manifest["database"]["sha256"], **manifest["files"]}
            for name, expected in hashes.items():
                target = root.joinpath(*_member_path(name).parts)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with bundle.open(name) as source, target.open("xb") as destination:
                    while chunk := source.read(64 * 1024):
                        destination.write(chunk)
                        digest.update(chunk)
                if digest.hexdigest() != expected:
                    raise ValueError("bundle_checksum_failed")
                target.chmod(0o600)
        database_path = root / "database" / "gimnast.db"
        maintenance._check_database_integrity(database_path)
        validate_bundle_database(database_path)
        references = set(bundle_media_references(database_path))
        expected = {(f"bundle:{key}", item["type"]) for key, item in manifest["media"].items()}
        if references != expected:
            raise ValueError("bundle_media_incomplete")
        if 'web/project.json' in manifest['files']:
            from web_tools.distribution import unpack
            from web_tools.package import strict_json
            unpack(strict_json((root / 'web/project.json').read_bytes()))
        yield root, manifest
