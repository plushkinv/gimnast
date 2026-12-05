"""Addressed literal replacement with a preview and a compare-and-set save."""
from __future__ import annotations

import hashlib

from bot.services.authorization import require_permission
from database.requests import apply_page_custom_patch, get_page_variant


def replace_page_text(args, execution):
    require_permission(execution.require_actor(), 'core.customization.manage')
    if set(args) - {'scope', 'page_key', 'locale', 'variant_key', 'find', 'replace',
                    'expected_count', 'expected_sha256', 'preview'} or args.get('scope') != 'page':
        raise ValueError('unsupported native replacement address')
    key = args.get('page_key')
    locale, variant = args.get('locale'), args.get('variant_key', 'default')
    row = get_page_variant(key, locale=locale, variant_key=variant, include_disabled=True)
    if row is None:
        raise ValueError('unknown page variant')
    locale, variant = row['locale'], row['variant_key']
    text = row['text_custom'] if row['text_custom'] is not None else row['text_default'] or ''
    checksum = hashlib.sha256(text.encode()).hexdigest()
    if args.get('expected_sha256') != checksum:
        raise ValueError('page text revision conflict')
    old, new = args.get('find'), args.get('replace')
    if not isinstance(old, str) or not old or not isinstance(new, str):
        raise ValueError('literal replacement strings required')
    count = text.count(old)
    if type(args.get('expected_count')) is not int or count != args['expected_count'] or count < 1:
        raise ValueError('replacement count conflict')
    result = text.replace(old, new)
    if type(args.get('preview', True)) is not bool:
        raise ValueError('preview must be boolean')
    if args.get('preview', True):
        return {'page_key': key, 'locale': locale, 'variant_key': variant, 'text': result,
                'matches': count, 'sha256': checksum, 'changed': False}
    from bot.services.yadreno_admin_customization_tools import create_bot_database_backup
    backup = create_bot_database_backup()
    apply_page_custom_patch(key, {'text_custom': result}, locale=locale, variant_key=variant, expected_text=text)
    return {'page_key': key, 'matches': count, 'sha256': hashlib.sha256(result.encode()).hexdigest(),
            'changed': True, 'backup_path': str(backup)}
