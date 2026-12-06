"""Typed native aiohttp routes over the shared application contract."""
from __future__ import annotations

from typing import Literal
from pydantic import Field

from aiohttp import web
from aiohttp_pydantic.decorator import inject_params
from aiohttp_pydantic.oas.typing import r200

from bot.application.contracts import (
    AccountSnapshot, CheckoutResult, GroupSnapshot, Identifier, Limit, OfferSnapshot,
    Offset, OrderSnapshot, Page, ProductSnapshot, PublicModel, RequestKey,
    StartCheckout, StartCheckoutResult, ConfirmCheckout, ApplyPromo, CartSnapshot, AddCartItem, SetCartItem,
    CartMutation, CartCheckout, FormSnapshot, FormVersion, SaveFormAnswer, AttachmentSnapshot,
    FileSnapshot, FileDeleteResult,
    StartPayment, PaymentStartResult, PaymentAttemptSnapshot, PaymentMethodSnapshot,
    InventoryOffer, InventoryAccess, StockSnapshot, UpdateStock, StockMovement, StockPolicy, UpdateStockPolicy, AllocateStock,
)
from .protocol import http_access, validation_error

from .routes_common import routes, typed, EmptyInput, api, response
from . import routes_auth


def session_language() -> str:
    """Resolve runtime language without database/config imports during schema export."""
    from database.requests import get_installation_locale
    return get_installation_locale()


class Session(PublicModel):
    language: str = Field(default_factory=session_language, json_schema_extra={'readOnly': True})
    authenticated: bool
    editor_allowed: bool
    telegram_bot_url: str | None = None
    account_id: int | None = None
    auth_kind: Literal["mini_app", "oidc", "password"] | None = None
    csrf_token: str | None = None


@routes.get('/api/v1/catalog/{kind}/{item_id}/media', name='catalog.media')
@typed
@http_access('public')
async def catalog_media(request, kind: Literal['groups', 'products'], item_id: Identifier, /) -> r200[bytes]:
    """Read media only while its catalog entry is publicly available.

    Tags: catalog
    """
    file = api(request).catalog_media(kind, item_id)
    return web.Response(body=file.content, content_type=file.metadata.mime_type, headers={
        'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store',
        'Content-Disposition': 'inline' if file.metadata.media_type in {'photo', 'video'} else 'attachment',
        'Content-Security-Policy': "default-src 'none'; sandbox"})


class Module(PublicModel):
    id: str
    enabled: bool


class Modules(PublicModel):
    contract_version: Literal[1] = 1
    modules: tuple[Module, ...]


@routes.get("/api/v1/admin/inventory/offers", name="inventory.offers")
@typed
@http_access("user")
async def inventory_offers(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[InventoryOffer]]:
    """List current and archived Offer stock with catalog permissions.

    Tags: inventory
    """
    return response(api(request).inventory_offers(offset=offset, limit=limit))


@routes.get("/api/v1/admin/inventory/access", name="inventory.access")
@typed
@http_access("user")
async def inventory_access(request) -> r200[InventoryAccess]:
    """Read the current account's inventory administration capabilities.

    Tags: inventory
    """
    return response(api(request).inventory_access())


@routes.get("/api/v1/admin/inventory/offers/{offer_id}", name="inventory.get")
@typed
@http_access("user")
async def inventory_stock(request, offer_id: Identifier, /) -> r200[StockSnapshot]:
    """Read Offer stock with catalog permissions.

    Tags: inventory
    """
    return response(api(request).offer_stock(offer_id))


@routes.put("/api/v1/admin/inventory/offers/{offer_id}", name="inventory.update")
@typed
@http_access("user", max_body_bytes=8192)
async def inventory_update(request, offer_id: Identifier, /, body: UpdateStock) -> r200[StockSnapshot]:
    """Adjust stock once against a current version and record its reason.

    Tags: inventory
    """
    return response(api(request).update_offer_stock(offer_id, **body.model_dump()))


@routes.get("/api/v1/admin/inventory/offers/{offer_id}/history", name="inventory.history")
@typed
@http_access("user")
async def inventory_history(request, offer_id: Identifier, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[StockMovement]]:
    """Read the immutable Offer stock history.

    Tags: inventory
    """
    return response(api(request).stock_history(offer_id, offset=offset, limit=limit))


@routes.get("/api/v1/admin/inventory/policy", name="inventory.policy")
@typed
@http_access("user")
async def inventory_policy(request) -> r200[StockPolicy]:
    """Read the reservation duration for new confirmations.

    Tags: inventory
    """
    return response(api(request).stock_policy())


@routes.put("/api/v1/admin/inventory/policy", name="inventory.policy_update")
@typed
@http_access("user", max_body_bytes=8192)
async def inventory_policy_update(request, body: UpdateStockPolicy) -> r200[StockPolicy]:
    """Change the duration for future reservations; existing deadlines stay fixed.

    Tags: inventory
    """
    return response(api(request).update_stock_policy(**body.model_dump()))


@routes.get("/api/v1/admin/inventory/orders/{public_order_id}", name="inventory.order")
@typed
@http_access("user")
async def inventory_order(request, public_order_id: RequestKey, /) -> r200[OrderSnapshot]:
    """Inspect an Order with order view permissions.

    Tags: inventory
    """
    return response(api(request).inventory_order(public_order_id))


