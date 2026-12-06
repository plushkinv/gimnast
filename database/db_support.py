import logging
from contextlib import nullcontext
from typing import Any, Dict, List, Optional

from bot.application.context import ExecutionContext

from .connection import get_db
from .db_authorization import has_permission
from .operation_receipts import OperationReceipt

logger = logging.getLogger(__name__)

SUPPORT_CLEANUP_REMOVE_BUTTON = "remove_button"
SUPPORT_CLEANUP_DELETE_MESSAGE = "delete_message"
SUPPORT_CLEANUP_MODES = {
    SUPPORT_CLEANUP_REMOVE_BUTTON,
    SUPPORT_CLEANUP_DELETE_MESSAGE,
}
SUPPORT_CLEANUP_SETTING = "support_claim_cleanup_mode"


def _support_event(conn, event_type, *, thread_id, actor_id, payload, execution):
    from bot.services.domain_events import create_domain_event
    from .db_events import insert_outbox_event_record

    identity = payload.get("message_id", thread_id)
    event = create_domain_event(
        event_type, source_type="domain", actor={"kind": "user", "user_id": actor_id},
        chat=execution.event_metadata() if execution else {},
        subject={"type": "support_thread", "key": str(thread_id)},
        payload={"thread_id": int(thread_id), **payload},
        correlation_id=execution.correlation_id if execution else f"support:{thread_id}",
        idempotency_key=f"{event_type}:{identity}",
    )
    insert_outbox_event_record(event.to_record(), conn=conn)

__all__ = [
    "SUPPORT_CLEANUP_REMOVE_BUTTON",
    "SUPPORT_CLEANUP_DELETE_MESSAGE",
    "SUPPORT_CLEANUP_MODES",
    "SUPPORT_CLEANUP_SETTING",
    "create_support_thread",
    "get_support_thread",
    "list_support_threads",
    "claim_support_thread",
    "get_support_thread_claim_status",
    "release_support_thread_assignment",
    "record_support_message",
    "get_support_message",
    "list_support_messages",
    "set_support_thread_status",
    "record_support_admin_notification",
    "get_support_admin_notifications",
    "mark_support_admin_notifications_inactive",
    "get_support_claim_cleanup_mode",
]


