"""Shared catalog administration and financial account operations."""
import json
from dataclasses import asdict
from bot.application.contracts import Identifier, RequestKey, Page, OrderSnapshot, PaymentAttemptSnapshot, PaymentMethodSnapshot, PaymentStartResult
from bot.application.errors import _input, _required, BusinessError
from bot.application.domain_base import gate, call, acall, public, page, pagination
from bot.application.commerce_admin_contracts import (
    CreateGroup, UpdateGroup, GroupAdmin, CreateProduct, QuickProduct, UpdateProduct, ProductAdmin, CatalogMedia,
    CreateOffer, UpdateOffer, OfferAdmin, ArchiveCatalog, CatalogSettings, OrderFilters,
    BalanceSnapshot, BalanceOperation, TopupAmount, StartTopup, PaymentAdmin, PaymentEffect,
    PaymentRecovery, ProviderDiagnostic, ProviderConfiguration, ConfigureProvider, ConfigureProviderResult,
    ProviderReview, ProviderOpenPayment, PaymentSummary,
)
from bot.services import catalog, orders, payments, payment_providers
from database import requests as records


def catalog_snapshot(model, row):
    row = dict(_required(row))
    for key in ('name', 'description', 'short_description', 'full_description'):
        if key + '_json' in row:
            row[key] = json.loads(row[key + '_json'])
    asset = row.get('media_file_id') or ''
    return public(model, {**row, 'active': bool(row['is_active']), 'visible': bool(row['is_visible']),
                          'has_media': bool(asset),
                          'media_file_id': asset.removeprefix('app-file:') if asset.startswith('app-file:') else None})


def catalog_change(operation, *args, **kwargs):
    try:
        return call(operation, *args, **kwargs)
    except RuntimeError as exc:
        if str(exc) not in {'product group changed concurrently', 'product changed concurrently', 'offer changed concurrently'}:
            raise
        raise BusinessError('conflict') from None


def payment_snapshot(row):
    from bot.application.api import _attempt
    row = _required(row)
    return public(PaymentAdmin, {**row, **_attempt(row).model_dump()})


