"""Catalog and financial routes; no client-controlled finalizers."""
from __future__ import annotations
from aiohttp_pydantic.oas.typing import r200
from bot.application.contracts import Identifier, RequestKey, Offset, Limit, Page, OrderSnapshot, PaymentMethodSnapshot, PaymentAttemptSnapshot, PaymentStartResult
from bot.application.commerce_admin_contracts import (
    GroupAdmin, ProductAdmin, OfferAdmin, CreateGroup, CreateProduct, QuickProduct, CreateOffer, UpdateGroup,
    UpdateProduct, UpdateOffer, ArchiveCatalog, CatalogSettings, BalanceSnapshot, BalanceOperation,
    StartTopup, PaymentAdmin, PaymentEffect, PaymentRecovery, ProviderDiagnostic, ConfigureProvider,
    ConfigureProviderResult, PaymentSummary,
)
from .protocol import http_access
from .routes_common import routes, typed, api, response, EmptyInput
from typing import Literal
from bot.application.commerce_admin_contracts import CatalogMedia, CatalogMediaResult


@routes.put('/api/v1/admin/catalog/{kind}/{item_id}/media', name='catalog.admin.media')
@typed
@http_access('user')
async def catalog_media(request, kind: Literal['groups', 'products'], item_id: Identifier, /, body: CatalogMedia) -> r200[CatalogMediaResult]:
    """Bind an owned common file to a versioned catalog record.

    Tags: commerce
    """
    return response(CatalogMediaResult(record=api(request).set_catalog_media(kind, item_id, **body.model_dump())))


@routes.get("/api/v1/admin/catalog/groups", name="catalog.admin_api_groups")
@typed
@http_access("user")
async def groups(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[GroupAdmin]]:
    """Groups under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_catalog_groups(offset=offset, limit=limit))


@routes.get("/api/v1/admin/catalog/groups/{group_id}", name="catalog.admin_api_group")
@typed
@http_access("user")
async def group(request, group_id: Identifier, /) -> r200[GroupAdmin]:
    """Group under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_catalog_group(group_id))


@routes.post("/api/v1/admin/catalog/groups", name="catalog.admin_api_group_create")
@typed
@http_access("user")
async def group_create(request, body: CreateGroup) -> r200[GroupAdmin]:
    """Group create under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).create_catalog_group(**body.model_dump()))


@routes.put("/api/v1/admin/catalog/groups/{group_id}", name="catalog.admin_api_group_update")
@typed
@http_access("user")
async def group_update(request, group_id: Identifier, /, body: UpdateGroup) -> r200[GroupAdmin]:
    """Group update under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).update_catalog_group(group_id, **body.model_dump()))


@routes.put("/api/v1/admin/catalog/groups/{group_id}/archive", name="catalog.admin_api_group_archive")
@typed
@http_access("user")
async def group_archive(request, group_id: Identifier, /, body: ArchiveCatalog) -> r200[GroupAdmin]:
    """Group archive under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).archive_catalog_group(group_id, **body.model_dump()))


@routes.get("/api/v1/admin/catalog/products", name="catalog.admin_api_products")
@typed
@http_access("user")
async def products(request, group_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[ProductAdmin]]:
    """Products under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_catalog_products(group_id=group_id, offset=offset, limit=limit))


@routes.get("/api/v1/admin/catalog/products/{product_id}", name="catalog.admin_api_product")
@typed
@http_access("user")
async def product(request, product_id: Identifier, /) -> r200[ProductAdmin]:
    """Product under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_catalog_product(product_id))


@routes.post("/api/v1/admin/catalog/products", name="catalog.admin_api_product_create")
@typed
@http_access("user")
async def product_create(request, body: CreateProduct) -> r200[ProductAdmin]:
    """Product create under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).create_catalog_product(**body.model_dump()))


@routes.post("/api/v1/admin/catalog/quick-products", name="catalog.admin_api_quick_product")
@typed
@http_access("user")
async def quick_product(request, body: QuickProduct) -> r200[ProductAdmin]:
    """Publish a product and its default offer in one seller submission.

    Tags: commerce
    """
    return response(api(request).create_quick_product(**body.model_dump()))


@routes.put("/api/v1/admin/catalog/products/{product_id}", name="catalog.admin_api_product_update")
@typed
@http_access("user")
async def product_update(request, product_id: Identifier, /, body: UpdateProduct) -> r200[ProductAdmin]:
    """Product update under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).update_catalog_product(product_id, **body.model_dump()))


@routes.put("/api/v1/admin/catalog/products/{product_id}/archive", name="catalog.admin_api_product_archive")
@typed
@http_access("user")
async def product_archive(request, product_id: Identifier, /, body: ArchiveCatalog) -> r200[ProductAdmin]:
    """Product archive under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).archive_catalog_product(product_id, **body.model_dump()))