@routes.post("/api/v1/admin/inventory/orders/{public_order_id}/allocate", name="inventory.allocate")
@typed
@http_access("user", max_body_bytes=8192)
async def inventory_allocate(request, public_order_id: RequestKey, /, body: AllocateStock) -> r200[OrderSnapshot]:
    """Allocate all stock for a paid shortage Order and resume its fulfillment once.

    Tags: inventory
    """
    return response(api(request).allocate_order_stock(public_order_id, **body.model_dump()))


@routes.get("/api/v1/account", name="account.get")
@typed
@http_access("user")
async def account(request) -> r200[AccountSnapshot]:
    """Read the authenticated account.

    Tags: account
    """
    return response(api(request).account_snapshot())


@routes.get("/api/v1/catalog/groups", name="catalog.groups")
@typed
@http_access("public")
async def groups(request, offset: Offset = 0, limit: Limit = 50) -> r200[Page[GroupSnapshot]]:
    """List available groups.

    Tags: catalog
    """
    return response(api(request).catalog_groups(offset=offset, limit=limit))


@routes.get("/api/v1/catalog/groups/{group_id}/products", name="catalog.products")
@typed
@http_access("public")
async def products(request, group_id: Identifier, /, offset: Offset = 0, limit: Limit = 50) -> r200[Page[ProductSnapshot]]:
    """List available products in a group.

    Tags: catalog
    """
    return response(api(request).products(group_id, offset=offset, limit=limit))


@routes.get("/api/v1/catalog/products/{product_id}", name="catalog.product")
@typed
@http_access("public")
async def product(request, product_id: Identifier, /) -> r200[ProductSnapshot]:
    """Read an available product.

    Tags: catalog
    """
    return response(api(request).product(product_id))


@routes.get("/api/v1/catalog/products/{product_id}/offers", name="catalog.offers")
@typed
@http_access("public")
async def offers(request, product_id: Identifier, /, offset: Offset = 0, limit: Limit = 50) -> r200[Page[OfferSnapshot]]:
    """List visible offers.

    Tags: catalog
    """
    return response(api(request).offers(product_id, offset=offset, limit=limit))


@routes.get("/api/v1/catalog/offers/by-key/{offer_key}", name="catalog.offer_key")
@typed
@http_access("public")
async def offer_key(request, offer_key: RequestKey, /) -> r200[OfferSnapshot]:
    """Resolve a direct offer link by key.

    Tags: catalog
    """
    return response(api(request).offer(offer_key=offer_key, allow_hidden=True))


@routes.get("/api/v1/catalog/offers/{offer_id}", name="catalog.offer")
@typed
@http_access("public")
async def offer(request, offer_id: Identifier, /) -> r200[OfferSnapshot]:
    """Resolve a direct offer link by ID.

    Tags: catalog
    """
    return response(api(request).offer(offer_id=offer_id, allow_hidden=True))


@routes.get("/api/v1/orders", name="orders.list")
@typed
@http_access("user")
async def orders(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[OrderSnapshot]]:
    """List the authenticated account's orders.

    Tags: orders
    """
    return response(api(request).orders(offset=offset, limit=limit))


@routes.get("/api/v1/orders/{public_order_id}", name="orders.get")
@typed
@http_access("user")
async def order(request, public_order_id: RequestKey, /) -> r200[OrderSnapshot]:
    """Read an owned order.

    Tags: orders
    """
    return response(api(request).order(public_order_id))


@routes.post("/api/v1/orders", name="orders.start")
@typed
@http_access("user", max_body_bytes=65536)
async def start(request, body: StartCheckout) -> r200[StartCheckoutResult]:
    """Start or replay checkout using the account's semantic operation key.

    Tags: orders
    """
    return response(api(request).start_checkout(**body.model_dump(exclude_none=True), allow_hidden=True))


@routes.post("/api/v1/orders/{public_order_id}/confirm", name="orders.confirm")
@typed
@http_access("user", max_body_bytes=65536)
async def confirm(request, public_order_id: RequestKey, /, body: ConfirmCheckout) -> r200[CheckoutResult]:
    """Confirm an owned checkout; Core retains finality and replay rules.

    Tags: orders
    """
    return response(api(request).confirm_checkout(public_order_id, quote_version=body.quote_version))


@routes.get("/api/v1/session", name="system.session")
@typed
@http_access("public")
async def session(request) -> r200[Session]:
    """Read the browser session.

    Tags: system
    """
    return await request.app["gimnast_web"].session(request)


@routes.get("/api/v1/modules", name="system.modules")
@typed
@http_access("public")
async def modules(request) -> r200[Modules]:
    """Read installed module availability.

    Tags: system
    """
    return await request.app["gimnast_web"].modules(request)


@routes.get("/api/v1/cart", name="cart.get")
@typed
@http_access("user")
async def cart(request) -> r200[CartSnapshot]:
    """Read the current account cart without creating state.

    Tags: cart
    """
    return response(api(request).cart())


@routes.post("/api/v1/cart/items", name="cart.add")
@typed
@http_access("user")
async def add_cart_item(request, body: AddCartItem) -> r200[CartSnapshot]:
    """Add quantity to one cart offer.

    Tags: cart
    """
    return response(api(request).add_cart_item(**body.model_dump()))