def create_support_thread(
    user_id: int,
    *,
    initiator_type: str,
    initiator_admin_id: Optional[int] = None,
    assigned_admin_id: Optional[int] = None,
    order_id: Optional[int] = None,
    execution: ExecutionContext | None = None,
    idempotency_key: str,
    content: dict | None = None,
) -> Optional[Dict[str, Any]]:
    """Creates a support chain for an existing user."""
    if initiator_type not in {"user", "admin"}:
        raise ValueError("initiator_type должен быть user или admin")

    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        actor_id = initiator_admin_id if initiator_type == 'admin' else user_id
        receipt = OperationReceipt(conn, 'support.create', actor_id, idempotency_key,
                                   {'user_id': user_id, 'order_id': order_id, 'content': content})
        if receipt.replayed:
            return receipt.result
        _authorize_sender(conn, actor_id, user_id, initiator_type)
        user = conn.execute(
            "SELECT id FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not user:
            return None
        if order_id is not None:
            order = conn.execute(
                "SELECT 1 FROM orders WHERE id=? AND user_id=?",
                (int(order_id), int(user["id"])),
            ).fetchone()
            if order is None:
                raise ValueError("support Order does not belong to the user")

        cursor = conn.execute(
            """
            INSERT INTO support_threads (
                user_id, initiator_type,
                initiator_admin_id, assigned_admin_id,
                order_id,
                created_at, updated_at, last_message_at
            )
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            (
                user["id"],
                initiator_type,
                initiator_admin_id,
                assigned_admin_id,
                int(order_id) if order_id is not None else None,
            ),
        )
        thread_id = cursor.lastrowid
        _support_event(
            conn, "support.thread_created", thread_id=thread_id,
            actor_id=initiator_admin_id if initiator_type == "admin" else int(user["id"]),
            payload={"user_id": int(user["id"]), "initiator_type": initiator_type, "order_id": order_id},
            execution=execution,
        )
        if content is not None:
            record_support_message(thread_id, sender_type=initiator_type, sender_user_id=actor_id,
                                   recipient_user_id=user_id if initiator_type == 'admin' else None,
                                   execution=execution, idempotency_key=idempotency_key,
                                   _conn=conn, **content)
        row = conn.execute('SELECT t.*, o.public_order_id FROM support_threads t '
                           'LEFT JOIN orders o ON o.id=t.order_id WHERE t.id=?', (thread_id,)).fetchone()
        return receipt.complete(dict(row))


def list_support_threads(
    *, user_id: int | None = None, public_order_id: str | None = None, offset: int = 0, limit: int = 50,
) -> tuple[list[Dict[str, Any]], int]:
    """List persisted threads after the application has resolved account visibility."""
    where = "thread.user_id = ?" if user_id is not None else "1 = 1"
    params = (int(user_id),) if user_id is not None else ()
    if public_order_id is not None:
        where += " AND thread.order_id = (SELECT id FROM orders WHERE public_order_id = ?)"
        params += (public_order_id,)
    with get_db() as conn:
        count = conn.execute(
            f"SELECT COUNT(*) FROM support_threads AS thread WHERE {where}", params,
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT thread.*, orders.public_order_id FROM support_threads AS thread "
            f"LEFT JOIN orders ON orders.id = thread.order_id WHERE {where} "
            "ORDER BY thread.last_message_at DESC, thread.id DESC LIMIT ? OFFSET ?",
            (*params, min(max(int(limit), 1), 100), max(int(offset), 0)),
        ).fetchall()
    return [dict(row) for row in rows], int(count)


def get_support_thread(thread_id: int) -> Optional[Dict[str, Any]]:
    """Returns the support chain by ID."""
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT thread.*, orders.public_order_id
            FROM support_threads thread
            LEFT JOIN orders ON orders.id=thread.order_id
            WHERE thread.id = ?
            """,
            (thread_id,),
        ).fetchone()
        return dict(row) if row else None


def _claim_status(conn, row, admin_user_id: int) -> str:
    if row is None:
        return "not_found"
    assigned = row["assigned_admin_id"]
    if assigned == admin_user_id:
        return "already_mine"
    if assigned is not None and has_permission(int(assigned), "core.support.manage", conn=conn):
        return "assigned_other"
    return "available"


def get_support_thread_claim_status(thread_id: int, admin_user_id: int) -> str:
    """Preview the same ownership rule that the final atomic claim rechecks."""
    with get_db() as conn:
        row = conn.execute("SELECT assigned_admin_id FROM support_threads WHERE id=?", (thread_id,)).fetchone()
        return _claim_status(conn, row, admin_user_id)


def claim_support_thread(thread_id: int, admin_user_id: int) -> str:
    """
    Atomically assign an unowned thread or one whose assignee lost support access.

    Returns:
        claimed, already_mine, assigned_other or not_found.
    """
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM support_threads WHERE id = ?", (thread_id,),
        ).fetchone()
        if row is not None:
            _authorize_sender(conn, admin_user_id, row['user_id'], 'admin')
        status = _claim_status(conn, row, admin_user_id)
        if status != "available":
            return status
        current_admin_id = row["assigned_admin_id"]
        cursor = conn.execute(
            """
            UPDATE support_threads
            SET assigned_admin_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND assigned_admin_id IS ?
            """,
            (admin_user_id, thread_id, current_admin_id),
        )
        if cursor.rowcount > 0:
            return "claimed"

        raise RuntimeError("support assignment changed inside its write transaction")


