"""Bounded UI artifacts signed by a separately stored installation identity."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import uuid
import zipfile
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from web_tools.paths import atomic_write, canonical, local_path, relative_name

MAX_FILES = 2000
MAX_BYTES = 64 * 1024 * 1024
EXTENSIONS = {'.html', '.js', '.css', '.woff', '.woff2', '.ttf', '.otf', '.svg', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.ico', '.json', '.pdf', '.mp3', '.wav', '.ogg', '.mp4', '.webm', '.wasm'}
MANIFEST_FIELDS = {'format_version', 'product', 'build_id', 'instance_id', 'key_id', 'revision',
                   'compatibility', 'files', 'content_hash'}
COMPATIBILITY = {'core_api': 1, 'sdk': 1, 'project': 1}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def strict_json(content):
    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValueError('duplicate JSON field')
            result[name] = value
        return result
    return json.loads(content, object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON number')))


def signing_identity(runtime):
    """Caller holds publication lock. Never import a portable bundle's key."""
    key_path = local_path(runtime, 'secrets/ed25519.key')
    identity_path = local_path(runtime, 'identity.json')
    if key_path.exists() != identity_path.exists():
        raise ValueError('incomplete signing identity; restore its protected backup')
    if not key_path.exists():
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes_raw()
        identity = {'instance_id': uuid.uuid4().hex, 'key_id': digest(public),
                    'public_key': base64.b64encode(public).decode()}
        atomic_write(key_path, key.private_bytes_raw())
        atomic_write(identity_path, canonical(identity))
    else:
        if os.name != 'nt' and (key_path.stat().st_uid != os.getuid() or key_path.stat().st_mode & 0o077):
            raise ValueError('signing key requires private administrator ownership')
        key = Ed25519PrivateKey.from_private_bytes(key_path.read_bytes())
        identity = strict_json(identity_path.read_bytes())
        public = key.public_key().public_bytes_raw()
        if identity.get('key_id') != digest(public) or identity.get('public_key') != base64.b64encode(public).decode():
            raise ValueError('signing identity mismatch')
    return key, identity


def asset_name(name):
    relative_name(name)
    if Path(name).suffix not in EXTENSIONS or name == 'manifest.json':
        raise ValueError('unsupported UI asset')
    return name


def file_inventory(folder):
    from web_tools.editor_files import read_regular, checked_info
    files, total = {}, 0
    for path in sorted(Path(folder).rglob('*')):
        name = path.relative_to(folder).as_posix()
        checked = local_path(folder, name)
        if checked.is_dir():
            checked_info(checked.lstat(), directory=True)
            continue
        asset_name(name)
        content = read_regular(folder, name, maximum=MAX_BYTES - total)
        total += len(content)
        if len(files) >= MAX_FILES:
            raise ValueError('UI inventory exceeds limits')
        if re.search(rb'-----BEGIN (?:[A-Z ]+)?PRIVATE KEY-----|\bBOT_TOKEN\s*[:=]|\bTELEGRAM_LOGIN_CLIENT_SECRET\s*[:=]', content):
            raise ValueError('possible server secret in UI output')
        files[name] = {'sha256': digest(content), 'size': len(content)}
    if not {'index.html', 'preview.html', 'application.html'}.issubset(files):
        raise ValueError('UI entry points are missing')
    return files


def validate_files(files):
    if not isinstance(files, dict) or not 3 <= len(files) <= MAX_FILES:
        raise ValueError('invalid UI inventory')
    total = 0
    for name, item in files.items():
        asset_name(name)
        if (not isinstance(item, dict) or set(item) != {'sha256', 'size'}
                or type(item['size']) is not int or item['size'] < 0
                or not isinstance(item['sha256'], str) or not re.fullmatch(r'[a-f0-9]{64}', item['sha256'])):
            raise ValueError('invalid UI file metadata')
        total += item['size']
    if total > MAX_BYTES or not {'index.html', 'preview.html', 'application.html'}.issubset(files):
        raise ValueError('invalid UI content limits')


def create_package(folder, *, key, identity, build_id, revision):
    files = file_inventory(folder)
    manifest = {'format_version': 1, 'product': 'gimnast', 'build_id': build_id,
                'instance_id': identity['instance_id'], 'key_id': identity['key_id'],
                'revision': revision, 'compatibility': COMPATIBILITY, 'files': files,
                'content_hash': digest(canonical(files))}
    signed = {'manifest': manifest, 'signature': base64.b64encode(key.sign(canonical(manifest))).decode()}
    verify_manifest(signed, identity)
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json', canonical(signed))
        for name in files:
            archive.write(local_path(folder, name), name)
    return signed, output.getvalue()


def verify_manifest(signed, trust):
    if not isinstance(trust, dict) or set(trust) != {'instance_id', 'key_id', 'public_key'}:
        raise ValueError('invalid pinned trust')
    if not isinstance(signed, dict) or set(signed) != {'manifest', 'signature'}:
        raise ValueError('invalid signature envelope')
    value = signed['manifest']
    if not isinstance(value, dict) or set(value) != MANIFEST_FIELDS:
        raise ValueError('invalid manifest fields')
    try:
        public = base64.b64decode(trust['public_key'], validate=True)
        if digest(public) != trust['key_id'] or value['key_id'] != trust['key_id'] or value['instance_id'] != trust['instance_id']:
            raise ValueError('foreign installation signature')
        Ed25519PublicKey.from_public_bytes(public).verify(base64.b64decode(signed['signature'], validate=True), canonical(value))
    except (InvalidSignature, TypeError) as error:
        raise ValueError('invalid UI signature') from error
    if (type(value['format_version']) is not int or value['format_version'] != 1
            or value['product'] != 'gimnast' or canonical(value['compatibility']) != canonical(COMPATIBILITY)
            or any(not isinstance(value[field], str) or not re.fullmatch(pattern, value[field])
                   for field, pattern in [('build_id', r'[a-f0-9]{32}'), ('revision', r'[a-f0-9]{64}')])):
        raise ValueError('incompatible UI manifest')
    validate_files(value['files'])
    if digest(canonical(value['files'])) != value['content_hash']:
        raise ValueError('invalid UI inventory hash')
    return value


def verify_package(content, trust):
    if len(content) > MAX_BYTES:
        raise ValueError('UI archive exceeds limits')
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            names = [item.filename for item in entries]
            if len(names) != len(set(names)) or len(names) > MAX_FILES + 1 or sum(i.file_size for i in entries) > MAX_BYTES:
                raise ValueError('duplicate or oversized UI archive')
            for entry in entries:
                relative_name(entry.filename)
                if entry.is_dir() or (entry.external_attr >> 16) & 0o170000 not in {0, 0o100000} or entry.flag_bits & 1:
                    raise ValueError('UI archive requires regular unencrypted files')
            signed = strict_json(archive.read('manifest.json'))
            manifest = verify_manifest(signed, trust)
            if set(names) != set(manifest['files']) | {'manifest.json'}:
                raise ValueError('UI archive inventory differs')
            files = {}
            for name, item in manifest['files'].items():
                content = archive.read(name)
                if len(content) != item['size'] or digest(content) != item['sha256']:
                    raise ValueError('corrupted UI asset')
                files[name] = content
            return signed, files
    except (zipfile.BadZipFile, KeyError, UnicodeError) as error:
        raise ValueError('invalid UI archive') from error