@routes.patch("/api/v1/cart/items/{item_id}", name="cart.set")
@typed
@http_access("user")
async def set_cart_item(request, item_id: Identifier, /, body: SetCartItem) -> r200[CartSnapshot]:
    """Set cart item quantity under its cart version.

    Tags: cart
    """
    return response(api(request).set_cart_item(item_id, **body.model_dump()))


@routes.delete("/api/v1/cart/items/{item_id}", name="cart.remove")
@typed
@http_access("user")
async def remove_cart_item(request, item_id: Identifier, /, body: CartMutation) -> r200[CartSnapshot]:
    """Remove an owned cart item.

    Tags: cart
    """
    return response(api(request).remove_cart_item(item_id, **body.model_dump()))


@routes.delete("/api/v1/cart", name="cart.clear")
@typed
@http_access("user")
async def clear_cart(request, body: CartMutation) -> r200[CartSnapshot]:
    """Clear the current cart using a semantic operation key.

    Tags: cart
    """
    return response(api(request).clear_cart(**body.model_dump()))


@routes.post("/api/v1/cart/checkout", name="cart.checkout")
@typed
@http_access("user")
async def checkout_cart(request, body: CartCheckout) -> r200[StartCheckoutResult]:
    """Pin or replay one cart snapshot; restart explicitly after cancellation.

    Tags: cart
    """
    return response(api(request).checkout_cart(**body.model_dump()))


@routes.post("/api/v1/orders/{public_order_id}/promo", name="orders.promo")
@typed
@http_access("user")
async def apply_promo(request, public_order_id: RequestKey, /, body: ApplyPromo) -> r200[OrderSnapshot]:
    """Requote eligible order lines with one promotion.

    Tags: orders
    """
    return response(api(request).apply_order_promo(public_order_id, **body.model_dump()))


@routes.post("/api/v1/orders/{public_order_id}/cancel", name="orders.cancel")
@typed
@http_access("user")
async def cancel_checkout(request, public_order_id: RequestKey, /, body: EmptyInput) -> r200[OrderSnapshot]:
    """Cancel an unpaid checkout and its mandatory forms.

    Tags: orders
    """
    return response(api(request).cancel_checkout(public_order_id))


@routes.post("/api/v1/orders/{public_order_id}/items/{item_id}/form", name="orders.form")
@typed
@http_access("user")
async def start_form(request, public_order_id: RequestKey, item_id: Identifier, /, body: EmptyInput) -> r200[FormSnapshot]:
    """Start or resume the mandatory form for an owned order item.

    Tags: forms
    """
    return response(api(request).start_order_form(public_order_id, item_id))


@routes.get("/api/v1/forms/{form_session_id}", name="forms.get")
@typed
@http_access("user")
async def form(request, form_session_id: RequestKey, /) -> r200[FormSnapshot]:
    """Read an existing owned checkout form.

    Tags: forms
    """
    return response(api(request).form(form_session_id))


@routes.put("/api/v1/forms/{form_session_id}/answers/{field_key}", name="forms.answer")
@typed
@http_access("user")
async def answer(request, form_session_id: RequestKey, field_key: RequestKey, /, body: SaveFormAnswer) -> r200[FormSnapshot]:
    """Save an answer at an expected form version; media values are attachment IDs.

    Tags: forms
    """
    return response(api(request).save_form_answer(form_session_id, field_key, **body.model_dump()))


@routes.post("/api/v1/forms/{form_session_id}/complete", name="forms.complete")
@typed
@http_access("user")
async def complete_form(request, form_session_id: RequestKey, /, body: FormVersion) -> r200[FormSnapshot]:
    """Validate all mandatory fields and complete the form once.

    Tags: forms
    """
    return response(api(request).complete_form(form_session_id, **body.model_dump()))


@routes.post("/api/v1/forms/{form_session_id}/cancel", name="forms.cancel")
@typed
@http_access("user")
async def cancel_form(request, form_session_id: RequestKey, /, body: FormVersion) -> r200[FormSnapshot]:
    """Cancel the form and its unfinished checkout.

    Tags: forms
    """
    return response(api(request).cancel_form(form_session_id, **body.model_dump()))


@routes.post("/api/v1/forms/{form_session_id}/fields/{field_key}/attachments", name="forms.upload")
@typed
@http_access("user", max_body_bytes=20 * 1024 * 1024 + 65536, timeout_seconds=60)
async def upload(request, form_session_id: RequestKey, field_key: RequestKey, /,
                 expected_version: Identifier, media_type: Literal["photo", "video", "audio", "document"]) -> r200[AttachmentSnapshot]:
    """Upload exactly one multipart file of at most 20 MiB for this answer version.

    Tags: forms
    """
    part, chunks = await multipart_file(request)
    result = await api(request).upload_form_attachment(form_session_id=form_session_id, field_key=field_key,
        expected_version=expected_version, media_type=media_type, mime_type=part.headers.get("Content-Type", "application/octet-stream"),
        file_name=part.filename, chunks=chunks)
    return response(result)


@routes.get("/api/v1/files/{file_id}", name="files.read")
@typed
@http_access("user")
async def file_download(request, file_id: RequestKey, /) -> r200[bytes]:
    """Download a file under its current ownership and domain permissions.

    Tags: files
    """
    from urllib.parse import quote
    result = api(request).read_file(file_id)
    return web.Response(body=result.content, content_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(result.metadata.file_name, safe="")})


