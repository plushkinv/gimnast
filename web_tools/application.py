"""Bind checked UI/Python artifacts to existing extension maintenance."""
from __future__ import annotations

import base64
from pathlib import Path
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from web_tools.editor_files import read_regular
from web_tools.package import digest, signing_identity, strict_json
from web_tools.paths import atomic_write, canonical, local_path, publication_lock


def write_metadata(store, path, value):
    key, _ = signing_identity(store.runtime)
    store._write(path, {'value': value, 'signature': base64.b64encode(key.sign(canonical([path, value]))).decode()})


def read_metadata(store, path):
    envelope = store._read(path)
    if not isinstance(envelope, dict) or set(envelope) != {'value', 'signature'}:
        raise ValueError('invalid application metadata')
    trust = store._read('identity.json')
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(trust['public_key'], validate=True)).verify(
            base64.b64decode(envelope['signature'], validate=True), canonical([path, envelope['value']]))
    except Exception:
        raise ValueError('application metadata signature mismatch') from None
    return envelope['value']


def active_state(root):
    from bot.application.python_environment import active_environment
    from bot.extensions.candidates import _load_active_extension_source
    from database.requests import list_extension_installations
    extensions = {}
    for item in list_extension_installations():
        if item['status'] not in {'enabled', 'pending'}:
            continue
        if _load_active_extension_source(item['extension_id']).fingerprint != item['active_fingerprint']:
            raise ValueError('active extension source differs from accepted state')
        extensions[item['extension_id']] = {'fingerprint': item['active_fingerprint'], 'status': item['status']}
    return {'environment': active_environment(root), 'extensions': extensions}


def prepare_backend(store, candidate_path, *, allow_live_requests=False):
    from bot.extensions import candidates
    from bot.extensions.manifest import load_extension_source
    from web_tools.project import _identifier

    path = candidates._candidate_path(candidate_path)
    source = load_extension_source(path)
    backend = store.inspect()['navigation'].get('backend')
    if source.manifest.extension_id != backend:
        raise ValueError('candidate must match the project backend')
    before = active_state(store.root)
    report = candidates.validate_extension_candidate(path, allow_live_requests=allow_live_requests)
    if not report.ok:
        return {'ok': False, 'report': report.to_dict()}
    if active_state(store.root) != before or load_extension_source(path).fingerprint != report.fingerprint:
        raise ValueError('backend changed during validation')
    identity = _identifier(uuid.uuid4().hex)
    with publication_lock(store.runtime):
        folder = local_path(store.runtime, 'candidates/' + identity + '/backend/' + source.path.name, directory=source.kind == 'package')
        if source.kind == 'package':
            for name in source.files:
                atomic_write(local_path(folder, name, hidden=True), read_regular(source.path, name))
        else:
            for name in source.files:
                atomic_write(local_path(folder.parent, name, hidden=True), read_regular(source.path.parent, name))
        if load_extension_source(folder).fingerprint != report.fingerprint:
            raise ValueError('backend changed while snapshotting')
        from bot.application.python_environment import export_environment
        export_environment(store.root, local_path(store.runtime, 'candidates/' + identity + '/python'),
                           reference=report.checks['python_dependencies']['environment'])
        value = {'source_name': source.path.name, 'base': before, 'report': report.to_dict()}
        write_metadata(store, 'candidates/' + identity + '/backend.json', value)
    return {'ok': True, 'backend_candidate_id': identity,
            'application': report.checks['isolated_runtime']['application'],
            'environment': report.checks['python_dependencies']['environment']}


def checked_backend(store, identity):
    from bot.extensions.manifest import load_extension_source
    from web_tools.project import _identifier
    identity = _identifier(identity)
    value = read_metadata(store, 'candidates/' + identity + '/backend.json')
    path = local_path(store.runtime, 'candidates/' + identity + '/backend/' + value['source_name'])
    source = load_extension_source(path)
    if source.fingerprint != value['report']['fingerprint']:
        raise ValueError('checked backend source changed')
    return value, path


