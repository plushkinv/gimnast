"""Typed account-scoped repositories and explicit extension units of work."""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, get_args, get_origin

from pydantic import BaseModel

from .connection import get_db
from .db_extensions import ExtensionStorage, _normalize_identifier, _normalize_storage_key


def _json_field(annotation) -> bool:
    origin = get_origin(annotation)
    return (
        origin in {dict, list, tuple, set, frozenset}
        or isinstance(annotation, type) and issubclass(annotation, BaseModel)
        or any(_json_field(arg) for arg in get_args(annotation))
    )


@dataclass(frozen=True)
class TypedRepository:
    _storage: ExtensionStorage
    _model: type[BaseModel]
    _table_name: str
    _owner_field: str = 'account_id'
    _admin_permission: str | None = None

    def __post_init__(self):
        if not isinstance(self._model, type) or not issubclass(self._model, BaseModel):
            raise TypeError('repository models must be Pydantic models')
        fields = self._model.model_fields
        if 'id' not in fields or self._owner_field not in fields:
            raise ValueError('a repository model requires id and an account owner field')
        for name in fields:
            if _normalize_identifier(name, 'model field') != name:
                raise ValueError('model fields must use canonical identifiers')
        if self._admin_permission is not None and not self._admin_permission.strip():
            raise ValueError('administrative access requires an explicit permission')
        table = self._storage.table(self._table_name)
        def owner(conn):
            row = conn.execute('SELECT owner_field FROM extension_account_owners WHERE table_name=?', (table.physical_name,)).fetchone()
            return row['owner_field'] if row else None
        if self._storage._with_conn(owner) != self._owner_field:
            raise ValueError('repository ownership must match the declared account_field')

    def _scope(self) -> dict[str, Any]:
        from bot.application.authorization import require_account_action
        from bot.extensions.runtime_context import require_execution
        from bot.services.authorization import require_permission

        self._storage._check_access()
        execution = require_execution()
        require_account_action(execution)
        if self._admin_permission is not None:
            require_permission(execution.require_actor(), self._admin_permission)
            return {}
        return {self._owner_field: execution.require_actor()}

    def _filters(self, filters):
        result = dict(filters or {})
        self._fields(result)
        for name, value in self._scope().items():
            if name in result and result[name] != value:
                raise PermissionError('foreign account filter')
            result[name] = value
        return result

    def _fields(self, names):
        if set(names) - self._model.model_fields.keys():
            raise ValueError('unknown repository model field')

    def _encode(self, value):
        encoded = value.model_dump(mode='json')
        for name, field in self._model.model_fields.items():
            if _json_field(field.annotation) and encoded[name] is not None:
                encoded[name] = json.dumps(encoded[name], allow_nan=False, separators=(',', ':'))
        return encoded

    def _decode(self, row):
        if row is None:
            return None
        for name, field in self._model.model_fields.items():
            if _json_field(field.annotation) and row.get(name) is not None:
                row[name] = json.loads(row[name])
        return self._model.model_validate(row)

    def insert(self, values: BaseModel | dict):
        values = values.model_dump() if isinstance(values, BaseModel) else dict(values)
        self._fields(values)
        for name, value in self._scope().items():
            if name in values and values[name] != value:
                raise PermissionError('foreign account owner')
            values[name] = value
        model = self._model.model_validate(values)
        payload = self._encode(model)
        if payload.get('id') is None:
            payload.pop('id', None)
        table = self._storage.table(self._table_name)
        identity = table.insert(payload)
        return self.get(payload.get('id', identity))

    def get(self, identity):
        rows = self.find({'id': identity}, limit=1)
        return rows[0] if rows else None

    def find(self, filters=None, *, where=(), order_by=(), limit=100, offset=0):
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError('limit must be between 1 and 500')
        self._fields([condition.field for condition in where])
        self._fields([sort.field for sort in order_by])
        rows = self._storage.table(self._table_name).find(
            self._filters(filters), where=where, order_by=order_by, limit=limit, offset=offset,
        )
        return [self._decode(row) for row in rows]

    def count(self, filters=None, *, where=()):
        self._fields([condition.field for condition in where])
        return self._storage.table(self._table_name).count(self._filters(filters), where=where)

    def update(self, identity, values: dict):
        from bot.extensions.runtime_context import ensure_mutation_allowed

        ensure_mutation_allowed('repository.update')
        self._fields(values)
        if {'id', self._owner_field} & values.keys():
            raise ValueError('record identity and ownership are immutable')
        filters = self._filters({'id': identity})

        def update(conn):
            # A savepoint also gives the read/validate/write sequence one snapshot.
            conn.execute('SAVEPOINT typed_repository_update')
            try:
                table = ExtensionStorage(self._storage.extension_id, conn).table(self._table_name)
                rows = table.find(filters, limit=1)
                if not rows:
                    result = None
                else:
                    previous = self._decode(rows[0])
                    result = self._model.model_validate({**previous.model_dump(), **values})
                    encoded = self._encode(result)
                    table.update(filters, {name: encoded[name] for name in values})
                conn.execute('RELEASE typed_repository_update')
                return result
            except BaseException:
                conn.execute('ROLLBACK TO typed_repository_update')
                conn.execute('RELEASE typed_repository_update')
                raise

        return self._storage._with_conn(update)

    def delete(self, identity) -> bool:
        return bool(self._storage.table(self._table_name).delete(self._filters({'id': identity})))

    def attach_file(self, identity, file_id):
        from bot.extensions.runtime_context import ensure_mutation_allowed

        ensure_mutation_allowed('repository.attach_file')
        self._scope()
        def attach(conn):
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            record = self.get(identity)
            if record is None:
                raise KeyError('record not found')
            owner = getattr(record, self._owner_field)
            file = conn.execute('SELECT * FROM application_files WHERE file_id = ? AND user_id = ?', (file_id, owner)).fetchone()
            if file is None:
                raise PermissionError('file is unavailable')
            conn.execute('INSERT OR IGNORE INTO extension_file_links '
                '(extension_id, table_name, record_id, owner_field, user_id, file_id, admin_permission) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (self._storage.extension_id, self._table_name, str(identity), self._owner_field, owner, file_id, self._admin_permission))
            return {'file_id': file_id, 'file_name': file['file_name'], 'mime_type': file['mime_type'],
                    'media_type': file['media_type'], 'size_bytes': file['size_bytes']}
        return self._storage._with_conn(attach)

    def files(self, identity):
        if self.get(identity) is None:
            raise KeyError('record not found')
        return self._storage._with_conn(lambda conn: [dict(row) for row in conn.execute(
            'SELECT file.file_id, file.file_name, file.mime_type, file.media_type, file.size_bytes '
            'FROM extension_file_links AS link JOIN application_files AS file ON file.file_id = link.file_id '
            'WHERE link.extension_id = ? AND link.table_name = ? AND link.record_id = ? ORDER BY file.file_id',
            (self._storage.extension_id, self._table_name, str(identity)))])

    def detach_file(self, identity, file_id):
        from bot.extensions.runtime_context import ensure_mutation_allowed

        ensure_mutation_allowed('repository.detach_file')
        self._scope()
        def detach(conn):
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            if self.get(identity) is None:
                raise KeyError('record not found')
            changed = conn.execute('DELETE FROM extension_file_links WHERE extension_id = ? AND table_name = ? '
                'AND record_id = ? AND file_id = ?', (self._storage.extension_id, self._table_name, str(identity), file_id)).rowcount
            if changed:
                conn.execute('UPDATE application_files SET unclaimed_since = CURRENT_TIMESTAMP WHERE file_id = ?', (file_id,))
            return bool(changed)
        return self._storage._with_conn(detach)


def _canonical(value, *, limit=262144):
    result = json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(',', ':'))
    if len(result.encode('utf-8')) > limit:
        raise ValueError('transaction data exceeds its size limit')
    return result