@routes.get("/api/v1/admin/catalog/offers", name="catalog.admin_api_offers")
@typed
@http_access("user")
async def offers(request, product_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[OfferAdmin]]:
    """Offers under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_catalog_offers(product_id=product_id, offset=offset, limit=limit))


@routes.get("/api/v1/admin/catalog/offers/{offer_id}", name="catalog.admin_api_offer")
@typed
@http_access("user")
async def offer(request, offer_id: Identifier, /) -> r200[OfferAdmin]:
    """Offer under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_catalog_offer(offer_id))


@routes.post("/api/v1/admin/catalog/offers", name="catalog.admin_api_offer_create")
@typed
@http_access("user")
async def offer_create(request, body: CreateOffer) -> r200[OfferAdmin]:
    """Offer create under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).create_catalog_offer(**body.model_dump()))


@routes.put("/api/v1/admin/catalog/offers/{offer_id}", name="catalog.admin_api_offer_update")
@typed
@http_access("user")
async def offer_update(request, offer_id: Identifier, /, body: UpdateOffer) -> r200[OfferAdmin]:
    """Offer update under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).update_catalog_offer(offer_id, **body.model_dump()))


@routes.put("/api/v1/admin/catalog/offers/{offer_id}/archive", name="catalog.admin_api_offer_archive")
@typed
@http_access("user")
async def offer_archive(request, offer_id: Identifier, /, body: ArchiveCatalog) -> r200[OfferAdmin]:
    """Offer archive under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).archive_catalog_offer(offer_id, **body.model_dump()))


@routes.get("/api/v1/admin/catalog/settings", name="catalog.admin_api_settings")
@typed
@http_access("user")
async def settings(request) -> r200[CatalogSettings]:
    """Settings under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).catalog_settings())


@routes.put("/api/v1/admin/catalog/settings", name="catalog.admin_api_settings_save")
@typed
@http_access("user")
async def settings_save(request, body: CatalogSettings) -> r200[CatalogSettings]:
    """Settings save under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).set_catalog_settings(**body.model_dump()))


@routes.get("/api/v1/admin/orders", name="orders.admin_api_orders")
@typed
@http_access("user")
async def orders(request, offset: Offset = 0, limit: Limit = 25, user_id: Identifier | None = None, group_id: Identifier | None = None, product_id: Identifier | None = None, offer_id: Identifier | None = None, checkout_status: str | None = None, payment_status: str | None = None, fulfillment_status: str | None = None, free_only: bool | None = None, created_from: str | None = None, created_before: str | None = None) -> r200[Page[OrderSnapshot]]:
    """Orders under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_orders(offset=offset, limit=limit, user_id=user_id, group_id=group_id, product_id=product_id, offer_id=offer_id, checkout_status=checkout_status, payment_status=payment_status, fulfillment_status=fulfillment_status, free_only=free_only, created_from=created_from, created_before=created_before))


@routes.get("/api/v1/admin/orders/{public_order_id}", name="orders.admin_api_order")
@typed
@http_access("user")
async def order(request, public_order_id: RequestKey, /) -> r200[OrderSnapshot]:
    """Order under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_order(public_order_id))


@routes.post("/api/v1/admin/orders/{public_order_id}/fulfill", name="orders.admin_api_fulfill_manual")
@typed
@http_access("user")
async def fulfill_manual(request, public_order_id: RequestKey, /, body: EmptyInput) -> r200[OrderSnapshot]:
    """Mark the order's waiting manual deliveries fulfilled.

    Tags: commerce
    """
    return response(await api(request).finish_manual_order(public_order_id))


@routes.post("/api/v1/admin/orders/{public_order_id}/cancel", name="orders.admin_api_order_cancel")
@typed
@http_access("user")
async def order_cancel(request, public_order_id: RequestKey, /, body: EmptyInput) -> r200[OrderSnapshot]:
    """Order cancel under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_cancel_order(public_order_id))


@routes.get("/api/v1/balance", name="balance.admin_api_balance")
@typed
@http_access("user")
async def balance(request) -> r200[Page[BalanceSnapshot]]:
    """Balance under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).balance())


@routes.get("/api/v1/balance/history", name="balance.admin_api_balance_history")
@typed
@http_access("user")
async def balance_history(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[BalanceOperation]]:
    """Balance history under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).balance_history(offset=offset, limit=limit))


@routes.get("/api/v1/balance/topup-methods", name="balance.admin_api_topup_methods")
@typed
@http_access("user")
async def topup_methods(request, amount_minor: Identifier, currency: str) -> r200[Page[PaymentMethodSnapshot]]:
    """Topup methods under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).topup_methods(amount_minor=amount_minor, currency=currency))


@routes.post("/api/v1/balance/topups", name="balance.admin_api_topup")
@typed
@http_access("user")
async def topup(request, body: StartTopup) -> r200[PaymentStartResult]:
    """Topup under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(await api(request).start_topup(**body.model_dump()))


@routes.get("/api/v1/payments", name="payments.admin_api_payments")
@typed
@http_access("user")
async def payments(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[PaymentSummary]]:
    """Payments under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).payments(offset=offset, limit=limit))


@routes.get("/api/v1/payments/{public_intent_id}", name="payments.admin_api_payment")
@typed
@http_access("user")
async def payment(request, public_intent_id: RequestKey, /) -> r200[PaymentAttemptSnapshot]:
    """Payment under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).payment(public_intent_id))


