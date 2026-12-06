"""Closed compiler invocation shared by the isolated runner and release checks."""
from __future__ import annotations

import json
import os
from pathlib import Path

from web_tools.editor_files import checked_directory, read_regular, scan_sources
from web_tools.package import digest
from web_tools.paths import atomic_write, canonical


def admin_directory(path):
    path = Path(path).absolute()
    existing = path
    while not existing.exists():
        existing = existing.parent
    checked_directory(existing)
    return path


def inventory_fingerprint(inventory):
    return digest(canonical(inventory))


def project_inventory(folder):
    return {name: {'sha256': digest(content), 'size': len(content)}
            for name, content in scan_sources(folder).items()}


def source_version(root, *, include_commit=False):
    web = Path(root) / 'web'
    inventory = project_inventory(web / 'src')
    inventory.update({'../commerce/' + name: entry for name, entry in project_inventory(web / 'commerce').items()})
    for name in ('package.json', 'package-lock.json', 'vite.config.ts', 'index.html', 'preview.html', 'application.html'):
        content = read_regular(web, name)
        inventory['../' + name] = {'sha256': digest(content), 'size': len(content)}
    return inventory_fingerprint(inventory), '1'


def require_toolchain(root):
    from web_tools.toolchain import resolve
    return resolve(root)


def compile_files(root, runtime, project, stage, *, build_id, instance_id, toolchain, run, output=None):
    """No default runner: production callers must supply OS isolation."""
    root, runtime, project, stage = map(Path, (root, runtime, project, stage))
    stage.mkdir(mode=0o700, parents=True, exist_ok=True)
    output = stage / 'files' if output is None else Path(output)
    web = root / 'web'
    environment = {'GIMNAST_UI_PROJECT': str(project), 'GIMNAST_UI_OUT': str(output),
                   'GIMNAST_VITE_CACHE': str(runtime / 'cache/vite'),
                   'GIMNAST_UI_BUILD': build_id, 'GIMNAST_UI_INSTANCE': instance_id}
    options = {'target': 'ES2022', 'module': 'ESNext', 'moduleResolution': 'Bundler',
               'jsx': 'react-jsx', 'strict': True, 'noEmit': True, 'skipLibCheck': True, 'resolveJsonModule': True,
               'lib': ['ES2022', 'DOM', 'DOM.Iterable'], 'allowImportingTsExtensions': True,
               'types': ['react', 'react-dom'], 'typeRoots': [str(web / 'node_modules/@types')],
               'paths': {'@gimnast/project': [str(project / 'App.tsx')],
                         '@gimnast/project-i18n': [str(project / 'i18n.ts' if (project / 'i18n.ts').is_file() else web / 'src/project-i18n.ts')],
                         '@gimnast/sdk': [str(web / 'src/sdk.ts')],
                         '@gimnast/preview': [str(web / 'src/preview-contract.ts')],
                         '@gimnast/project-preview': [str(project / 'preview.ts' if (project / 'preview.ts').is_file() else web / 'src/preview-empty.ts')],
                         '@gimnast/commerce': [str(web / 'commerce/App.tsx')],
                         'lucide-react': [str(web / 'node_modules/lucide-react')],
                         'react': [str(web / 'node_modules/@types/react')],
                         'react/*': [str(web / 'node_modules/@types/react/*')],
                         'react-dom/*': [str(web / 'node_modules/@types/react-dom/*')]}}
    atomic_write(stage / 'tsconfig.json', canonical({'compilerOptions': options,
                  'include': [str(web / 'src/**/*.ts'), str(web / 'src/**/*.tsx'),
                              str(project / '**/*.ts'), str(project / '**/*.tsx')]}))
    node, _ = toolchain
    commands = [[node, str(web / 'src/project-api.mjs'), str(project)],
                [node, str(web / 'node_modules/typescript/bin/tsc'), '--project', str(stage / 'tsconfig.json')],
                [node, str(web / 'node_modules/vite/bin/vite.js'), 'build', '--config', str(web / 'vite.config.ts')]]
    with (stage / 'build.log').open('wb') as log:
        for command in commands:
            result = run(command, cwd=web, env=environment, timeout=180, stdout=log, stderr=log)
            if result.returncode:
                log.flush()
                detail = (stage / 'build.log').read_bytes()[-4000:].decode('utf-8', errors='replace')
                raise ValueError('UI compilation failed: ' + detail)
