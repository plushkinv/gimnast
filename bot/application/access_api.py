"""Public entitlements, quota consumption, and permission-controlled management."""

from typing import Annotated, Literal
from pydantic import Field

from bot.application.contracts import PublicModel, Identifier, RequestKey, Page
from bot.application.errors import _input, _required
from bot.application.domain_base import gate, call, public, page, pagination
from bot.services import access


from bot.application.access_contracts import AccessSnapshot, QuotaSnapshot, QuotaOperation, QuotaResult, ConsumeQuota, ConsumeAccess, GrantAccess, ProvisionQuota, IdempotentAction


def quota_result(result):
    return QuotaResult(quota=public(QuotaSnapshot, result.quota),
                       operation=public(QuotaOperation, result.operation), changed=result.changed)


class AccessAPI:
    def accesses(self, *, offset=0, limit=25) -> Page[AccessSnapshot]:
        gate(self.execution)
        return page(AccessSnapshot, call(access.list_user_accesses, self.execution, **pagination(offset, limit)))

    def access(self, grant_id) -> AccessSnapshot:
        gate(self.execution)
        return public(AccessSnapshot, call(access.get_user_access, self.execution, _input(RequestKey, grant_id)))

    def quotas(self, *, offset=0, limit=25) -> Page[QuotaSnapshot]:
        gate(self.execution)
        return page(QuotaSnapshot, call(access.list_user_quotas, self.execution, **pagination(offset, limit)))

    def quota(self, quota_id) -> QuotaSnapshot:
        gate(self.execution)
        return public(QuotaSnapshot, call(access.get_user_quota, self.execution, _input(RequestKey, quota_id)))

    def consume_quota(self, **values) -> QuotaResult:
        # The domain service permits a recorded replay after a later account ban.
        from bot.extensions.runtime_context import ensure_mutation_allowed
        call(ensure_mutation_allowed, 'quotas.consume')
        body = _input(ConsumeQuota, values)
        return quota_result(call(access.consume_quota, execution=self.execution, **body.model_dump()))

    def consume_access(self, **values) -> QuotaResult:
        from bot.extensions.runtime_context import ensure_mutation_allowed
        call(ensure_mutation_allowed, 'access.consume')
        return quota_result(call(access.consume_access_use, execution=self.execution,
            **_input(ConsumeAccess, values).model_dump()))

    def admin_accesses(self, *, user_id=None, offset=0, limit=25) -> Page[AccessSnapshot]:
        gate(self.execution, 'core.access.view')
        return page(AccessSnapshot, call(access.list_accesses_admin, execution=self.execution,
            user_id=_input(Identifier, user_id) if user_id is not None else None, **pagination(offset, limit)))

    def admin_quotas(self, *, user_id=None, offset=0, limit=25) -> Page[QuotaSnapshot]:
        gate(self.execution, 'core.access.view')
        return page(QuotaSnapshot, call(access.list_quotas_admin, execution=self.execution,
            user_id=_input(Identifier, user_id) if user_id is not None else None, **pagination(offset, limit)))

    def grant_access(self, **values) -> AccessSnapshot:
        gate(self.execution, 'core.access.manage', mutation=True)
        return public(AccessSnapshot, call(access.grant_access, execution=self.execution,
                       **_input(GrantAccess, values).model_dump()).access)

    def provision_quota(self, **values) -> QuotaSnapshot:
        gate(self.execution, 'core.access.manage', mutation=True)
        return public(QuotaSnapshot, call(access.provision_usage_quota, execution=self.execution,
                       **_input(ProvisionQuota, values).model_dump())[0])

    def revoke_access(self, grant_id, **values) -> AccessSnapshot:
        gate(self.execution, 'core.access.manage', mutation=True)
        current = _required(call(access.get_access_admin, execution=self.execution, grant_id=_input(RequestKey, grant_id)))
        row, _ = call(access.revoke_access, execution=self.execution, recipient_id=current['user_id'],
                       grant_id=grant_id, **_input(IdempotentAction, values).model_dump())
        return public(AccessSnapshot, row)

    def quota_history(self, quota_id, *, offset=0, limit=25, administrative=False) -> Page[QuotaOperation]:
        gate(self.execution, 'core.access.view' if administrative else None)
        row = _required(call(access.get_quota_admin, execution=self.execution, quota_id=_input(RequestKey, quota_id))
                        if administrative else call(access.get_user_quota, self.execution, _input(RequestKey, quota_id)))
        from database.requests import list_quota_operation_records
        return page(QuotaOperation, list_quota_operation_records(quota_record_id=row['id'], **pagination(offset, limit)))

    def compensate_quota(self, operation_id, **values) -> QuotaResult:
        gate(self.execution, 'core.access.manage', mutation=True)
        return quota_result(call(access.compensate_quota, _input(RequestKey, operation_id), execution=self.execution,
                                  **_input(IdempotentAction, values).model_dump()))
