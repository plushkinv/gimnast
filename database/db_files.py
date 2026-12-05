"""Shared file metadata and retention, separate from domain-specific bindings."""

from __future__ import annotations

import os
import time
from pathlib import Path

from .connection import get_db
from .file_storage import file_path, file_store_root, verify_file_content


ASSET_SQL = """EXISTS (SELECT 1 FROM product_groups WHERE media_file_id = 'app-file:' || file.file_id)
    OR EXISTS (SELECT 1 FROM products WHERE media_file_id = 'app-file:' || file.file_id)
    OR EXISTS (SELECT 1 FROM settings WHERE
        (key = 'broadcast_message' OR key LIKE 'broadcast_editor_stage:account:%')
        AND CASE WHEN json_valid(value) THEN coalesce(json_extract(value, '$.photo_file_id'),
            json_extract(value, '$.content.photo_file_id')) END = 'app-file:' || file.file_id)
    OR EXISTS (SELECT 1 FROM broadcast_runs WHERE
        json_extract(content_json, '$.photo_file_id') = 'app-file:' || file.file_id)"""

UNBOUND_SQL = """NOT EXISTS (SELECT 1 FROM form_attachments AS form
    WHERE form.attachment_id = file.file_id AND form.bound_answer_id IS NOT NULL)
    AND NOT EXISTS (SELECT 1 FROM support_message_files AS support WHERE support.file_id = file.file_id)
    AND NOT EXISTS (SELECT 1 FROM workflow_run_files AS workflow WHERE workflow.file_id = file.file_id)
    AND NOT EXISTS (SELECT 1 FROM extension_file_links AS extension WHERE extension.file_id = file.file_id)
    AND NOT (""" + ASSET_SQL + ')'


def get_asset_file_record(reference):
    """Resolve only a retained, server-bound media asset, never an arbitrary upload."""
    if not isinstance(reference, str) or not reference.startswith('app-file:'):
        return None
    with get_db() as conn:
        row = conn.execute(f'SELECT * FROM application_files file WHERE file_id=? AND ({ASSET_SQL})',
                           (reference.removeprefix('app-file:'),)).fetchone()
        if row is None:
            raise KeyError('attachment not found')
        return dict(row)


def publish_file_record(record, staged_path: Path, *, idempotency_key=None, workflow=None):
    destination = file_path(record['file_id'])
    try:
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            receipt = None
            if idempotency_key is not None:
                from .operation_receipts import OperationReceipt
                receipt = OperationReceipt(conn, 'files.upload', record['user_id'], idempotency_key,
                    {**{key: value for key, value in record.items() if key != 'file_id'}, 'workflow': workflow})
                if receipt.replayed:
                    if not conn.execute('SELECT 1 FROM application_files WHERE file_id=?',
                                        (receipt.result['file_id'],)).fetchone():
                        raise ValueError('upload has expired; use a new operation identity')
                    return receipt.result
            owner = conn.execute('SELECT is_banned FROM users WHERE id = ?', (record['user_id'],)).fetchone()
            if workflow is not None:
                from .db_workflows import require_live_workflow_step
                require_live_workflow_step(conn, user_id=record['user_id'], run_id=workflow[0], step_key=workflow[1])
            obligation = workflow is not None and conn.execute(
                "SELECT 1 FROM order_items item JOIN orders o ON o.id=item.order_id "
                "WHERE item.workflow_run_id=? AND o.user_id=? AND o.checkout_status='completed' "
                "AND o.payment_status IN ('confirmed','not_required') "
                "AND o.stock_status IN ('not_required','consumed')", (workflow[0], record['user_id']),
            ).fetchone()
            if owner is None or (owner['is_banned'] and not obligation):
                raise PermissionError('account_action_forbidden')
            if destination.exists():
                raise ValueError('file identity already exists')
            os.replace(staged_path, destination)
            from .file_snapshots import sync_file_directory
            sync_file_directory(destination.parent)
            columns = ('file_id', 'user_id', 'media_type', 'file_name', 'mime_type', 'size_bytes', 'sha256')
            conn.execute(f'INSERT INTO application_files ({", ".join(columns)}) VALUES (?, ?, ?, ?, ?, ?, ?)',
                         tuple(record[name] for name in columns))
            if workflow is not None:
                conn.execute('INSERT INTO workflow_run_files(run_id, step_key, file_id) VALUES (?, ?, ?)',
                             (*workflow, record['file_id']))
            result = dict(conn.execute('SELECT * FROM application_files WHERE file_id = ?', (record['file_id'],)).fetchone())
            return receipt.complete(result) if receipt else result
    except BaseException:
        # Only our random new identity can have been promoted by this call.
        if not staged_path.exists():
            destination.unlink(missing_ok=True)
        raise