def release_support_thread_assignment(thread_id: int, admin_user_id: int) -> bool:
    """Removes a pin if it is still owned by the specified admin."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            UPDATE support_threads
            SET assigned_admin_id = NULL, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND assigned_admin_id = ?
            """,
            (thread_id, admin_user_id),
        )
        return cursor.rowcount > 0


def record_support_message(
    thread_id: int,
    *,
    sender_type: str,
    sender_user_id: int,
    recipient_user_id: Optional[int],
    text_html: str,
    file_ids: tuple[str, ...] | list[str] = (),
    execution: ExecutionContext | None = None,
    idempotency_key: str,
    _conn=None,
) -> int:
    """Writes a message to the support log."""
    if sender_type not in {"user", "admin"}:
        raise ValueError("sender_type должен быть user или admin")

    with (nullcontext(_conn) if _conn is not None else get_db()) as conn:
        if _conn is None:
            conn.execute('BEGIN IMMEDIATE')
        thread = conn.execute('SELECT * FROM support_threads WHERE id=?', (thread_id,)).fetchone()
        if thread is None:
            raise ValueError('support thread does not exist')
        _authorize_sender(conn, sender_user_id, thread['user_id'], sender_type)
        if sender_type == 'admin' and thread['assigned_admin_id'] != sender_user_id:
            raise PermissionError('support reply requires this administrator\'s claim')
        receipt = OperationReceipt(conn, 'support.message', sender_user_id, idempotency_key,
                                   {'thread_id': thread_id, 'text_html': text_html,
                                    'file_ids': list(file_ids), 'sender_type': sender_type})
        if receipt.replayed:
            return receipt.result
        if thread['status'] != 'open':
            raise ValueError('support thread is closed')
        if len(text_html) > 16000 or len(file_ids) > 10 or len(set(file_ids)) != len(file_ids):
            raise ValueError('invalid support message')
        if not text_html.strip() and not file_ids:
            raise ValueError('support message is empty')
        for file_id in file_ids:
            if conn.execute('SELECT 1 FROM application_files WHERE file_id=? AND user_id=?',
                            (file_id, sender_user_id)).fetchone() is None:
                raise PermissionError('support attachment belongs to another account')
        cursor = conn.execute(
            """
            INSERT INTO support_messages (
                thread_id, sender_type, sender_user_id, recipient_user_id,
                text_html, created_at
            )
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (
                thread_id,
                sender_type,
                sender_user_id,
                recipient_user_id,
                text_html or "",
            ),
        )
        conn.execute(
            """
            UPDATE support_threads
            SET updated_at = CURRENT_TIMESTAMP, last_message_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (thread_id,),
        )
        message_id = int(cursor.lastrowid)
        conn.executemany('INSERT INTO support_message_files(message_id, file_id, position) VALUES (?, ?, ?)',
                         [(message_id, file_id, index) for index, file_id in enumerate(file_ids)])
        _support_event(
            conn, "support.message_recorded", thread_id=thread_id, actor_id=sender_user_id,
            payload={"message_id": message_id, "direction": sender_type}, execution=execution,
        )
        return receipt.complete(message_id)


def _authorize_sender(conn, actor_id, user_id, sender_type):
    user = conn.execute('SELECT is_banned FROM users WHERE id=?', (actor_id,)).fetchone()
    if user is None or user['is_banned']:
        raise PermissionError('support account is unavailable')
    if sender_type == 'admin':
        if not has_permission(actor_id, 'core.support.manage', conn=conn):
            raise PermissionError('support permission is required')
    elif actor_id != user_id:
        raise PermissionError('support thread belongs to another account')


def _message(conn, row):
    if row is None:
        return None
    files = conn.execute('SELECT f.file_id, f.file_name, f.mime_type, f.media_type, f.size_bytes '
                         'FROM support_message_files l JOIN application_files f ON f.file_id=l.file_id '
                         'WHERE l.message_id=? ORDER BY l.position', (row['id'],)).fetchall()
    return {**dict(row), 'files': [dict(item) for item in files]}


