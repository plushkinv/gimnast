"""One working project, immutable source revisions and signed publications."""
from __future__ import annotations

import base64
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import uuid

from web_tools.build import inventory_fingerprint, project_inventory, source_version
from web_tools.editor_files import ASSET_EXTENSIONS, TEXT_EXTENSIONS, read_regular, scan_sources, source_name
from web_tools.package import (COMPATIBILITY, MAX_BYTES, MAX_FILES, create_package, digest,
                               signing_identity, strict_json, verify_package)
from web_tools.paths import PROJECT_ROOT, atomic_write, canonical, local_path, publication_lock


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{32}', value):
        raise ValueError('invalid web operation identity')
    return value


def _write_tree(folder, files):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES or sum(map(len, files.values())) > MAX_BYTES:
        raise ValueError('invalid project size')
    for name, content in files.items():
        atomic_write(local_path(folder, source_name(name), hidden=True), content)


def validate_project(files):
    from web_tools.dependencies import validate_dependencies
    validate_dependencies(files)
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES or sum(map(len, files.values())) > MAX_BYTES:
        raise ValueError('invalid project size')
    for name in files:
        source_name(name)
    if not {'App.tsx', 'project.json'} <= files.keys():
        raise ValueError('project requires App.tsx and project.json')
    declaration = strict_json(files['project.json'])
    if (not isinstance(declaration, dict) or set(declaration) - {'required_modules', 'backend'} != {'format_version', 'pages', 'scenarios'}
            or type(declaration['format_version']) is not int or declaration['format_version'] != 1):
        raise ValueError('invalid project declaration')
    if 'backend' in declaration and (not isinstance(declaration['backend'], str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,47}', declaration['backend'])):
        raise ValueError('invalid project backend')
    modules = declaration.get('required_modules', [])
    if not isinstance(modules, list) or len(modules) > 50 or any(not isinstance(item, str) for item in modules) or len(set(modules)) != len(modules):
        raise ValueError('invalid project module declaration')
    for category in ('pages', 'scenarios'):
        items = declaration[category]
        if not isinstance(items, list) or len(items) > 200:
            raise ValueError('invalid project navigation')
        ids = set()
        for item in items:
            if (not isinstance(item, dict) or set(item) not in ({'id', 'title', 'path', 'file'}, {'id', 'title_key', 'path', 'file'})
                    or any(not isinstance(value, str) or not value or len(value) > 240 for value in item.values())
                    or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', item['id']) or item['id'] in ids
                    or not item['path'].startswith('/') or item['path'].startswith('//')
                    or item['path'].startswith(('/api/', '/__gimnast__', '/__preview__', '/__ui__'))
                    or item['file'] not in files):
                raise ValueError('invalid project navigation entry')
            ids.add(item['id'])
    from web_tools.localization import validate_translations
    validate_translations(files, declaration)
    return declaration


def require_project_modules(sources):
    required = validate_project(sources).get('required_modules', [])
    if required:
        from web_api.modules import module_catalog
        available = {item['id'] for item in module_catalog() if item['enabled']}
        if not set(required) <= available:
            raise ValueError('required business module unavailable')


class ProjectStore:
    def __init__(self, root=PROJECT_ROOT):
        self.root = Path(root).absolute()
        self.runtime = local_path(self.root, 'web_runtime')
        self.project = local_path(self.root, 'ui_project')

    def _read(self, name, default=None):
        path = local_path(self.runtime, name)
        return strict_json(read_regular(self.runtime, name, maximum=2 * 1024 * 1024)) if path.exists() else default

    def _write(self, name, value):
        atomic_write(local_path(self.runtime, name), canonical(value))

    def state(self):
        return self._read('project-state.json', {'format_version': 1, 'enabled': False, 'published': None,
                                                'revision': None, 'candidate_id': None,
                                                'source_operation_id': None, 'receipts': {}})

    def revision(self):
        return inventory_fingerprint(project_inventory(self.project)) if self.project.exists() else None

    def inspect(self):
        state = self.state()
        result = {key: state[key] for key in ('enabled', 'published', 'candidate_id')}
        result.update(project_exists=self.project.exists(), revision=self.revision(), compatibility=COMPATIBILITY)
        if self.project.exists():
            from web_tools.localization import project_catalogs, navigation
            from database.requests import get_installation_locale
            sources = scan_sources(self.project)
            catalogs = project_catalogs(sources)
            result.update(files=project_inventory(self.project), navigation=navigation(validate_project(sources), catalogs, get_installation_locale()),
                          localization={'language': get_installation_locale(), 'catalogs': sorted(catalogs),
                                        'directory': 'locales/', 'helper': 'i18n.ts', 'translation_required': False})
        else:
            result.update(files={}, navigation={'format_version': 1, 'pages': [], 'scenarios': []})
        return result

    def dialog(self, installation_key, topic, *, new=False, expected=None):
        lane = digest(canonical([installation_key, topic]))
        with publication_lock(self.runtime):
            dialogs = self._read('dialogs.json', {})
            if expected is not None and dialogs.get(lane) != expected:
                return dialogs.get(lane)
            if new or lane not in dialogs:
                dialogs[lane] = uuid.uuid4().hex
                self._write('dialogs.json', dialogs)
            return dialogs[lane]

    def _source_snapshot(self, files):
        """Retain one immutable revision shared by every authoring dialogue."""
        validate_project(files)
        revision = inventory_fingerprint({name: {'sha256': digest(data), 'size': len(data)} for name, data in files.items()})
        folder = local_path(self.runtime, 'revisions/' + revision)
        if not folder.exists():
            stage = local_path(self.runtime, 'source-staging/' + uuid.uuid4().hex)
            try:
                _write_tree(stage, files)
                folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                stage.rename(folder)
            finally:
                self._remove_owned(stage)
        elif scan_sources(folder) != files:
            raise ValueError('corrupted source revision')
        return revision, folder

    def edit(self, expected_revision, *, name, content=None, delete=False):
        return self.edit_files(expected_revision, [{'path': name, 'content': content, 'delete': delete}])

    def edit_files(self, expected_revision, changes):
        """One CAS for interdependent inputs such as package/lock and route files."""
        if not isinstance(changes, list) or not 1 <= len(changes) <= 50:
            raise ValueError('invalid project edit batch')
        names = set()
        for change in changes:
            if not isinstance(change, dict) or set(change) != {'path', 'content', 'delete'}:
                raise ValueError('invalid project edit')
            name, content, delete = change['path'], change['content'], change['delete']
            source_name(name)
            if name in names or type(delete) is not bool or (delete and content is not None):
                raise ValueError('duplicate or invalid project edit')
            names.add(name)
            if not delete and (not isinstance(content, bytes) or len(content) > 10 * 1024 * 1024):
                raise ValueError('invalid project file content')
        with publication_lock(self.runtime):
            self.recover()
            if not self.project.exists() or expected_revision != self.revision():
                raise ValueError('project revision conflict')
            files = scan_sources(self.project)
            for change in changes:
                name = change['path']
                if change['delete']:
                    if name not in files:
                        raise ValueError('file does not exist')
                    del files[name]
                else:
                    files[name] = change['content']
            revision, _ = self._source_snapshot(files)
            if revision != expected_revision:
                state = self.state()
                self._promote(state, files, candidate_id=state['published'],
                              operation_id=uuid.uuid4().hex, operation_hash=None, record_receipt=False)
            return {'revision': revision}

    def write_asset(self, expected_revision, *, name, source_path):
        from bot.services.customizer_uploads import CustomizerUpload, open_upload
        from bot.services.temp_files import resolve_temp_relative_path
        if not name.startswith('assets/') or Path(name).suffix not in ASSET_EXTENSIONS:
            raise ValueError('assets require a supported destination under assets/')
        source = resolve_temp_relative_path(source_path)
        upload = CustomizerUpload(source, source.name)
        with open_upload(upload) as source:
            content = source.read(10 * 1024 * 1024 + 1)
        from web_tools.editor_files import validate_asset
        validate_asset(name, content)
        return self.edit(expected_revision, name=name, content=content)

    def build(self, expected_revision, *, dialog_id, backend_candidate_id=None):
        from web_tools.compiler_sandbox import compile_isolated
        from web_tools.application import bind_backend, write_metadata
        _identifier(dialog_id)
        # One lock binds the exact working tree to its isolated compilation.
        with publication_lock(self.runtime):
            self.recover()
            if not self.project.exists() or self.revision() != expected_revision:
                raise ValueError('project revision conflict')
            sources = scan_sources(self.project)
            backend = bind_backend(self, sources, backend_candidate_id)
            revision, source = self._source_snapshot(sources)
            build_id = uuid.uuid4().hex
            stage = local_path(self.runtime, f'candidates/{build_id}', directory=True)
            key, identity = signing_identity(self.runtime)
            compiler_revision = source_version(self.root)[0]
            compile_isolated(self.root, self.runtime, source, stage,
                             build_id=build_id, instance_id=identity['instance_id'])
            signed, archive = create_package(stage / 'files', key=key, identity=identity,
                                             build_id=build_id, revision=revision)
            _write_tree(stage / 'sources', sources)
            atomic_write(stage / 'package.zip', archive)
            write_metadata(self, f'candidates/{build_id}/candidate.json', {'dialog_id': dialog_id, 'revision': revision,
                         'base_publication': self.state()['published'], 'compiler_revision': compiler_revision, 'backend': backend})
            state = self.state()
            state['candidate_id'] = build_id
            self._write('project-state.json', state)
            return {'candidate_id': build_id, 'revision': revision, 'manifest': signed}

    def candidate(self, candidate_id):
        from web_tools.application import read_metadata
        candidate_id = _identifier(candidate_id)
        path = f'candidates/{candidate_id}'
        metadata = read_metadata(self, path + '/candidate.json')
        trust = self._read('identity.json')
        signed, files = verify_package(read_regular(self.runtime, path + '/package.zip'), trust)
        sources = scan_sources(local_path(self.runtime, path + '/sources'))
        revision = inventory_fingerprint({name: {'sha256': digest(value), 'size': len(value)} for name, value in sources.items()})
        validate_project(sources)
        from web_tools.localization import verify_metadata
        verify_metadata(sources, files)
        if signed['manifest']['build_id'] != candidate_id or signed['manifest']['revision'] != revision or metadata['revision'] != revision:
            raise ValueError('candidate/source revision mismatch')
        return metadata, signed, files, sources

    def _remove_owned(self, path):
        path = local_path(self.runtime, Path(path).relative_to(self.runtime).as_posix())
        if path.exists():
            shutil.rmtree(path)

    def recover(self):
        """Recover only this journal's source tree; never overwrite later edits."""
        journal = self._read('transaction.json')
        if journal is None:
            return
        transaction = local_path(self.runtime, 'transactions/' + _identifier(journal['operation_id']))
        state = self.state()
        accepted = (journal['operation_id'] in state['receipts']
                    or journal['operation_id'] == state.get('source_operation_id'))
        if not accepted:
            actual = self.revision()
            if actual not in {None, journal['before'], journal['after']}:
                raise ValueError('publication recovery conflicts with newer source edits')
            previous = transaction / 'previous'
            if previous.exists():
                if self.project.exists():
                    self.project.rename(transaction / 'rejected')
                previous.rename(self.project)
            elif journal['before'] is None and self.project.exists():
                self.project.rename(transaction / 'rejected')
        local_path(self.runtime, 'transaction.json').unlink()
        self._remove_owned(transaction)

    def _promote(self, state, sources, *, candidate_id, operation_id, operation_hash, enabled=None, record_receipt=True):
        before = self.revision()
        revision = inventory_fingerprint({name: {'sha256': digest(value), 'size': len(value)} for name, value in sources.items()})
        transaction = local_path(self.runtime, 'transactions/' + _identifier(operation_id), directory=True)
        _write_tree(transaction / 'next', sources)
        self._write('transaction.json', {'operation_id': operation_id, 'before': before, 'after': revision})
        try:
            if self.project.exists():
                self.project.rename(transaction / 'previous')
            (transaction / 'next').rename(self.project)
            result = {'published': candidate_id, 'revision': revision, 'operation_id': operation_id}
            state.update(published=candidate_id, revision=revision)
            if enabled is not None:
                state['enabled'] = enabled
            if record_receipt:
                state['candidate_id'] = candidate_id
                state['receipts'][operation_id] = {'fingerprint': operation_hash, 'result': result}
            else:
                state['candidate_id'] = None
                state['source_operation_id'] = operation_id
            self._write('project-state.json', state)
        finally:
            self.recover()
        return result

    def _receipt(self, state, operation_id, fingerprint):
        _identifier(operation_id)
        receipt = state['receipts'].get(operation_id)
        if receipt:
            if receipt['fingerprint'] != fingerprint:
                raise ValueError('operation identity reused for different input')
            return receipt['result']

    def publish(self, candidate_id, expected_revision, operation_id, *, actor_id=None):
        from web_tools.application import require_backend
        fingerprint = digest(canonical(['publish', candidate_id, expected_revision]))
        with publication_lock(self.runtime):
            self.recover()
            state = self.state()
            previous = self._receipt(state, operation_id, fingerprint)
            if previous:
                return previous
            metadata, signed, files, sources = self.candidate(candidate_id)
            require_project_modules(sources)
            self._require_publication(metadata, expected_revision)
            binding = metadata['backend']
            if not binding or not binding['backend_candidate_id']:
                require_backend(self, binding)
                return self._promote(state, sources, candidate_id=candidate_id, operation_id=operation_id,
                                     operation_hash=fingerprint)
            if actor_id is not None:
                from bot.services.authorization import require_permission
                require_permission(actor_id, 'core.extensions.manage')
            require_backend(self, binding, before_activation=True)
        # Maintenance snapshots take the publication lock themselves.
        from bot.services.customization_maintenance import schedule_customization_maintenance
        return schedule_customization_maintenance('application', {'candidate_id': candidate_id,
            'expected_revision': expected_revision, 'operation_id': operation_id}, project_root=self.root, admin_id=actor_id)

    def _require_publication(self, metadata, expected_revision):
        if (metadata['revision'] != expected_revision or self.revision() != expected_revision
                or self.state()['published'] != metadata['base_publication']
                or metadata['compiler_revision'] != source_version(self.root)[0]):
            raise ValueError('publication conflicts with newer changes')

    def rollback(self, candidate_id, expected_revision, expected_publication, operation_id):
        from web_tools.application import require_backend
        fingerprint = digest(canonical(['rollback', candidate_id, expected_revision, expected_publication]))
        with publication_lock(self.runtime):
            self.recover()
            state = self.state()
            previous = self._receipt(state, operation_id, fingerprint)
            if previous:
                return previous
            if self.revision() != expected_revision or state['published'] != expected_publication:
                raise ValueError('rollback conflicts with newer changes')
            metadata, _, _, sources = self.candidate(candidate_id)
            require_backend(self, metadata['backend'])
            return self._promote(state, sources, candidate_id=candidate_id, operation_id=operation_id,
                                 operation_hash=fingerprint)

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('Mini App enabled must be boolean')
        with publication_lock(self.runtime):
            self.recover()
            state = self.state()
            state['enabled'] = enabled
            self._write('project-state.json', state)
        return {'enabled': enabled}

    def install(self, package, *, expected_revision, expected_publication, operation_id, enabled=True):
        """Apply an explicitly selected portable project under outer maintenance."""
        from web_tools.distribution import unpack
        from web_tools.application import bind_backend, write_metadata
        sources, files = unpack(package)
        backend = bind_backend(self, sources, installed=True)
        require_project_modules(sources)
        fingerprint = digest(canonical(['install', package, expected_revision, expected_publication, enabled]))
        with publication_lock(self.runtime):
            self.recover()
            state = self.state()
            previous = self._receipt(state, operation_id, fingerprint)
            if previous:
                return previous
            if self.revision() != expected_revision or state['published'] != expected_publication:
                raise ValueError('project installation conflicts with newer changes')
            build_id = uuid.uuid4().hex
            stage = local_path(self.runtime, f'candidates/{build_id}', directory=True)
            _write_tree(stage / 'files', files)
            _write_tree(stage / 'sources', sources)
            revision = inventory_fingerprint(project_inventory(stage / 'sources'))
            key, identity = signing_identity(self.runtime)
            signed, archive = create_package(stage / 'files', key=key, identity=identity, build_id=build_id, revision=revision)
            atomic_write(stage / 'package.zip', archive)
            write_metadata(self, f'candidates/{build_id}/candidate.json', {'dialog_id': None, 'revision': revision,
                         'base_publication': expected_publication,
                         'compiler_revision': source_version(self.root)[0], 'backend': backend})
            return self._promote(state, sources, candidate_id=build_id, operation_id=operation_id,
                                 operation_hash=fingerprint, enabled=enabled)

    def create_empty(self, operation_id, *, enabled=False):
        from web_tools.distribution import blank_package
        return self.install(blank_package(self.root), expected_revision=None, expected_publication=None,
                            operation_id=operation_id, enabled=enabled)


def mini_app_url(root=PROJECT_ROOT):
    from web_api.settings import load_settings
    settings = load_settings(root)
    state = ProjectStore(root).state()
    if settings.enabled and settings.ready and state['enabled'] and state['published']:
        return settings.origin + '/'
    return None
