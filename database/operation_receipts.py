"""Content-bound receipts inside a caller-owned application transaction."""

import hashlib
import json


def canonical(value):
    result = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    if len(result.encode('utf-8')) > 262144:
        raise ValueError('operation request is too large')
    return result


class OperationConflict(ValueError):
    """A durable operation identity was reused with different content."""


class OperationReceipt:
    def __init__(self, conn, namespace, actor_id, key, request):
        if not isinstance(key, str) or not 1 <= len(key) <= 200 or key != key.strip():
            raise ValueError('operation key must contain 1..200 characters')
        if not conn.in_transaction:
            raise RuntimeError('operation receipt requires a transaction')
        self.conn, self.identity = conn, (namespace, actor_id, key)
        self.digest = hashlib.sha256(canonical(request).encode('utf-8')).hexdigest()
        row = conn.execute(
            'SELECT request_hash, result_json FROM application_operations '
            'WHERE namespace=? AND actor_id=? AND operation_key=?', self.identity,
        ).fetchone()
        if row and row['request_hash'] != self.digest:
            raise OperationConflict('operation key was reused with another request')
        self.replayed = row is not None
        self.result = json.loads(row['result_json']) if row else None

    def complete(self, result):
        if not self.replayed:
            self.conn.execute(
                'INSERT INTO application_operations(namespace, actor_id, operation_key, request_hash, result_json) '
                'VALUES (?, ?, ?, ?, ?)', (*self.identity, self.digest, canonical(result)),
            )
        return result