def bind_backend(store, sources, backend_candidate_id=None, *, installed=False):
    from bot.extensions import candidates
    from bot.extensions.application_contract import describe_application
    from web_tools.project import validate_project
    backend = validate_project(sources).get('backend')
    if not backend:
        if backend_candidate_id:
            raise ValueError('project has no backend declaration')
        return None
    if 'openapi.json' not in sources or 'api.generated.ts' not in sources:
        raise ValueError('backend projects require generated openapi.json and api.generated.ts')
    schema = strict_json(sources['openapi.json'])
    base = active_state(store.root)
    if backend_candidate_id:
        prepared, _ = checked_backend(store, backend_candidate_id)
        report = prepared['report']
        description = report['checks']['isolated_runtime']['application']
        if prepared['base'] != base or report['extension_id'] != backend:
            raise ValueError('checked backend conflicts with current installation')
        environment = report['checks']['python_dependencies']['environment']
    elif installed:
        source = candidates._load_active_extension_source(backend)
        description = {'extension_id': backend, 'fingerprint': source.fingerprint,
                       'version': source.manifest.version, 'openapi': schema}
        environment = base['environment']
    else:
        description = describe_application(backend)
        environment = base['environment']
        if base['extensions'].get(backend, {}).get('fingerprint') != description['fingerprint']:
            raise ValueError('running backend differs from installed source')
    if canonical(schema) != canonical(description['openapi']):
        raise ValueError('frontend OpenAPI differs from checked Python routes; regenerate the client')
    return {'extension_id': backend, 'fingerprint': description['fingerprint'],
            'version': description['version'], 'contract_hash': digest(canonical(schema)),
            'environment': environment, 'base': base, 'backend_candidate_id': backend_candidate_id}


def require_backend(store, binding, *, before_activation=False, runtime=False):
    if binding is None:
        return
    state = active_state(store.root)
    if before_activation:
        if state != binding['base']:
            raise ValueError('application backend base changed')
        return
    actual = state['extensions'].get(binding['extension_id'], {})
    if actual.get('fingerprint') != binding['fingerprint'] or actual.get('status') != 'enabled' or state['environment'] != binding['environment']:
        raise ValueError('published frontend/backend versions differ')
    from bot.extensions.candidates import _load_active_extension_source
    if _load_active_extension_source(binding['extension_id']).fingerprint != binding['fingerprint']:
        raise ValueError('application source changed outside publication')
    if runtime:
        from bot.extensions.application_contract import describe_application
        current = describe_application(binding['extension_id'])
        if current['fingerprint'] != binding['fingerprint'] or digest(canonical(current['openapi'])) != binding['contract_hash']:
            raise ValueError('loaded application contract differs from publication')


def activate_application(*, candidate_id, expected_revision, operation_id, project_root=None):
    """Called only by detached maintenance while both runtimes are stopped."""
    from bot.extensions import candidates
    from web_tools.project import ProjectStore, require_project_modules
    store = ProjectStore() if project_root is None else ProjectStore(project_root)
    with publication_lock(store.runtime):
        store.recover()
        metadata, _, _, sources = store.candidate(candidate_id)
        store._require_publication(metadata, expected_revision)
        require_project_modules(sources)
        binding = metadata['backend']
        require_backend(store, binding, before_activation=True)
        prepared, path = checked_backend(store, binding['backend_candidate_id'])
        report = candidates.ExtensionCandidateReport(**prepared['report'])
        if report.extension_id != binding['extension_id'] or report.fingerprint != binding['fingerprint'] or report.checks['python_dependencies']['environment'] != binding['environment']:
            raise ValueError('backend artifact differs from checked application binding')
        from bot.application.python_environment import restore_environment
        environment = local_path(store.runtime, 'candidates/' + binding['backend_candidate_id'] + '/python')
        if strict_json(read_regular(environment, 'active.json')) != report.checks['python_dependencies']['environment']:
            raise ValueError('checked backend environment identity differs')
        restore_environment(store.root, environment, activate=False)
        applied = candidates._stage_validated_candidate(path, report, allow_live_requests=True)
        if not applied.get('ok'):
            raise ValueError('checked backend could not be activated')
        result = store._promote(store.state(), sources, candidate_id=candidate_id,
            operation_id=operation_id, operation_hash=digest(canonical(['publish', candidate_id, expected_revision])))
        return {**result, 'ok': True, 'required_extensions': [{'extension_id': binding['extension_id'],
                 'fingerprint': binding['fingerprint'], 'allow_disabled': False}]}