@routes.post('/api/v1/files', name='files.upload')
@typed
@http_access('user', max_body_bytes=20 * 1024 * 1024 + 65536, timeout_seconds=60)
async def file_upload(request, media_type: Literal['photo', 'video', 'audio', 'document']) -> r200[FileSnapshot]:
    """Store one bounded multipart file before binding it to an owned record.

    Tags: files
    """
    part, chunks = await multipart_file(request)
    return response(await api(request).upload_file(media_type=media_type,
        mime_type=part.headers.get('Content-Type', 'application/octet-stream'), file_name=part.filename, chunks=chunks))


@routes.delete('/api/v1/files/{file_id}', name='files.delete')
@typed
@http_access('user')
async def file_delete(request, file_id: RequestKey, /) -> r200[FileDeleteResult]:
    """Delete an owned upload only while no domain object retains it.

    Tags: files
    """
    return response(api(request).delete_file(file_id))


async def multipart_file(request):
    if request.content_type != 'multipart/form-data':
        raise web.HTTPUnsupportedMediaType()
    reader = await request.multipart()
    part = await reader.next()
    if part is None or part.name != 'file' or not part.filename:
        raise web.HTTPBadRequest()
    async def chunks():
        while chunk := await part.read_chunk(65536):
            yield bytes(chunk)
        if await reader.next() is not None:
            raise web.HTTPBadRequest()
    return part, chunks()


@routes.get("/api/v1/orders/{public_order_id}/payment-methods", name="orders.payment_methods")
@typed
@http_access("user")
async def payment_methods(request, public_order_id: RequestKey, /) -> r200[Page[PaymentMethodSnapshot]]:
    """List currently available methods for an owned payable order.

    Tags: payments
    """
    return response(api(request).payment_methods(public_order_id))


@routes.get("/api/v1/orders/{public_order_id}/payments", name="orders.payments")
@typed
@http_access("user")
async def payment_attempts(request, public_order_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[PaymentAttemptSnapshot]]:
    """Read existing payment attempts without creating or checking them.

    Tags: payments
    """
    return response(api(request).payment_attempts(public_order_id, offset=offset, limit=limit))


@routes.post("/api/v1/orders/{public_order_id}/payments", name="orders.pay")
@typed
@http_access("user")
async def start_payment(request, public_order_id: RequestKey, /, body: StartPayment) -> r200[PaymentStartResult]:
    """Start or replay one payment attempt without changing accepted prices.

    Tags: payments
    """
    return response(await api(request).start_payment(public_order_id, **body.model_dump()))


@routes.post("/api/v1/payments/{public_intent_id}/check", name="payments.check")
@typed
@http_access("user")
async def check_payment(request, public_intent_id: RequestKey, /, body: EmptyInput) -> r200[PaymentAttemptSnapshot]:
    """Check an owned payment using the shared recovery and finality rules.

    Tags: payments
    """
    return response(await api(request).check_payment(public_intent_id))


from bot.application.support_contracts import (
    SupportThread, SupportMessage, SupportMessageInput, SupportCreate, SupportAdminCreate, SupportStatus, SupportClaim,
)


@routes.get("/api/v1/support", name="support.list")
@typed
@http_access("user")
async def support_list(request, public_order_id: RequestKey | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[SupportThread]]:
    """Support list through the shared support service.

    Tags: support
    """
    return response(api(request).support_threads(user_id=request['gimnast_execution'].actor_id, public_order_id=public_order_id, offset=offset, limit=limit))


@routes.post("/api/v1/support", name="support.create")
@typed
@http_access("user")
async def support_create(request, body: SupportCreate) -> r200[SupportThread]:
    """Support create through the shared support service.

    Tags: support
    """
    return response(api(request).create_support(**body.model_dump()))


@routes.get("/api/v1/support/{thread_id}", name="support.get")
@typed
@http_access("user")
async def support_get(request, thread_id: Identifier, /) -> r200[SupportThread]:
    """Support get through the shared support service.

    Tags: support
    """
    return response(api(request).support_thread(thread_id))


@routes.get("/api/v1/support/{thread_id}/messages", name="support.messages")
@typed
@http_access("user")
async def support_messages(request, thread_id: Identifier, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[SupportMessage]]:
    """Support messages through the shared support service.

    Tags: support
    """
    return response(api(request).support_messages(thread_id, offset=offset, limit=limit))


@routes.post("/api/v1/support/{thread_id}/messages", name="support.send")
@typed
@http_access("user")
async def support_send(request, thread_id: Identifier, /, body: SupportMessageInput) -> r200[SupportMessage]:
    """Support send through the shared support service.

    Tags: support
    """
    return response(api(request).send_support_message(thread_id, **body.model_dump()))


@routes.put("/api/v1/support/{thread_id}/status", name="support.status")
@typed
@http_access("user")
async def support_status(request, thread_id: Identifier, /, body: SupportStatus) -> r200[SupportThread]:
    """Support status through the shared support service.

    Tags: support
    """
    return response(api(request).set_support_status(thread_id, **body.model_dump()))


@routes.get("/api/v1/admin/support", name="support.admin_list")
@typed
@http_access("user")
async def support_admin_list(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[SupportThread]]:
    """Support admin_list through the shared support service.

    Tags: support
    """
    return response(api(request).admin_support_threads(offset=offset, limit=limit))


