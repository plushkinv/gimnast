"""Portable source/build pairs; destination installations create their own signature."""
from __future__ import annotations

import base64
from pathlib import Path

from web_tools.build import inventory_fingerprint, project_inventory, source_version
from web_tools.editor_files import read_regular, scan_sources, source_name
from web_tools.package import COMPATIBILITY, MAX_BYTES, MAX_FILES, asset_name, digest, file_inventory, strict_json
from web_tools.paths import PROJECT_ROOT, atomic_write, canonical, local_path
from web_tools.project import validate_project


def portable(sources, files):
    return {'format_version': 1, 'compatibility': COMPATIBILITY,
            'sources': {name: base64.b64encode(data).decode() for name, data in sources.items()},
            'files': {name: base64.b64encode(data).decode() for name, data in files.items()}}


def unpack(package):
    if (not isinstance(package, dict) or set(package) != {'format_version', 'compatibility', 'sources', 'files'}
            or type(package['format_version']) is not int or package['format_version'] != 1
            or canonical(package['compatibility']) != canonical(COMPATIBILITY)):
        raise ValueError('incompatible portable web project')
    result = []
    total = 0
    for group in ('sources', 'files'):
        values = package[group]
        if not isinstance(values, dict) or not 1 <= len(values) <= MAX_FILES:
            raise ValueError('invalid portable web inventory')
        decoded = {}
        for name, encoded in values.items():
            (source_name if group == 'sources' else asset_name)(name)
            if not isinstance(encoded, str) or len(encoded) > MAX_BYTES * 2:
                raise ValueError('invalid portable web file')
            content = base64.b64decode(encoded, validate=True)
            total += len(content)
            if total > MAX_BYTES:
                raise ValueError('portable web project exceeds limits')
            decoded[name] = content
        result.append(decoded)
    sources, files = result
    validate_project(sources)
    if not {'index.html', 'preview.html', 'application.html'} <= files.keys():
        raise ValueError('portable web build is incomplete')
    from web_tools.localization import verify_metadata
    verify_metadata(sources, files)
    return sources, files


def release_manifest(root=PROJECT_ROOT, *, project="blank"):
    if project not in {"blank", "commerce", "application"}:
        raise ValueError("unknown release project")
    root = Path(root)
    source = 'scaffold' if project == 'blank' else project
    build = 'prebuilt' if project == 'blank' else 'prebuilt-' + project
    manifest = {'format_version': 1, 'compatibility': COMPATIBILITY, 'compiler_revision': source_version(root)[0],
                'source_revision': inventory_fingerprint(project_inventory(root / ('web/' + source))),
                'files': file_inventory(root / ('web/' + build))}
    atomic_write(root / ('web/' + build + '-manifest.json'), canonical(manifest), mode=0o644)
    return manifest


def verify_release(root=PROJECT_ROOT, *, project="blank"):
    if project not in {"blank", "commerce", "application"}:
        raise ValueError("unknown release project")
    root = Path(root)
    source = 'scaffold' if project == 'blank' else project
    build = 'prebuilt' if project == 'blank' else 'prebuilt-' + project
    value = strict_json(read_regular(root, 'web/' + build + '-manifest.json'))
    if (set(value) != {'format_version', 'compatibility', 'compiler_revision', 'source_revision', 'files'}
            or type(value['format_version']) is not int or value['format_version'] != 1 or canonical(value['compatibility']) != canonical(COMPATIBILITY)
            or value['compiler_revision'] != source_version(root)[0]
            or value['source_revision'] != inventory_fingerprint(project_inventory(root / ('web/' + source)))
            or value['files'] != file_inventory(root / ('web/' + build))):
        raise ValueError('release interface does not match its source/inventory')
    return value


def blank_package(root=PROJECT_ROOT):
    manifest = verify_release(root)
    root = Path(root)
    return portable(scan_sources(root / 'web/scaffold'),
                    {name: read_regular(root / 'web/prebuilt', name) for name in manifest['files']})


def commerce_package(root=PROJECT_ROOT):
    manifest = verify_release(root, project="commerce")
    root = Path(root)
    return portable(scan_sources(root / 'web/commerce'),
                    {name: read_regular(root / 'web/prebuilt-commerce', name) for name in manifest['files']})


def application_package(root=PROJECT_ROOT):
    manifest = verify_release(root, project='application')
    root = Path(root)
    return portable(scan_sources(root / 'web/application'),
                    {name: read_regular(root / 'web/prebuilt-application', name) for name in manifest['files']})


def export_project(root=PROJECT_ROOT):
    from web_tools.paths import publication_lock
    from web_tools.project import ProjectStore
    store = ProjectStore(root)
    with publication_lock(store.runtime):
        store.recover()
        state = store.state()
        if not store.project.exists():
            return None
        if not state['published']:
            raise ValueError('publish the project before exporting its prepared interface')
        metadata, _, files, sources = store.candidate(state['published'])
        if store.revision() != metadata['revision']:
            raise ValueError('publish pending source changes before exporting the project')
        return portable(sources, files)


def check_installation_inputs(root=PROJECT_ROOT):
    """Base installation validates delivered artifacts without building a product."""
    verify_release(root)
    verify_release(root, project="commerce")
    verify_release(root, project="application")
    from bot.services.bot_templates import load_template, TEMPLATES_DIR
    for path in sorted(TEMPLATES_DIR.glob('*.json')):
        package = load_template(path.stem, language='ru')
        if 'web' in package:
            unpack(package['web'])
    return {'ready': True, 'service_interface': True}


if __name__ == '__main__':
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('verify', 'manifest'))
    parser.add_argument('--project', choices=('blank', 'commerce', 'application'), default='blank')
    args = parser.parse_args()
    print(json.dumps(release_manifest(project=args.project) if args.action == 'manifest' else check_installation_inputs()))
