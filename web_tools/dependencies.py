"""Locked application npm packages prepared before the networkless compiler."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import uuid
from urllib.parse import urlsplit

from web_tools.editor_files import checked_directory, read_regular
from web_tools.paths import atomic_write, canonical, local_path


def validate_dependencies(files):
    package, lock = files.get('package.json'), files.get('package-lock.json')
    if package is None and lock is None:
        return None
    if package is None or lock is None:
        raise ValueError('Application dependencies require package.json and package-lock.json together')
    package, lock = json.loads(package), json.loads(lock)
    if not isinstance(package, dict) or not isinstance(lock, dict) or lock.get('lockfileVersion') not in {2, 3}:
        raise ValueError('Application dependencies require an npm lockfile version 2 or 3')
    if package.get('workspaces') or 'overrides' in package:
        raise ValueError('Application dependencies use a single locked package root')
    entries = lock.get('packages')
    if not isinstance(entries, dict) or '' not in entries or len(entries) > 5000:
        raise ValueError('Invalid application dependency lock')
    for kind in ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies'):
        declared = package.get(kind, {})
        if not isinstance(declared, dict) or entries[''].get(kind, {}) != declared:
            raise ValueError('Application dependency lock differs from package.json')
        for name, version in declared.items():
            if not isinstance(version, str) or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?', version):
                raise ValueError('Application direct dependencies require exact versions')
            if not re.fullmatch(r'(?:@[a-z0-9_.-]+/)?[a-z0-9_.-]+', name):
                raise ValueError('Invalid application package name')
    for name, entry in entries.items():
        if not name:
            continue
        if (not isinstance(entry, dict) or entry.get('link') or not name.startswith('node_modules/')
            or '..' in name.split('/') or '\\' in name):
            raise ValueError('Local, workspace and linked application dependencies are not supported')
        resolved = urlsplit(entry.get('resolved', ''))
        if (resolved.scheme != 'https' or resolved.hostname != 'registry.npmjs.org'
            or resolved.username or resolved.password or resolved.port not in {None, 443}
            or not re.fullmatch(r'sha(?:512|256)-[A-Za-z0-9+/]+={0,2}', entry.get('integrity', ''))):
            raise ValueError('Application packages require public npm registry URLs and integrity hashes')
    return {'package': package, 'lock': lock}


def tree_digest(root):
    """Verify files and internal npm bin links without executing package binaries."""
    root = Path(root).resolve(strict=True)
    digest = hashlib.sha256()
    total, count = 0, 0
    for directory, folders, files in os.walk(root, followlinks=False):
        folders.sort()
        for name in sorted([*folders, *files]):
            path = Path(directory) / name
            info = path.lstat()
            relative = path.relative_to(root).as_posix()
            if stat.S_ISLNK(info.st_mode):
                if not path.resolve(strict=True).is_relative_to(root):
                    raise ValueError('Application dependency link escapes its package tree')
                digest.update(canonical([relative, 'link', os.readlink(path)]))
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                count += 1
                total += info.st_size
                if count > 100000 or total > 512 * 1024 * 1024:
                    raise ValueError('Application dependencies exceed the prepared tree limit')
                content = hashlib.sha256()
                with path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                        content.update(chunk)
                digest.update(canonical([relative, content.hexdigest(), info.st_mode & 0o777]))
            elif not stat.S_ISDIR(info.st_mode):
                raise ValueError('Application dependencies contain a non-regular file')
    return digest.hexdigest()


def prepare_dependencies(root, project, toolchain, *, offline_cache=None):
    project = Path(project)
    files = {name: read_regular(project, name) for name in ('package.json', 'package-lock.json') if (project / name).exists()}
    declaration = validate_dependencies(files)
    if declaration is None:
        return None
    core = json.loads(read_regular(Path(root) / 'web', 'package.json'))
    for name, entry in declaration['lock']['packages'].items():
        for singleton in ('react', 'react-dom'):
            if name.endswith('node_modules/' + singleton) and entry['version'] != core['dependencies'][singleton]:
                raise ValueError('Application React version conflicts with the platform')
    identity = hashlib.sha256(canonical({'files': {name: hashlib.sha256(content).hexdigest() for name, content in files.items()},
                                        'core': core, 'platform': os.name, 'toolchain': list(map(str, toolchain))})).hexdigest()
    cache = local_path(Path(root), 'web_runtime/npm')
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    checked_directory(cache, private=True)
    target = cache / identity
    if target.exists():
        checked_directory(target)
        receipt = json.loads(read_regular(target, 'prepared.json'))
        if tree_digest(target / 'node_modules') != receipt['tree_sha256']:
            raise ValueError('Prepared application dependencies failed their integrity check')
        return target / 'node_modules'
    stage = cache / ('.prepare-' + uuid.uuid4().hex)
    stage.mkdir(mode=0o700)
    try:
        for name, content in files.items():
            atomic_write(stage / name, content)
        from bot.application.python_environment import _clean_environment
        environment = _clean_environment(stage)
        environment.update(NPM_CONFIG_USERCONFIG=str(stage / 'absent.npmrc'), NPM_CONFIG_GLOBALCONFIG=str(stage / 'absent-global.npmrc'),
                           NPM_CONFIG_CACHE=str(stage / 'cache'), NPM_CONFIG_REGISTRY='https://registry.npmjs.org/')
        node, npm = map(str, toolchain)
        if offline_cache is not None:
            shutil.copytree(offline_cache, stage / 'cache')
        result = subprocess.run([node, npm, 'ci', '--ignore-scripts', '--no-audit', '--no-fund', *(['--offline'] if offline_cache else [])], cwd=stage,
                                env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
        if result.returncode:
            raise ValueError('Application dependency installation failed')
        modules = stage / 'node_modules'
        modules.mkdir(exist_ok=True)
        tree = tree_digest(modules)
        atomic_write(stage / 'prepared.json', canonical({'identity': identity, 'tree_sha256': tree,
            'packages': {name: entry.get('version') for name, entry in declaration['lock']['packages'].items() if name}}))
        shutil.rmtree(stage / 'cache', ignore_errors=True)
        try:
            os.rename(stage, target)
        except OSError:
            if not target.is_dir() or tree_digest(target / 'node_modules') != tree:
                raise
        return target / 'node_modules'
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('Application dependency preparation could not complete') from exc
    finally:
        if stage.exists():
            shutil.rmtree(stage)