class CommerceAdminAPI:
    def set_catalog_media(self, kind, item_id, **values) -> GroupAdmin | ProductAdmin:
        from typing import Literal
        gate(self.execution, 'core.catalog.manage', mutation=True)
        kind = _input(Literal['groups', 'products'], kind)
        body = _input(CatalogMedia, values)
        row = call(records.set_catalog_media_record, kind, _input(Identifier, item_id), body.file_id,
                   actor_id=self.execution.actor_id, expected_version=body.expected_version)
        if row is None:
            raise BusinessError('conflict')
        return catalog_snapshot(GroupAdmin if kind == 'groups' else ProductAdmin, row)

    def admin_catalog_group(self, group_id) -> GroupAdmin:
        gate(self.execution, 'core.catalog.view')
        return catalog_snapshot(GroupAdmin, catalog.get_catalog_group(_input(Identifier, group_id)))

    def admin_catalog_product(self, product_id) -> ProductAdmin:
        gate(self.execution, 'core.catalog.view')
        return catalog_snapshot(ProductAdmin, catalog.get_catalog_product(_input(Identifier, product_id)))

    def admin_catalog_offer(self, offer_id) -> OfferAdmin:
        gate(self.execution, 'core.catalog.view')
        return catalog_snapshot(OfferAdmin, call(catalog.get_catalog_offer_admin, _input(Identifier, offer_id), execution=self.execution))

    def admin_catalog_groups(self, *, offset=0, limit=25) -> Page[GroupAdmin]:
        gate(self.execution, 'core.catalog.view')
        rows, total = call(catalog.list_catalog_admin, 'groups', execution=self.execution, **pagination(offset, limit))
        return Page[GroupAdmin](items=tuple(catalog_snapshot(GroupAdmin, row) for row in rows), total=total)

    def admin_catalog_products(self, *, group_id=None, offset=0, limit=25) -> Page[ProductAdmin]:
        gate(self.execution, 'core.catalog.view')
        rows, total = call(catalog.list_catalog_admin, 'products', execution=self.execution,
            parent_id=_input(Identifier, group_id) if group_id is not None else None, **pagination(offset, limit))
        return Page[ProductAdmin](items=tuple(catalog_snapshot(ProductAdmin, row) for row in rows), total=total)

    def admin_catalog_offers(self, *, product_id=None, offset=0, limit=25) -> Page[OfferAdmin]:
        gate(self.execution, 'core.catalog.view')
        rows, total = call(catalog.list_catalog_admin, 'offers', execution=self.execution,
            parent_id=_input(Identifier, product_id) if product_id is not None else None, **pagination(offset, limit))
        return Page[OfferAdmin](items=tuple(catalog_snapshot(OfferAdmin, row) for row in rows), total=total)

    def create_catalog_group(self, **values) -> GroupAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        return catalog_snapshot(GroupAdmin, call(catalog.create_product_group, _input(CreateGroup, values).model_dump(), execution=self.execution))

    def update_catalog_group(self, group_id, **values) -> GroupAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        body = _input(UpdateGroup, values)
        return catalog_snapshot(GroupAdmin, catalog_change(catalog.update_product_group_definition, _input(Identifier, group_id),
            body.model_dump(exclude={'expected_version'}), execution=self.execution, expected_version=body.expected_version))

    def archive_catalog_group(self, group_id, **values) -> GroupAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        return catalog_snapshot(GroupAdmin, catalog_change(catalog.set_product_group_archived, _input(Identifier, group_id),
            **_input(ArchiveCatalog, values).model_dump(), execution=self.execution))

    def create_catalog_product(self, **values) -> ProductAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        return catalog_snapshot(ProductAdmin, call(catalog.create_product, _input(CreateProduct, values).model_dump(), execution=self.execution))

    def create_quick_product(self, **values) -> ProductAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        return catalog_snapshot(ProductAdmin, call(catalog.create_quick_product, execution=self.execution,
                                                   **_input(QuickProduct, values).model_dump()))

    def update_catalog_product(self, product_id, **values) -> ProductAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        body = _input(UpdateProduct, values)
        return catalog_snapshot(ProductAdmin, catalog_change(catalog.update_product_definition, _input(Identifier, product_id),
            body.model_dump(exclude={'expected_version'}), execution=self.execution, expected_version=body.expected_version))

    def archive_catalog_product(self, product_id, **values) -> ProductAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        return catalog_snapshot(ProductAdmin, catalog_change(catalog.set_product_archived, _input(Identifier, product_id),
            **_input(ArchiveCatalog, values).model_dump(), execution=self.execution))

    def create_catalog_offer(self, **values) -> OfferAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        return catalog_snapshot(OfferAdmin, call(catalog.create_offer, _input(CreateOffer, values).model_dump(), execution=self.execution))

    def update_catalog_offer(self, offer_id, **values) -> OfferAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        body = _input(UpdateOffer, values)
        return catalog_snapshot(OfferAdmin, catalog_change(catalog.update_offer_definition, _input(Identifier, offer_id),
            body.model_dump(exclude={'expected_version'}), execution=self.execution, expected_version=body.expected_version))

    def archive_catalog_offer(self, offer_id, **values) -> OfferAdmin:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        return catalog_snapshot(OfferAdmin, catalog_change(catalog.set_offer_archived, _input(Identifier, offer_id),
            **_input(ArchiveCatalog, values).model_dump(), execution=self.execution))

    def catalog_settings(self) -> CatalogSettings:
        gate(self.execution, 'core.catalog.view')
        return CatalogSettings(enabled=catalog.catalog_summary()['enabled'])

    def set_catalog_settings(self, **values) -> CatalogSettings:
        gate(self.execution, 'core.catalog.manage', mutation=True)
        body = _input(CatalogSettings, values)
        return CatalogSettings(enabled=call(catalog.set_catalog_enabled, body.enabled, execution=self.execution))

    def _admin_order_snapshot(self, row) -> OrderSnapshot:
        from bot.application.api import _order
        from bot.services.authorization import actor_has_permission
        from bot.services.fulfillment import can_finish_manual_order
        allowed = actor_has_permission(self.execution.actor_id, 'core.orders.manage') and can_finish_manual_order(row)
        return _order(row, can_fulfill_manually=allowed)

    def admin_orders(self, *, offset=0, limit=25, **filters) -> Page[OrderSnapshot]:
        gate(self.execution, 'core.orders.view')
        rows, total = call(orders.list_orders_admin, execution=self.execution,
            **_input(OrderFilters, filters).model_dump(), **pagination(offset, limit))
        return Page[OrderSnapshot](items=tuple(self._admin_order_snapshot(row) for row in rows), total=total)

    def admin_order(self, public_order_id) -> OrderSnapshot:
        gate(self.execution, 'core.orders.view')
        return self._admin_order_snapshot(_required(call(orders.get_order_admin, execution=self.execution, public_order_id=_input(RequestKey, public_order_id))))

    async def finish_manual_order(self, public_order_id) -> OrderSnapshot:
        from bot.services.fulfillment import finish_manual_order
        gate(self.execution, 'core.orders.manage', mutation=True)
        return self._admin_order_snapshot(await acall(finish_manual_order, _input(RequestKey, public_order_id), execution=self.execution))

    def admin_cancel_order(self, public_order_id) -> OrderSnapshot:
        gate(self.execution, 'core.orders.manage', mutation=True)
        current = _required(call(orders.get_order_admin, execution=self.execution, public_order_id=_input(RequestKey, public_order_id)))
        return self._admin_order_snapshot(call(orders.cancel_order_admin, current['id'], execution=self.execution))

    def balance(self) -> Page[BalanceSnapshot]:
        gate(self.execution)
        rows = call(payments.user_balance_summary, self.execution)
        return Page[BalanceSnapshot](items=tuple(public(BalanceSnapshot, row) for row in rows), total=len(rows))

    def balance_history(self, *, offset=0, limit=25) -> Page[BalanceOperation]:
        gate(self.execution)
        return page(BalanceOperation, call(payments.list_user_balance_operations, self.execution, **pagination(offset, limit)))

    def topup_methods(self, **values) -> Page[PaymentMethodSnapshot]:
        gate(self.execution)
        rows = call(payments.list_available_topup_methods, execution=self.execution, **_input(TopupAmount, values).model_dump())
        return Page[PaymentMethodSnapshot](items=tuple(PaymentMethodSnapshot(**{k: getattr(row, k) for k in PaymentMethodSnapshot.model_fields}) for row in rows), total=len(rows))

    async def start_topup(self, **values) -> PaymentStartResult:
        from bot.application.api import _attempt
        from bot.extensions.runtime_context import ensure_mutation_allowed
        call(ensure_mutation_allowed, 'balance.topup')
        result = await acall(payments.start_balance_topup, execution=self.execution, **_input(StartTopup, values).model_dump())
        return PaymentStartResult(intent=_attempt(result.intent), created=result.created, confirmed=result.finalized)

    def payment(self, public_intent_id) -> PaymentAttemptSnapshot:
        from bot.application.api import _attempt
        return _attempt(_required(call(payments.get_payment_intent_for_user, _input(RequestKey, public_intent_id), execution=self.execution)))

    def payments(self, *, offset=0, limit=25) -> Page[PaymentSummary]:
        gate(self.execution)
        from bot.application.api import _attempt
        rows, total = records.list_payment_intent_records(user_id=self.execution.actor_id, **pagination(offset, limit))
        return Page[PaymentSummary](items=tuple(PaymentSummary(**_attempt(payments.hydrate_payment_intent(row)).model_dump(),
                                                             purpose=row['purpose']) for row in rows), total=total)

    async def confirm_demo_payment(self, public_intent_id) -> PaymentAttemptSnapshot:
        from bot.application.api import _attempt
        from bot.extensions.runtime_context import ensure_mutation_allowed
        call(ensure_mutation_allowed, 'payments.demo')
        return _attempt(await acall(payments.confirm_demo_payment, _input(RequestKey, public_intent_id), execution=self.execution))

    def admin_payments(self, *, user_id=None, offset=0, limit=25) -> Page[PaymentAdmin]:
        gate(self.execution, 'core.payments.view')
        rows, total = call(payments.list_payment_intents_admin, execution=self.execution,
            user_id=_input(Identifier, user_id) if user_id is not None else None, **pagination(offset, limit))
        return Page[PaymentAdmin](items=tuple(payment_snapshot(row) for row in rows), total=total)

    def admin_payment(self, public_intent_id) -> PaymentAdmin:
        gate(self.execution, 'core.payments.view')
        return payment_snapshot(call(payments.get_payment_intent_admin, execution=self.execution, public_intent_id=_input(RequestKey, public_intent_id)))

    def admin_payment_effects(self, public_intent_id) -> Page[PaymentEffect]:
        row = self.admin_payment(public_intent_id)
        effects = records.list_payment_effect_records(row.id)
        return Page[PaymentEffect](items=tuple(public(PaymentEffect, row) for row in effects), total=len(effects))

    def admin_balance(self, account_id) -> Page[BalanceSnapshot]:
        gate(self.execution, 'core.payments.view')
        account_id = _input(Identifier, account_id)
        _required(records.get_user_by_id(account_id))
        rows = records.get_user_balances_record(account_id)
        return Page[BalanceSnapshot](items=tuple(public(BalanceSnapshot, row) for row in rows), total=len(rows))

    def admin_balance_history(self, account_id, *, offset=0, limit=25) -> Page[BalanceOperation]:
        gate(self.execution, 'core.payments.view')
        account_id = _input(Identifier, account_id)
        _required(records.get_user_by_id(account_id))
        return page(BalanceOperation, records.list_balance_operation_records(account_id, **pagination(offset, limit)))

    async def recover_payments(self) -> PaymentRecovery:
        gate(self.execution, 'core.payments.manage', mutation=True)
        return PaymentRecovery(**asdict(await acall(payments.recover_payment_runtime, execution=self.execution, limit=10)))

    def payment_providers(self) -> Page[ProviderDiagnostic]:
        gate(self.execution, 'core.payments.view')
        rows = payment_providers.provider_diagnostics()
        return Page[ProviderDiagnostic](items=tuple(public(ProviderDiagnostic, {
            **row, 'purposes': tuple(row['purposes']), 'currencies': tuple(row['currencies'])}) for row in rows), total=len(rows))

    def configure_payment_provider(self, provider_id, **values) -> ConfigureProviderResult:
        gate(self.execution, 'core.payments.manage', mutation=True)
        body = _input(ConfigureProvider, values)
        try:
            result = call(payment_providers.configure_stock_payment_provider, _input(RequestKey, provider_id), body.patch,
                          execution=self.execution, confirmation=body.confirmation)
        except payment_providers.ProviderConfigurationReviewRequired as exc:
            review = {**exc.review, 'items': tuple(public(ProviderOpenPayment, row) for row in exc.review['items'])}
            return ConfigureProviderResult(review=public(ProviderReview, review))
        return ConfigureProviderResult(configuration=ProviderConfiguration(**result))


    def _admin_order_history(self, public_order_id, section, offset, limit):
        gate(self.execution, 'core.orders.view')
        row = _required(call(orders.get_order_admin, execution=self.execution, public_order_id=_input(RequestKey, public_order_id)))
        return call(orders.list_order_history_admin, execution=self.execution, order_id=row['id'], section=section,
                    **pagination(offset, limit))

    def admin_order_payments(self, public_order_id, *, offset=0, limit=25):
        from bot.application.commerce_admin_contracts import PaymentAdmin
        rows, total = self._admin_order_history(public_order_id, 'payments', offset, limit)
        return Page[PaymentAdmin](items=tuple(payment_snapshot(payments.hydrate_payment_intent(row)) for row in rows), total=total)

    def admin_order_forms(self, public_order_id, *, offset=0, limit=25):
        from bot.application.forms_contracts import FormSessionEntry
        rows, total = self._admin_order_history(public_order_id, 'forms', offset, limit)
        return Page[FormSessionEntry](items=tuple(public(FormSessionEntry, row) for row in rows), total=total)

    def admin_order_jobs(self, public_order_id, *, offset=0, limit=25):
        from bot.application.jobs_contracts import JobSnapshot
        rows, total = self._admin_order_history(public_order_id, 'jobs', offset, limit)
        return Page[JobSnapshot](items=tuple(public(JobSnapshot, row) for row in rows), total=total)

    def admin_order_events(self, public_order_id, *, offset=0, limit=25):
        from bot.application.jobs_contracts import EventSnapshot
        rows, total = self._admin_order_history(public_order_id, 'events', offset, limit)
        return Page[EventSnapshot](items=tuple(public(EventSnapshot, row) for row in rows), total=total)

    def admin_order_accesses(self, public_order_id, *, offset=0, limit=25):
        from bot.application.access_contracts import AccessSnapshot
        from bot.services.access import hydrate_access_grant
        rows, total = self._admin_order_history(public_order_id, 'access', offset, limit)
        return Page[AccessSnapshot](items=tuple(public(AccessSnapshot, hydrate_access_grant(row)) for row in rows), total=total)