@routes.post("/api/v1/payments/{public_intent_id}/confirm-demo", name="payments.admin_api_demo")
@typed
@http_access("user")
async def demo(request, public_intent_id: RequestKey, /, body: EmptyInput) -> r200[PaymentAttemptSnapshot]:
    """Demo under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(await api(request).confirm_demo_payment(public_intent_id))


@routes.get("/api/v1/admin/payments", name="payments.admin_api_payments_admin")
@typed
@http_access("user")
async def payments_admin(request, user_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[PaymentAdmin]]:
    """Payments admin under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_payments(user_id=user_id, offset=offset, limit=limit))


@routes.get("/api/v1/admin/payments/providers", name="payments.admin_api_providers")
@typed
@http_access("user")
async def providers(request) -> r200[Page[ProviderDiagnostic]]:
    """Providers under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).payment_providers())


@routes.put("/api/v1/admin/payments/providers/{provider_id}", name="payments.admin_api_provider_save")
@typed
@http_access("user")
async def provider_save(request, provider_id: RequestKey, /, body: ConfigureProvider) -> r200[ConfigureProviderResult]:
    """Provider save under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).configure_payment_provider(provider_id, **body.model_dump()))


@routes.post("/api/v1/admin/payments/recovery", name="payments.admin_api_recovery")
@typed
@http_access("user")
async def recovery(request, body: EmptyInput) -> r200[PaymentRecovery]:
    """Recovery under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(await api(request).recover_payments())


@routes.get("/api/v1/admin/payments/{public_intent_id}", name="payments.admin_api_payment_admin")
@typed
@http_access("user")
async def payment_admin(request, public_intent_id: RequestKey, /) -> r200[PaymentAdmin]:
    """Payment admin under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_payment(public_intent_id))


@routes.get("/api/v1/admin/payments/{public_intent_id}/effects", name="payments.admin_api_payment_effects")
@typed
@http_access("user")
async def payment_effects(request, public_intent_id: RequestKey, /) -> r200[Page[PaymentEffect]]:
    """Payment effects under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_payment_effects(public_intent_id))


@routes.get("/api/v1/admin/accounts/{account_id}/balance", name="balance.admin_api_balance_admin")
@typed
@http_access("user")
async def balance_admin(request, account_id: Identifier, /) -> r200[Page[BalanceSnapshot]]:
    """Balance admin under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_balance(account_id))


@routes.get("/api/v1/admin/accounts/{account_id}/balance/history", name="balance.admin_api_balance_admin_history")
@typed
@http_access("user")
async def balance_admin_history(request, account_id: Identifier, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[BalanceOperation]]:
    """Balance admin history under the domain permission and ownership rules.

    Tags: commerce
    """
    return response(api(request).admin_balance_history(account_id, offset=offset, limit=limit))


from bot.application.forms_contracts import FormSessionEntry
from bot.application.jobs_contracts import JobSnapshot, EventSnapshot
from bot.application.access_contracts import AccessSnapshot


@routes.get('/api/v1/admin/orders/{public_order_id}/payments', name='orders.history_payments')
@typed
@http_access('user')
async def order_payments(request, public_order_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[PaymentAdmin]]:
    """Read linked payments with both Order and domain permissions.

    Tags: commerce
    """
    return response(api(request).admin_order_payments(public_order_id, offset=offset, limit=limit))


@routes.get('/api/v1/admin/orders/{public_order_id}/forms', name='orders.history_forms')
@typed
@http_access('user')
async def order_forms(request, public_order_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[FormSessionEntry]]:
    """Read linked forms with both Order and domain permissions.

    Tags: commerce
    """
    return response(api(request).admin_order_forms(public_order_id, offset=offset, limit=limit))


@routes.get('/api/v1/admin/orders/{public_order_id}/jobs', name='orders.history_jobs')
@typed
@http_access('user')
async def order_jobs(request, public_order_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[JobSnapshot]]:
    """Read linked jobs with both Order and domain permissions.

    Tags: commerce
    """
    return response(api(request).admin_order_jobs(public_order_id, offset=offset, limit=limit))


@routes.get('/api/v1/admin/orders/{public_order_id}/events', name='orders.history_events')
@typed
@http_access('user')
async def order_events(request, public_order_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[EventSnapshot]]:
    """Read linked events with both Order and domain permissions.

    Tags: commerce
    """
    return response(api(request).admin_order_events(public_order_id, offset=offset, limit=limit))


@routes.get('/api/v1/admin/orders/{public_order_id}/accesses', name='orders.history_accesses')
@typed
@http_access('user')
async def order_accesses(request, public_order_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[AccessSnapshot]]:
    """Read linked accesses with both Order and domain permissions.

    Tags: commerce
    """
    return response(api(request).admin_order_accesses(public_order_id, offset=offset, limit=limit))
