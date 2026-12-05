"""Atomic authentication receipts; never accept client-authored execution data."""
from __future__ import annotations

import hmac
import sqlite3
from typing import Any

from .connection import get_db


def _prune(conn: Any, now: int) -> None:
    for table in ("web_sessions", "web_login_attempts", "web_auth_proofs"):
        conn.execute(f"DELETE FROM {table} WHERE expires_at <= ?", (now,))


def create_web_session(*, token_hash: str, user_id: int, telegram_id: int | None, auth_kind: str,
                       csrf_token: str, proof_hash: str, now: int, expires_at: int,
                       proof_expires_at: int, previous_token_hash: str | None = None,
                       expected_credential_version: int | None = None) -> None:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        account = conn.execute('SELECT telegram_id, is_banned FROM users WHERE id=?', (user_id,)).fetchone()
        credentials = conn.execute('SELECT version FROM account_credentials WHERE user_id=?', (user_id,)).fetchone()
        version = credentials['version'] if credentials else 0
        if account is None or account['telegram_id'] != telegram_id:
            raise PermissionError('authentication identity changed')
        if auth_kind == 'password' and (account['is_banned'] or expected_credential_version != version):
            raise PermissionError('authentication credentials changed')
        if expected_credential_version is not None and expected_credential_version != version:
            raise PermissionError('authentication credentials changed')
        _prune(conn, now)
        try:
            conn.execute("INSERT INTO web_auth_proofs(proof_hash,expires_at) VALUES (?,?)", (proof_hash, proof_expires_at))
        except sqlite3.IntegrityError:
            raise PermissionError("authentication proof already consumed") from None
        if previous_token_hash:
            conn.execute("DELETE FROM web_sessions WHERE token_hash=?", (previous_token_hash,))
        conn.execute("INSERT INTO web_sessions VALUES (?,?,?,?,?,?,?,?,?)",
                     (token_hash, user_id, telegram_id, auth_kind, csrf_token, proof_hash, now, expires_at, version))


def _session_with_conn(conn, token_hash: str, now: int):
    return conn.execute("""SELECT s.* FROM web_sessions s JOIN users u ON u.id=s.user_id
        LEFT JOIN account_credentials c ON c.user_id=u.id
        WHERE s.token_hash=? AND s.expires_at>? AND u.telegram_id IS s.telegram_id AND u.merged_into_user_id IS NULL
        AND s.credential_version=COALESCE(c.version,0)""", (token_hash, now)).fetchone()


def get_web_session(token_hash: str, *, now: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = _session_with_conn(conn, token_hash, now)
    return dict(row) if row else None


def delete_web_session(token_hash: str) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM web_sessions WHERE token_hash=?", (token_hash,))


def create_web_login_attempt(*, state_hash: str, browser_hash: str, nonce: str,
                             verifier: str, now: int, expires_at: int) -> None:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _prune(conn, now)
        conn.execute("INSERT INTO web_login_attempts VALUES (?,?,?,?,?)", (state_hash, browser_hash, nonce, verifier, expires_at))


def consume_web_login_attempt(state_hash: str, browser_hash: str, *, now: int) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM web_login_attempts WHERE state_hash=? AND expires_at>?", (state_hash, now)).fetchone()
        if not row or not hmac.compare_digest(row["browser_hash"], browser_hash):
            raise PermissionError("invalid login state")
        conn.execute("DELETE FROM web_login_attempts WHERE state_hash=?", (state_hash,))
        return dict(row)