class RepositoryTransaction:
    """A short synchronous SQL unit; never an ambient core transaction."""

    def __init__(self, storage, conn, execution, receipt):
        self._active = True
        self._thread = threading.get_ident()
        self._execution = execution
        self._conn = conn
        self._replayed = receipt is not None
        self._completed = self._replayed
        self._result = json.loads(receipt['result_json']) if receipt else None
        self._storage = ExtensionStorage(storage.extension_id, conn, _guard=self._check,
                                         _managed=storage._managed)

    @property
    def replayed(self):
        return self._replayed

    @property
    def result(self):
        return json.loads(_canonical(self._result))

    def _check(self):
        from bot.extensions.runtime_context import ensure_mutation_allowed, require_execution

        if not self._active or self._thread != threading.get_ident():
            raise RuntimeError('transaction has ended or belongs to another thread')
        if self._completed:
            raise RuntimeError('transaction is already completed')
        if require_execution() != self._execution:
            raise PermissionError('transaction execution context has changed')
        ensure_mutation_allowed('repository.transaction')

    def model(self, *args, **kwargs):
        self._check()
        return self._storage.model(*args, **kwargs)

    def table(self, name):
        self._check()
        return self._storage.table(name)

    def enqueue_job(self, *args, **kwargs):
        from bot.extensions.business import ExtensionBusinessAPI

        self._storage._check_access()
        return ExtensionBusinessAPI(self._storage.extension_id)._enqueue_job(*args, _conn=self._conn, **kwargs)

    def publish_event(self, *args, **kwargs):
        from bot.extensions.business import ExtensionBusinessAPI

        self._storage._check_access()
        return ExtensionBusinessAPI(self._storage.extension_id)._publish_event(*args, _conn=self._conn, **kwargs)

    def complete(self, result):
        self._storage._check_access()
        self._result = json.loads(_canonical(result, limit=65536))
        self._completed = True


@contextmanager
def repository_transaction(storage, *, idempotency_key, request):
    from bot.application.authorization import require_account_action
    from bot.extensions.runtime_context import ensure_mutation_allowed, require_execution

    ensure_mutation_allowed('repository.transaction')
    if storage._conn is not None:
        raise ValueError('nested repository transactions are not supported')
    execution = require_execution()
    require_account_action(execution)
    actor_id = execution.require_actor()
    key = _normalize_storage_key(idempotency_key)
    from .operation_receipts import OperationReceipt
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        receipt = OperationReceipt(conn, 'extension:' + storage.extension_id, actor_id, key, request)
        unit = RepositoryTransaction(storage, conn, execution,
                                     {'result_json': _canonical(receipt.result)} if receipt.replayed else None)
        try:
            yield unit
            if not unit._completed:
                raise ValueError('transaction.complete(result) is required')
            receipt.complete(unit.result)
        finally:
            unit._active = False