@routes.post("/api/v1/admin/support", name="support.admin_create")
@typed
@http_access("user")
async def support_admin_create(request, body: SupportAdminCreate) -> r200[SupportThread]:
    """Support admin_create through the shared support service.

    Tags: support
    """
    return response(api(request).admin_create_support(**body.model_dump()))


@routes.post("/api/v1/admin/support/{thread_id}/messages", name="support.reply")
@typed
@http_access("user")
async def support_reply(request, thread_id: Identifier, /, body: SupportMessageInput) -> r200[SupportMessage]:
    """Support reply through the shared support service.

    Tags: support
    """
    return response(api(request).send_support_message(thread_id, as_admin=True, **body.model_dump()))


@routes.post("/api/v1/admin/support/{thread_id}/claim", name="support.claim")
@typed
@http_access("user")
async def support_claim(request, thread_id: Identifier, /, body: EmptyInput) -> r200[SupportClaim]:
    """Support claim through the shared support service.

    Tags: support
    """
    return response(api(request).claim_support(thread_id))


@routes.post("/api/v1/admin/support/{thread_id}/release", name="support.release")
@typed
@http_access("user")
async def support_release(request, thread_id: Identifier, /, body: EmptyInput) -> r200[SupportThread]:
    """Support release through the shared support service.

    Tags: support
    """
    return response(api(request).release_support(thread_id))

from bot.application.accounts_contracts import (AccountCapabilities, Preferences, AccountAdmin, AccountBan,
    RoleSnapshot, RoleDefinition, RoleAssignment)
from bot.application.access_contracts import (AccessSnapshot, QuotaSnapshot, QuotaOperation, QuotaResult,
    ConsumeQuota, GrantAccess, ProvisionQuota, IdempotentAction)


@routes.get("/api/v1/account/capabilities", name="account.capabilities")
@typed
@http_access("user")
async def account_capabilities(request) -> r200[AccountCapabilities]:
    """Account capabilities with current account authority.

    Tags: account
    """
    return response(api(request).account_capabilities())


@routes.put("/api/v1/account/preferences", name="account.preferences")
@typed
@http_access("user")
async def account_preferences(request, body: Preferences) -> r200[AccountSnapshot]:
    """Account preferences with current account authority.

    Tags: account
    """
    return response(api(request).update_preferences(**body.model_dump()))


@routes.get("/api/v1/admin/accounts", name="account.admin_list")
@typed
@http_access("user")
async def account_admin_list(request, offset: Offset = 0, limit: Limit = 25, search: str = "", state: Literal["all", "available", "banned", "bot_blocked"] = "all") -> r200[Page[AccountAdmin]]:
    """Account admin_list with current account authority.

    Tags: account
    """
    return response(api(request).admin_accounts(offset=offset, limit=limit, search=search, state=state))


@routes.get("/api/v1/admin/accounts/{account_id}", name="account.admin_get")
@typed
@http_access("user")
async def account_admin_get(request, account_id: Identifier, /) -> r200[AccountAdmin]:
    """Account admin_get with current account authority.

    Tags: account
    """
    return response(api(request).admin_account(account_id))


@routes.put("/api/v1/admin/accounts/{account_id}/ban", name="account.ban")
@typed
@http_access("user")
async def account_ban(request, account_id: Identifier, /, body: AccountBan) -> r200[AccountAdmin]:
    """Account ban with current account authority.

    Tags: account
    """
    return response(api(request).set_account_ban(account_id, **body.model_dump()))


@routes.get("/api/v1/admin/roles", name="account.roles")
@typed
@http_access("user")
async def account_roles(request) -> r200[Page[RoleSnapshot]]:
    """Account roles with current account authority.

    Tags: account
    """
    return response(api(request).roles())


@routes.put("/api/v1/admin/roles", name="account.save_role")
@typed
@http_access("user")
async def account_save_role(request, body: RoleDefinition) -> r200[RoleSnapshot]:
    """Account save_role with current account authority.

    Tags: account
    """
    return response(api(request).save_role(**body.model_dump()))


@routes.put("/api/v1/admin/accounts/{account_id}/roles/{role_key}", name="account.assign_role")
@typed
@http_access("user")
async def account_assign_role(request, account_id: Identifier, role_key: RequestKey, /, body: RoleAssignment) -> r200[AccountAdmin]:
    """Account assign_role with current account authority.

    Tags: account
    """
    return response(api(request).assign_role(account_id, role_key, **body.model_dump()))


@routes.get("/api/v1/accesses", name="access.list")
@typed
@http_access("user")
async def access_list(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[AccessSnapshot]]:
    """Access list with current account authority.

    Tags: access
    """
    return response(api(request).accesses(offset=offset, limit=limit))


@routes.get("/api/v1/accesses/{grant_id}", name="access.get")
@typed
@http_access("user")
async def access_get(request, grant_id: RequestKey, /) -> r200[AccessSnapshot]:
    """Access get with current account authority.

    Tags: access
    """
    return response(api(request).access(grant_id))


@routes.get("/api/v1/quotas", name="quotas.list")
@typed
@http_access("user")
async def quotas_list(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[QuotaSnapshot]]:
    """Quotas list with current account authority.

    Tags: quotas
    """
    return response(api(request).quotas(offset=offset, limit=limit))


