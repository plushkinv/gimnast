"""Narrow web operations for the common, authenticated customization tools."""
from __future__ import annotations

from pathlib import Path

from web_tools.editor_files import TEXT_EXTENSIONS, read_regular
from web_tools.package import digest
from web_tools.project import ProjectStore

OPERATIONS = ('web.project.create', 'web.mini_app.set', 'web.file.write', 'web.file.delete',
              'web.files.update', 'web.asset.write', 'web.backend.prepare', 'web.build', 'web.publish', 'web.rollback')


def context_for_topic(topic, *, target=None):
    from database.requests import get_yadreno_admin_installation_key_id
    store = ProjectStore()
    dialog_id = store.dialog(get_yadreno_admin_installation_key_id(), topic)
    result = {'dialog_id': dialog_id, 'topic_id': topic}
    if target is not None:
        navigation = store.inspect()['navigation']
        found = [item for category in ('pages', 'scenarios') for item in navigation[category] if item['id'] == target]
        if target and len(found) != 1:
            raise ValueError('unknown or ambiguous project target')
        result['target'] = found[0] if found else None
    return result


def inspect(args, context, *, root=None):
    if set(args) - {'scope', 'key', 'cursor', 'limit', 'section'}:
        raise ValueError('unknown project inspection fields')
    if 'section' in args and args.get('scope') != 'web.application':
        raise ValueError('section belongs to application inspection')
    store = ProjectStore() if root is None else ProjectStore(root)
    state = store.inspect()
    if args.get('scope') == 'web.application':
        from web_tools.application import checked_backend
        if args.get('key'):
            prepared, _ = checked_backend(store, args['key'])
            description = prepared['report']['checks']['isolated_runtime']['application']
        else:
            from bot.extensions.application_contract import describe_application
            backend = state['navigation'].get('backend')
            description = describe_application(backend) if backend else None
        result = {'working_revision': state['revision'], 'candidate_id': state['candidate_id'],
                  'published': state['published'], 'backend_candidate_id': args.get('key'),
                  'candidate': store.candidate(state['candidate_id'])[0] if state['candidate_id'] else None}
        section = args.get('section', 'summary')
        if section not in {'summary', 'contract', 'routes', 'models', 'entities', 'files'}:
            raise ValueError('unknown application inspection section')
        if description is None:
            return {**result, 'application': None}
        if section == 'summary':
            return {**result, 'application': {key: value for key, value in description.items()
                     if key not in {'source_files', 'routes', 'openapi', 'tables'}}}
        if section == 'contract':
            return {**result, 'openapi': description['openapi']}
        items = {'routes': [{**route, 'schema': description['openapi'].get('paths', {}).get(route['path'], {})} for route in description['routes']],
                 'models': [{'name': name, 'schema': schema} for name, schema in sorted(description['openapi'].get('components', {}).get('schemas', {}).items())],
                 'entities': description['tables'], 'files': description['source_files']}[section]
        cursor, limit = args.get('cursor', 0), args.get('limit', 25)
        if type(cursor) is not int or cursor < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('invalid application inspection pagination')
        return {**result, 'section': section, 'items': items[cursor:cursor + limit], 'total': len(items),
                'next_cursor': cursor + limit if cursor + limit < len(items) else None}
    if args.get('scope') == 'web.file':
        name = args.get('key')
        if not isinstance(name, str) or Path(name).suffix not in TEXT_EXTENSIONS:
            raise ValueError('file inspection requires a text source path')
        folder = store.project
        state = {'path': name, 'content': read_regular(folder, name, maximum=65536).decode('utf-8'),
                 'revision': state['revision']}
    else:
        cursor, limit = args.get('cursor', 0), args.get('limit', 25)
        if type(cursor) is not int or cursor < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('invalid project inspection pagination')
        names = sorted(state['files'])
        state.update(files={name: state['files'][name] for name in names[cursor:cursor + limit]},
                     total_files=len(names), next_cursor=cursor + limit if cursor + limit < len(names) else None)
    return state