def get_file_record(file_id):
    with get_db() as conn:
        row = conn.execute('SELECT * FROM application_files WHERE file_id = ?', (file_id,)).fetchone()
        return dict(row) if row else None


def file_read_permissions(file_id, actor_id):
    """Return domain checks, without granting access solely from a client reference."""
    with get_db() as conn:
        permissions = set()
        if conn.execute("SELECT 1 FROM product_groups WHERE media_file_id=? UNION ALL "
                        "SELECT 1 FROM products WHERE media_file_id=?", ('app-file:' + file_id,) * 2).fetchone():
            permissions.add('core.catalog.view')
        if conn.execute("SELECT 1 FROM settings WHERE (key='broadcast_message' OR key LIKE 'broadcast_editor_stage:account:%') "
                        "AND CASE WHEN json_valid(value) THEN coalesce(json_extract(value, '$.photo_file_id'), "
                        "json_extract(value, '$.content.photo_file_id')) END=?", ('app-file:' + file_id,)).fetchone():
            permissions.add('core.marketing.broadcast')
        if conn.execute('SELECT 1 FROM form_attachments WHERE attachment_id = ? AND bound_answer_id IS NOT NULL', (file_id,)).fetchone():
            permissions.add('core.forms.view')
        support = conn.execute('SELECT thread.user_id FROM support_message_files AS file '
            'JOIN support_messages AS message ON message.id = file.message_id '
            'JOIN support_threads AS thread ON thread.id = message.thread_id WHERE file.file_id = ?', (file_id,)).fetchall()
        if any(row['user_id'] == actor_id for row in support):
            return True, ()
        if support:
            permissions.add('core.support.manage')
        if conn.execute('SELECT 1 FROM workflow_run_files WHERE file_id=?', (file_id,)).fetchone():
            permissions.add('core.workflows.view')
        for row in conn.execute('SELECT admin_permission FROM extension_file_links WHERE file_id = ?', (file_id,)):
            if row['admin_permission']:
                permissions.add(row['admin_permission'])
        return False, tuple(permissions)


def delete_unbound_file_record(file_id, user_id):
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT user_id FROM application_files WHERE file_id = ?', (file_id,)).fetchone()
        if row is None:
            return False
        if row['user_id'] != user_id:
            raise PermissionError('file is unavailable')
        removed = conn.execute(f'DELETE FROM application_files AS file WHERE file.file_id = ? AND {UNBOUND_SQL}', (file_id,))
        if not removed.rowcount:
            raise ValueError('file is still in use')
    file_path(file_id).unlink(missing_ok=True)
    return True


def workflow_files(run_id):
    with get_db() as conn:
        return [dict(row) for row in conn.execute(
            'SELECT link.step_key, file.* FROM workflow_run_files link JOIN application_files file '
            'ON file.file_id=link.file_id WHERE link.run_id=? ORDER BY link.step_key', (run_id,))]


def cleanup_file_records(*, limit=100):
    """Serialize claims/cleanup; prune old unclaimed content and interrupted uploads."""
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        rows = conn.execute(f"SELECT file_id FROM application_files AS file WHERE {UNBOUND_SQL} "
            "AND unclaimed_since <= datetime('now', '-7 days') ORDER BY unclaimed_since LIMIT ?",
            (min(max(int(limit), 1), 500),)).fetchall()
        conn.executemany('DELETE FROM application_files WHERE file_id = ?', [(row['file_id'],) for row in rows])
    for row in rows:
        file_path(row['file_id']).unlink(missing_ok=True)
    root = file_store_root()
    cutoff = time.time() - 7 * 86400
    if root.is_dir():
        # Hold the metadata write lock while checking orphan identities: publication
        # takes the same lock before promoting bytes into this directory.
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            examined = 0
            for path in root.iterdir():
                if examined >= min(max(int(limit), 1), 500):
                    break
                if path.is_symlink() or not path.is_file() or path.stat().st_mtime > cutoff:
                    continue
                if path.name.endswith('.part') or not conn.execute('SELECT 1 FROM application_files WHERE file_id = ?', (path.name,)).fetchone():
                    path.unlink()
                    examined += 1
    return len(rows)


def validate_file_integrity(conn, *, database_path=None):
    for raw in conn.execute('SELECT file_id, size_bytes, sha256 FROM application_files'):
        record = dict(zip(('file_id', 'size_bytes', 'sha256'), raw))
        verify_file_content(record, database_path=database_path)


__all__ = ['get_file_record', 'publish_file_record', 'file_read_permissions',
           'delete_unbound_file_record', 'cleanup_file_records', 'workflow_files']
