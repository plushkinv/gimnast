"""Account preferences and permission-controlled account administration."""

from typing import Annotated, Literal
from pydantic import Field

from bot.application.contracts import AccountSnapshot, PublicModel, Page, Identifier, RequestKey
from bot.application.errors import _input
from bot.application.domain_base import gate, call, public, page, pagination
from bot.services import authorization, locale
from database import requests as db


from bot.application.accounts_contracts import Preferences, AccountCapabilities, AccountAdmin, AccountBan, RoleSnapshot, RoleDefinition, RoleAssignment, AccountFilter
from bot.application.auth_contracts import CredentialProfile, VerificationConfigurationState


def account_admin(row):
    return public(AccountAdmin, {**row, 'roles': tuple(role['role_key'] for role in authorization.user_role_snapshot(row['id']))})


def role_snapshot(row):
    return public(RoleSnapshot, {**row, 'permission_keys': tuple(row.get('permission_keys') or ())})


class AccountsAPI:
    def credential_profile(self) -> CredentialProfile:
        from .auth_contracts import CredentialProfile
        gate(self.execution)
        account = db.get_user_by_id(self.execution.actor_id)
        credentials = db.get_account_credentials(self.execution.actor_id)
        return CredentialProfile(has_password=credentials is not None,
            phone=credentials['phone'] if credentials else None,
            phone_verified=bool(credentials and credentials['phone_verified']),
            telegram_linked=account['telegram_id'] is not None)

    def phone_verification_configuration(self) -> VerificationConfigurationState:
        from .auth_contracts import VerificationConfigurationState
        from .phone_settings import admin_verification_settings
        return VerificationConfigurationState(**admin_verification_settings(self.execution))

    def configure_phone_verification(self, **values) -> VerificationConfigurationState:
        from .auth_contracts import VerificationConfiguration, VerificationConfigurationState
        from .phone_settings import configure_verification
        body = _input(VerificationConfiguration, values)
        return VerificationConfigurationState(**configure_verification(self.execution, **body.model_dump()))

    def account_capabilities(self) -> AccountCapabilities:
        gate(self.execution)
        return AccountCapabilities(permissions=authorization.effective_permissions(self.execution.actor_id))

    def update_preferences(self, **values) -> AccountSnapshot:
        gate(self.execution, mutation=True)
        body = _input(Preferences, values)
        call(locale.set_user_locale_preferences, self.execution.actor_id, **body.model_dump())
        return self.account_snapshot()

    def admin_accounts(self, *, offset=0, limit=25, search='', state='all') -> Page[AccountAdmin]:
        gate(self.execution, 'core.users.view')
        filters = _input(AccountFilter, dict(search=search, state=state))
        rows, count = db.get_all_users_paginated(**pagination(offset, limit), search=filters.search, filter_type=filters.state)
        return Page[AccountAdmin](items=tuple(account_admin(row) for row in rows), total=count)

    def admin_account(self, account_id) -> AccountAdmin:
        gate(self.execution, 'core.users.view')
        from bot.application.errors import _required
        return account_admin(_required(db.get_user_by_id(_input(Identifier, account_id))))

    def set_account_ban(self, account_id, **values) -> AccountAdmin:
        gate(self.execution, 'core.users.manage', mutation=True)
        body = _input(AccountBan, values)
        call(authorization.set_account_banned, actor_id=self.execution.actor_id,
             target_actor_id=_input(Identifier, account_id), banned=body.banned)
        return account_admin(db.get_user_by_id(account_id))

    def roles(self) -> Page[RoleSnapshot]:
        gate(self.execution, 'core.roles.view')
        rows = authorization.role_catalog()
        return Page[RoleSnapshot](items=tuple(role_snapshot(row) for row in rows), total=len(rows))

    def save_role(self, **values) -> RoleSnapshot:
        gate(self.execution, 'core.roles.manage', mutation=True)
        body = _input(RoleDefinition, values)
        call(authorization.save_custom_role, execution=self.execution, **body.model_dump())
        return next(role_snapshot(row) for row in authorization.role_catalog() if row['role_key'] == body.role_key)

    def assign_role(self, account_id, role_key, **values) -> AccountAdmin:
        gate(self.execution, 'core.roles.manage', mutation=True)
        body = _input(RoleAssignment, values)
        call(authorization.set_role, execution=self.execution, target_actor_id=_input(Identifier, account_id),
             role_key=_input(RequestKey, role_key), assigned=body.assigned)
        return account_admin(db.get_user_by_id(account_id))
