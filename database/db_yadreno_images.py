"""Request-bound Hub originals, Telegram confirmations and draft operation receipts."""
from __future__ import annotations

import hashlib
import json

from .connection import get_db
from .db_settings import YADRENO_ADMIN_API_KEY_SETTING, YADRENO_ADMIN_REQUEST_SETTING_PREFIX


def _binding(conn, key_id, request_id):
    credential = conn.execute('SELECT value FROM settings WHERE key=?', (YADRENO_ADMIN_API_KEY_SETTING,)).fetchone()
    if not credential or hashlib.sha256(credential[0].encode()).hexdigest() != key_id:
        return None, None
    key = f'{YADRENO_ADMIN_REQUEST_SETTING_PREFIX}:binding:{key_id}:{request_id}'
    row = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return key, json.loads(row[0]) if row else None


def get_image_binding(key_id, request_id):
    with get_db() as conn:
        return _binding(conn, key_id, request_id)[1]


def _save(conn, key, record):
    if record.get('active') or record.get('last') or record.get('image_delivery_pending'):
        conn.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(record, separators=(',', ':')), key))
    else:
        conn.execute('DELETE FROM settings WHERE key=?', (key,))


def record_final_images(key_id, request_id, descriptors):
    """Retain each original's first descriptor and acknowledgement across poll and latest."""
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        key, record = _binding(conn, key_id, request_id)
        if not record or not record.get('transfer', {}).get('images'):
            return {}
        files = record.setdefault('final_images', {})
        previous_count = len(files)
        telegram = record['transfer']['destination'] is not None
        for item in descriptors:
            files.setdefault(item['result_id'], {'image': item, 'state': 'pending' if telegram else 'available'})
        if len(files) != previous_count:
            if telegram:
                record['image_delivery_pending'] = True
            _save(conn, key, record)
        return files


def transition_image_delivery(key_id, request_id, file_id, expected, state, *, message_id=None):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        key, record = _binding(conn, key_id, request_id)
        item = (record or {}).get('final_images', {}).get(file_id)
        if not item or item['state'] != expected:
            return False
        item['state'] = state
        if message_id is not None:
            item['message_id'] = int(message_id)
        record['image_delivery_pending'] = any(
            value['state'] in {'pending', 'sending'} for value in record['final_images'].values())
        _save(conn, key, record)
        return True


def pending_image_requests(key_id):
    """A new task in the same lane cannot displace an unfinished document delivery."""
    prefix = f'{YADRENO_ADMIN_REQUEST_SETTING_PREFIX}:binding:{key_id}:'
    with get_db() as conn:
        rows = conn.execute('SELECT value FROM settings WHERE key GLOB ?', (prefix + '*',))
        return [record for row in rows if (record := json.loads(row[0])).get('image_delivery_pending')]


def store_stage_image_result(conn, key_id, request_id, call_id, fingerprint, result):
    """Save the read-back in the transaction which wins the draft CAS."""
    key, record = _binding(conn, key_id, request_id)
    if not record or not record.get('active') or not record.get('transfer', {}).get('images'):
        raise ValueError('image request is no longer active')
    record.setdefault('image_results', {})[call_id] = {'fingerprint': fingerprint, 'result': result}
    _save(conn, key, record)