@routes.get("/api/v1/quotas/{quota_id}", name="quotas.get")
@typed
@http_access("user")
async def quotas_get(request, quota_id: RequestKey, /) -> r200[QuotaSnapshot]:
    """Quotas get with current account authority.

    Tags: quotas
    """
    return response(api(request).quota(quota_id))


@routes.get("/api/v1/quotas/{quota_id}/history", name="quotas.history")
@typed
@http_access("user")
async def quotas_history(request, quota_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[QuotaOperation]]:
    """Quotas history with current account authority.

    Tags: quotas
    """
    return response(api(request).quota_history(quota_id, offset=offset, limit=limit))


@routes.post("/api/v1/quotas/consume", name="quotas.consume")
@typed
@http_access("user")
async def quotas_consume(request, body: ConsumeQuota) -> r200[QuotaResult]:
    """Quotas consume with current account authority.

    Tags: quotas
    """
    return response(api(request).consume_quota(**body.model_dump()))


@routes.get("/api/v1/admin/accesses", name="access.admin_list")
@typed
@http_access("user")
async def access_admin_list(request, user_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[AccessSnapshot]]:
    """Access admin_list with current account authority.

    Tags: access
    """
    return response(api(request).admin_accesses(user_id=user_id, offset=offset, limit=limit))


@routes.get("/api/v1/admin/quotas", name="quotas.admin_list")
@typed
@http_access("user")
async def quotas_admin_list(request, user_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[QuotaSnapshot]]:
    """Quotas admin_list with current account authority.

    Tags: quotas
    """
    return response(api(request).admin_quotas(user_id=user_id, offset=offset, limit=limit))


@routes.post("/api/v1/admin/accesses", name="access.grant")
@typed
@http_access("user")
async def access_grant(request, body: GrantAccess) -> r200[AccessSnapshot]:
    """Access grant with current account authority.

    Tags: access
    """
    return response(api(request).grant_access(**body.model_dump()))


@routes.post("/api/v1/admin/quotas", name="quotas.provision")
@typed
@http_access("user")
async def quotas_provision(request, body: ProvisionQuota) -> r200[QuotaSnapshot]:
    """Quotas provision with current account authority.

    Tags: quotas
    """
    return response(api(request).provision_quota(**body.model_dump()))


@routes.post("/api/v1/admin/accesses/{grant_id}/revoke", name="access.revoke")
@typed
@http_access("user")
async def access_revoke(request, grant_id: RequestKey, /, body: IdempotentAction) -> r200[AccessSnapshot]:
    """Access revoke with current account authority.

    Tags: access
    """
    return response(api(request).revoke_access(grant_id, **body.model_dump()))


@routes.post("/api/v1/admin/quota-operations/{operation_id}/compensate", name="quotas.compensate")
@typed
@http_access("user")
async def quotas_compensate(request, operation_id: RequestKey, /, body: IdempotentAction) -> r200[QuotaResult]:
    """Quotas compensate with current account authority.

    Tags: quotas
    """
    return response(api(request).compensate_quota(operation_id, **body.model_dump()))


@routes.get("/api/v1/admin/quotas/{quota_id}/history", name="quotas.admin_history")
@typed
@http_access("user")
async def quotas_admin_history(request, quota_id: RequestKey, /, offset: Offset = 0, limit: Limit = 25) -> r200[Page[QuotaOperation]]:
    """Quotas admin_history with current account authority.

    Tags: quotas
    """
    return response(api(request).quota_history(quota_id, administrative=True, offset=offset, limit=limit))

from bot.application.forms_contracts import (FormDefinition, FormFieldDefinition, FormFieldRecord, FormRevisionInput,
    CreateForm, FormListEntry, StartForm, FormSessionEntry, DefinitionStatus, DeletedResult)
from bot.application.workflows_contracts import (WorkflowDefinition, WorkflowStepInput, WorkflowStep, WorkflowRevisionInput,
    CreateWorkflow, WorkflowListEntry, WorkflowRun, StartWorkflow, WorkflowInput, WorkflowDecision)


@routes.get("/api/v1/forms", name="forms.available")
@typed
@http_access("user")
async def forms_available(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[FormListEntry]]:
    """Forms available using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).available_forms(offset=offset, limit=limit))


@routes.get("/api/v1/form-sessions", name="forms.sessions")
@typed
@http_access("user")
async def forms_sessions(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[FormSessionEntry]]:
    """Forms sessions using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).form_sessions(offset=offset, limit=limit))


@routes.post("/api/v1/forms/{form_id}/start", name="forms.start")
@typed
@http_access("user")
async def forms_start(request, form_id: Identifier, /, body: StartForm) -> r200[FormSnapshot]:
    """Forms start using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).start_form(form_id, **body.model_dump()))


@routes.get("/api/v1/admin/form-sessions", name="forms.admin_sessions")
@typed
@http_access("user")
async def forms_admin_sessions(request, user_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[FormSessionEntry]]:
    """Forms admin_sessions using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).admin_form_sessions(user_id=user_id, offset=offset, limit=limit))


@routes.get("/api/v1/admin/form-sessions/{form_session_id}", name="forms.answers")
@typed
@http_access("user")
async def forms_answers(request, form_session_id: RequestKey, /) -> r200[FormSnapshot]:
    """Forms answers using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).admin_form_answers(form_session_id))


@routes.get("/api/v1/workflows", name="workflows.available")
@typed
@http_access("user")
async def workflows_available(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[WorkflowListEntry]]:
    """Workflows available using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).available_workflows(offset=offset, limit=limit))