def get_support_message(message_id):
    with get_db() as conn:
        return _message(conn, conn.execute('SELECT * FROM support_messages WHERE id=?', (message_id,)).fetchone())


def list_support_messages(thread_id, *, offset=0, limit=50):
    with get_db() as conn:
        conn.execute('BEGIN')
        rows = conn.execute('SELECT * FROM support_messages WHERE thread_id=? ORDER BY id LIMIT ? OFFSET ?',
                            (thread_id, min(max(int(limit), 1), 100), max(int(offset), 0))).fetchall()
        count = conn.execute('SELECT COUNT(*) FROM support_messages WHERE thread_id=?', (thread_id,)).fetchone()[0]
        return [_message(conn, row) for row in rows], count


def set_support_thread_status(thread_id, *, actor_id, status, expected_status):
    if status not in {'open', 'closed'} or expected_status not in {'open', 'closed'}:
        raise ValueError('invalid support status')
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM support_threads WHERE id=?', (thread_id,)).fetchone()
        if row is None:
            raise ValueError('support thread does not exist')
        _authorize_sender(conn, actor_id, row['user_id'], 'user' if actor_id == row['user_id'] else 'admin')
        if row['status'] != expected_status and row['status'] != status:
            raise ValueError('support status changed')
        conn.execute('UPDATE support_threads SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?', (status, thread_id))
    return get_support_thread(thread_id)


def record_support_admin_notification(
    thread_id: int,
    admin_user_id: int,
    *,
    chat_id: int,
    card_message_id: Optional[int],
    copy_message_id: Optional[int],
) -> int:
    """Saves messages sent to the admin via an unpinned thread."""
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO support_admin_notifications (
                thread_id, admin_user_id, chat_id, card_message_id, copy_message_id,
                is_active, created_at
            )
            VALUES (?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
            """,
            (thread_id, admin_user_id, chat_id, card_message_id, copy_message_id),
        )
        return int(cursor.lastrowid)


def get_support_admin_notifications(
    thread_id: int,
    *,
    exclude_admin_id: Optional[int] = None,
    active_only: bool = True,
) -> List[Dict[str, Any]]:
    """Returns admin notifications for the thread."""
    query = "SELECT * FROM support_admin_notifications WHERE thread_id = ?"
    params: List[Any] = [thread_id]
    if active_only:
        query += " AND is_active = 1"
    if exclude_admin_id is not None:
        query += " AND admin_user_id != ?"
        params.append(exclude_admin_id)
    query += " ORDER BY id"

    with get_db() as conn:
        return [dict(row) for row in conn.execute(query, params).fetchall()]


def mark_support_admin_notifications_inactive(thread_id: int, admin_user_ids: List[int]) -> int:
    """Marks notifications from the specified admins as inactive."""
    if not admin_user_ids:
        return 0

    placeholders = ", ".join("?" for _ in admin_user_ids)
    params: List[Any] = [thread_id, *admin_user_ids]
    with get_db() as conn:
        cursor = conn.execute(
            f"""
            UPDATE support_admin_notifications
            SET is_active = 0
            WHERE thread_id = ? AND admin_user_id IN ({placeholders})
            """,
            params,
        )
        return int(cursor.rowcount)


def get_support_claim_cleanup_mode() -> str:
    """Returns the mode for clearing notifications for admins after taking the chain."""
    from database.db_settings import get_setting

    value = get_setting(SUPPORT_CLEANUP_SETTING, SUPPORT_CLEANUP_REMOVE_BUTTON)
    if value not in SUPPORT_CLEANUP_MODES:
        logger.warning(
            "Неизвестный support_claim_cleanup_mode=%s, используется %s",
            value,
            SUPPORT_CLEANUP_REMOVE_BUTTON,
        )
        return SUPPORT_CLEANUP_REMOVE_BUTTON
    return value