def apply(args, execution, context, *, root=None):
    store = ProjectStore() if root is None else ProjectStore(root)
    operation = args['operation']
    fields = {
        'web.project.create': {'enabled'}, 'web.mini_app.set': {'enabled'},
        'web.file.write': {'path', 'content', 'expected_revision'},
        'web.file.delete': {'path', 'expected_revision'},
        'web.files.update': {'changes', 'expected_revision'},
        'web.asset.write': {'path', 'source_path', 'expected_revision'},
        'web.backend.prepare': {'candidate_path', 'allow_live_requests'},
        'web.build': {'expected_revision', 'backend_candidate_id'}, 'web.publish': {'candidate_id', 'expected_revision'},
        'web.rollback': {'candidate_id', 'expected_revision', 'expected_publication'},
    }
    if operation not in fields or set(args) - fields[operation] - {'operation'}:
        raise ValueError('unsupported web operation or arguments')
    operation_id = digest(execution.request_id.encode())[:32]
    if operation == 'web.project.create':
        return store.create_empty(operation_id, enabled=args.get('enabled', False))
    if operation == 'web.mini_app.set':
        return store.set_enabled(args['enabled'])
    if operation == 'web.rollback':
        return store.rollback(args['candidate_id'], args['expected_revision'], args['expected_publication'], operation_id)
    if not context or context.get('topic_id') not in {1001, 1002, 1004}:
        raise ValueError('web editing requires a trusted dialog binding')
    if operation == 'web.build':
        return store.build(args['expected_revision'], dialog_id=context['dialog_id'], backend_candidate_id=args.get('backend_candidate_id'))
    if operation == 'web.backend.prepare':
        from bot.services.authorization import require_permission
        require_permission(execution.require_actor(), 'core.extensions.manage')
        from web_tools.application import prepare_backend
        return prepare_backend(store, args['candidate_path'], allow_live_requests=args.get('allow_live_requests', False))
    if operation == 'web.publish':
        return store.publish(args['candidate_id'], args['expected_revision'], operation_id, actor_id=execution.actor_id)
    if operation == 'web.asset.write':
        if args['source_path'] not in context.get('source_paths', ()):
            raise ValueError('asset source is not bound to this task')
        return store.write_asset(args['expected_revision'], name=args['path'], source_path=args['source_path'])
    if operation == 'web.files.update':
        values = args['changes']
        if not isinstance(values, list) or not 1 <= len(values) <= 50:
            raise ValueError('invalid file edit batch')
        changes = []
        for value in values:
            if not isinstance(value, dict) or set(value) not in ({'path', 'content'}, {'path', 'delete'}):
                raise ValueError('invalid file edit')
            name = value['path']
            if not isinstance(name, str) or Path(name).suffix not in TEXT_EXTENSIONS:
                raise ValueError('batch edits require text sources')
            if 'content' in value and not isinstance(value['content'], str) or 'delete' in value and value['delete'] is not True:
                raise ValueError('invalid text edit content')
            changes.append({'path': name, 'content': value['content'].encode() if 'content' in value else None, 'delete': 'delete' in value})
        return store.edit_files(args['expected_revision'], changes)
    name = args['path']
    if not isinstance(name, str) or Path(name).suffix not in TEXT_EXTENSIONS:
        raise ValueError('text operations require a text source path')
    if operation == 'web.file.write':
        if not isinstance(args['content'], str):
            raise ValueError('file content must be UTF-8 text')
        return store.edit(args['expected_revision'], name=name, content=args['content'].encode())
    return store.edit(args['expected_revision'], name=name, delete=True)


def replace(args, context):
    if set(args) - {'scope', 'path', 'find', 'replace', 'expected_revision', 'expected_count', 'preview'}:
        raise ValueError('unknown replacement fields')
    if args.get('scope') != 'web.file' or not context:
        raise ValueError('replacement requires a bound web source')
    store = ProjectStore()
    if store.revision() != args['expected_revision']:
        raise ValueError('project revision conflict')
    name, old, new = args.get('path'), args.get('find'), args.get('replace')
    if not isinstance(name, str) or Path(name).suffix not in TEXT_EXTENSIONS or not isinstance(old, str) or not old or not isinstance(new, str):
        raise ValueError('replacement requires a literal text pair')
    original = read_regular(store.project, name, maximum=65536).decode('utf-8')
    count = original.count(old)
    if type(args.get('expected_count')) is not int or count != args['expected_count'] or count < 1:
        raise ValueError('replacement count conflict')
    replacement = original.replace(old, new)
    if args.get('preview', True) is True:
        return {'path': name, 'content': replacement, 'count': count, 'revision': args['expected_revision']}
    if args.get('preview') is not False:
        raise ValueError('preview must be boolean')
    return store.edit(args['expected_revision'], name=name, content=replacement.encode())