@routes.get("/api/v1/workflow-runs", name="workflows.runs")
@typed
@http_access("user")
async def workflows_runs(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[WorkflowRun]]:
    """Workflows runs using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).workflow_runs(offset=offset, limit=limit))


@routes.get("/api/v1/workflow-runs/{run_id}", name="workflows.run")
@typed
@http_access("user")
async def workflows_run(request, run_id: RequestKey, /) -> r200[WorkflowRun]:
    """Workflows run using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).workflow_run(run_id))


@routes.post("/api/v1/workflows/{workflow_key}/start", name="workflows.start")
@typed
@http_access("user")
async def workflows_start(request, workflow_key: RequestKey, /, body: StartWorkflow) -> r200[WorkflowRun]:
    """Workflows start using the pinned domain runtime.

    Tags: workflows
    """
    return response(await api(request).start_workflow(workflow_key, **body.model_dump()))


@routes.post("/api/v1/workflow-runs/{run_id}/input", name="workflows.input")
@typed
@http_access("user")
async def workflows_input(request, run_id: RequestKey, /, body: WorkflowInput) -> r200[WorkflowRun]:
    """Workflows input using the pinned domain runtime.

    Tags: workflows
    """
    return response(await api(request).workflow_input(run_id, **body.model_dump()))


@routes.post("/api/v1/workflow-runs/{run_id}/cancel", name="workflows.cancel")
@typed
@http_access("user")
async def workflows_cancel(request, run_id: RequestKey, /, body: EmptyInput) -> r200[WorkflowRun]:
    """Workflows cancel using the pinned domain runtime.

    Tags: workflows
    """
    return response(await api(request).cancel_workflow(run_id))


@routes.get("/api/v1/admin/workflow-runs", name="workflows.admin_runs")
@typed
@http_access("user")
async def workflows_admin_runs(request, user_id: Identifier | None = None, offset: Offset = 0, limit: Limit = 25) -> r200[Page[WorkflowRun]]:
    """Workflows admin_runs using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).admin_workflow_runs(user_id=user_id, offset=offset, limit=limit))


@routes.get("/api/v1/admin/workflow-runs/{run_id}", name="workflows.admin_run")
@typed
@http_access("user")
async def workflows_admin_run(request, run_id: RequestKey, /) -> r200[WorkflowRun]:
    """Workflows admin_run using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).admin_workflow_run(run_id))


@routes.post("/api/v1/admin/workflows/{workflow_key}/start", name="workflows.admin_start")
@typed
@http_access("user")
async def workflows_admin_start(request, workflow_key: RequestKey, /, body: StartWorkflow) -> r200[WorkflowRun]:
    """Workflows admin_start using the pinned domain runtime.

    Tags: workflows
    """
    return response(await api(request).admin_start_workflow(workflow_key, **body.model_dump()))


@routes.post("/api/v1/admin/workflow-runs/{run_id}/cancel", name="workflows.admin_cancel")
@typed
@http_access("user")
async def workflows_admin_cancel(request, run_id: RequestKey, /, body: EmptyInput) -> r200[WorkflowRun]:
    """Workflows admin_cancel using the pinned domain runtime.

    Tags: workflows
    """
    return response(await api(request).admin_cancel_workflow(run_id))


@routes.post("/api/v1/admin/workflow-runs/{run_id}/retry", name="workflows.retry")
@typed
@http_access("user")
async def workflows_retry(request, run_id: RequestKey, /, body: EmptyInput) -> r200[WorkflowRun]:
    """Workflows retry using the pinned domain runtime.

    Tags: workflows
    """
    return response(await api(request).retry_workflow(run_id))


@routes.post("/api/v1/admin/workflow-runs/{run_id}/decision", name="workflows.decision")
@typed
@http_access("user")
async def workflows_decision(request, run_id: RequestKey, /, body: WorkflowDecision) -> r200[WorkflowRun]:
    """Workflows decision using the pinned domain runtime.

    Tags: workflows
    """
    return response(await api(request).decide_workflow(run_id, **body.model_dump()))


@routes.get("/api/v1/admin/forms", name="forms.admin_list")
@typed
@http_access("user")
async def forms_admin_list(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[FormListEntry]]:
    """Forms admin_list using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).admin_forms(offset=offset, limit=limit))


@routes.post("/api/v1/admin/forms", name="forms.create")
@typed
@http_access("user")
async def forms_create(request, body: CreateForm) -> r200[FormDefinition]:
    """Forms create using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).create_form(**body.model_dump()))


@routes.get("/api/v1/admin/forms/{definition_id}", name="forms.definition")
@typed
@http_access("user")
async def forms_definition(request, definition_id: Identifier, /) -> r200[FormDefinition]:
    """Forms definition using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).form_definition(definition_id))


@routes.post("/api/v1/admin/forms/{definition_id}/revisions", name="forms.clone")
@typed
@http_access("user")
async def forms_clone(request, definition_id: Identifier, /, body: EmptyInput) -> r200[FormDefinition]:
    """Forms clone using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).clone_form_revision(definition_id))