def _refresh_environment(store, candidate_id, metadata, files, sources):
    """Requalify unchanged published code during the managed core startup gate."""
    from bot.application.python_environment import active_environment, verify_environment
    from bot.extensions.application_contract import describe_application
    from web_tools.package import create_package
    from web_tools.project import _write_tree
    binding = metadata['backend']
    environment = active_environment(store.root)
    if not binding or environment == binding['environment']:
        return metadata
    if environment is None:
        raise ValueError('managed update requires a verified Python environment')
    verify_environment(store.root, environment)
    current = describe_application(binding['extension_id'])
    if current['fingerprint'] != binding['fingerprint'] or digest(canonical(current['openapi'])) != binding['contract_hash']:
        raise ValueError('platform update changed the published application contract')
    replacement = {**binding, 'environment': environment, 'base': active_state(store.root), 'backend_candidate_id': None}
    require_backend(store, replacement, runtime=True)
    # Keep the original candidate and publication receipt immutable. Assets and
    # authored sources remain byte-identical; unpublished working edits survive.
    identity = uuid.uuid4().hex
    stage = local_path(store.runtime, 'candidates/' + identity, directory=True)
    _write_tree(stage / 'files', files)
    _write_tree(stage / 'sources', sources)
    key, installation = signing_identity(store.runtime)
    _, package = create_package(stage / 'files', key=key, identity=installation,
                                build_id=identity, revision=metadata['revision'])
    atomic_write(stage / 'package.zip', package)
    updated = {**metadata, 'backend': replacement, 'base_publication': candidate_id, 'dialog_id': None}
    write_metadata(store, 'candidates/' + identity + '/candidate.json', updated)
    state = store.state()
    state['published'] = identity
    state['candidate_id'] = identity if state['candidate_id'] == candidate_id else None
    state['receipts'][identity] = {'fingerprint': digest(canonical(['environment', candidate_id, environment])),
        'result': {'published': identity, 'revision': metadata['revision'], 'operation_id': identity}}
    store._write('project-state.json', state)
    return updated


def verify_runtime(root, *, refresh_environment=False):
    from web_tools.project import ProjectStore
    store = ProjectStore(root)
    if not store.state()['published']:
        return
    # Both runtimes serialize requalification before either can acknowledge
    # readiness. The existing full snapshot restores this pointer on failure.
    with publication_lock(store.runtime):
        candidate_id = store.state()['published']
        if candidate_id:
            metadata, _, files, sources = store.candidate(candidate_id)
            if refresh_environment:
                metadata = _refresh_environment(store, candidate_id, metadata, files, sources)
            require_backend(store, metadata['backend'], runtime=True)


def publication_status(root, candidate_id):
    """Project the existing service receipt without adding a deployment queue."""
    if not candidate_id:
        return None
    from bot.services import update_rollback as maintenance
    for path in sorted(maintenance._pre_update_root(Path(root)).glob('*/' + maintenance.SERVICE_REQUEST_FILENAME), reverse=True):
        request = maintenance._load_json(path)
        if request.get('customization_operation') != 'application' or request.get('arguments', {}).get('candidate_id') != candidate_id:
            continue
        result = request.get('maintenance_result')
        return {'request_id': request['snapshot_id'], 'candidate_id': candidate_id,
                'status': ('succeeded' if result['success'] else 'rolled_back') if result and request.get('maintenance_phase') == 'accepted' else request['status'],
                'error_code': request.get('maintenance_error')}