@routes.put("/api/v1/admin/forms/{definition_id}/status", name="forms.status")
@typed
@http_access("user")
async def forms_status(request, definition_id: Identifier, /, body: DefinitionStatus) -> r200[FormDefinition]:
    """Forms status using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).set_form_status(definition_id, **body.model_dump()))


@routes.put("/api/v1/admin/form-revisions/{revision_id}", name="forms.revision")
@typed
@http_access("user")
async def forms_revision(request, revision_id: Identifier, /, body: FormRevisionInput) -> r200[FormDefinition]:
    """Forms revision using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).update_form_revision(revision_id, **body.model_dump()))


@routes.post("/api/v1/admin/form-revisions/{revision_id}/publish", name="forms.publish")
@typed
@http_access("user")
async def forms_publish(request, revision_id: Identifier, /, body: EmptyInput) -> r200[FormDefinition]:
    """Forms publish using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).publish_form(revision_id))


@routes.put("/api/v1/admin/form-revisions/{revision_id}/fields", name="forms.save_field")
@typed
@http_access("user")
async def forms_save_field(request, revision_id: Identifier, /, body: FormFieldDefinition) -> r200[FormFieldRecord]:
    """Forms save_field using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).save_form_field(revision_id, **body.model_dump()))


@routes.delete("/api/v1/admin/form-fields/{item_id}", name="forms.delete_field")
@typed
@http_access("user")
async def forms_delete_field(request, item_id: Identifier, /, body: EmptyInput) -> r200[DeletedResult]:
    """Forms delete_field using the pinned domain runtime.

    Tags: forms
    """
    return response(api(request).delete_form_field(item_id))


@routes.get("/api/v1/admin/workflows", name="workflows.admin_list")
@typed
@http_access("user")
async def workflows_admin_list(request, offset: Offset = 0, limit: Limit = 25) -> r200[Page[WorkflowListEntry]]:
    """Workflows admin_list using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).admin_workflows(offset=offset, limit=limit))


@routes.post("/api/v1/admin/workflows", name="workflows.create")
@typed
@http_access("user")
async def workflows_create(request, body: CreateWorkflow) -> r200[WorkflowDefinition]:
    """Workflows create using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).create_workflow(**body.model_dump()))


@routes.get("/api/v1/admin/workflows/{definition_id}", name="workflows.definition")
@typed
@http_access("user")
async def workflows_definition(request, definition_id: Identifier, /) -> r200[WorkflowDefinition]:
    """Workflows definition using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).workflow_definition(definition_id))


@routes.post("/api/v1/admin/workflows/{definition_id}/revisions", name="workflows.clone")
@typed
@http_access("user")
async def workflows_clone(request, definition_id: Identifier, /, body: EmptyInput) -> r200[WorkflowDefinition]:
    """Workflows clone using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).clone_workflow_revision(definition_id))


@routes.put("/api/v1/admin/workflows/{definition_id}/status", name="workflows.status")
@typed
@http_access("user")
async def workflows_status(request, definition_id: Identifier, /, body: DefinitionStatus) -> r200[WorkflowDefinition]:
    """Workflows status using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).set_workflow_status(definition_id, **body.model_dump()))


@routes.put("/api/v1/admin/workflow-revisions/{revision_id}", name="workflows.revision")
@typed
@http_access("user")
async def workflows_revision(request, revision_id: Identifier, /, body: WorkflowRevisionInput) -> r200[WorkflowDefinition]:
    """Workflows revision using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).update_workflow_revision(revision_id, **body.model_dump()))


@routes.post("/api/v1/admin/workflow-revisions/{revision_id}/publish", name="workflows.publish")
@typed
@http_access("user")
async def workflows_publish(request, revision_id: Identifier, /, body: EmptyInput) -> r200[WorkflowDefinition]:
    """Workflows publish using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).publish_workflow(revision_id))


@routes.put("/api/v1/admin/workflow-revisions/{revision_id}/steps", name="workflows.save_step")
@typed
@http_access("user")
async def workflows_save_step(request, revision_id: Identifier, /, body: WorkflowStepInput) -> r200[WorkflowStep]:
    """Workflows save_step using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).save_workflow_step(revision_id, **body.model_dump()))


@routes.delete("/api/v1/admin/workflow-steps/{item_id}", name="workflows.delete_step")
@typed
@http_access("user")
async def workflows_delete_step(request, item_id: Identifier, /, body: EmptyInput) -> r200[DeletedResult]:
    """Workflows delete_step using the pinned domain runtime.

    Tags: workflows
    """
    return response(api(request).delete_workflow_step(item_id))


from . import routes_marketing

from . import routes_jobs

from . import routes_commerce_admin
from . import routes_resources

from bot.application.access_contracts import ConsumeAccess


@routes.post('/api/v1/accesses/consume', name='access.consume')
@typed
@http_access('user')
async def access_consume(request, body: ConsumeAccess) -> r200[QuotaResult]:
    """Consume a limited access using the same atomic quota service.

    Tags: access
    """
    return response(api(request).consume_access(**body.model_dump()))


@routes.post('/api/v1/admin/forms/{form_id}/sessions', name='forms.admin_start')
@typed
@http_access('user')
async def admin_start_form(request, form_id: Identifier, /, body: StartForm) -> r200[FormSnapshot]:
    """Start an explicit administrator form preview in the ordinary session runtime.

    Tags: forms
    """
    return response(api(request).start_admin_form(form_id, **body.model_dump()))
