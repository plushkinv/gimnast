"""Public in-process Business API for composition-authenticated callers.

Composition supplies an authenticated ExecutionContext separately from business
arguments. This module does not authenticate or deserialize client identity.
Results contain explicit public fields, never database or provider snapshots.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal, Mapping, TypeVar

from pydantic import TypeAdapter, ValidationError
from bot.application.context import ExecutionContext
from bot.application.contracts import (
    AccountSnapshot, CheckoutResult, GroupSnapshot, OfferSnapshot, OrderSnapshot,
    Page, ProductSnapshot, StartCheckoutResult, StartCheckout, Pagination, Identifier, RequestKey,
    OrderItemSnapshot, CartSnapshot, CartItemSnapshot, AddCartItem, SetCartItem, CartMutation, CartCheckout,
    ConfirmCheckout, ApplyPromo, FormSnapshot, FormFieldSnapshot, FormChoice, FormAnswerSnapshot,
    FormVersion, SaveFormAnswer, PaymentMethodSnapshot, PaymentAttemptSnapshot, StartPayment, PaymentStartResult,
    AttachmentSnapshot, FileSnapshot, FileContent, FileDeleteResult, StockSnapshot, InventoryOffer, InventoryAccess, UpdateStock, StockMovement, StockPolicy, UpdateStockPolicy, AllocateStock,
)
from bot.services import catalog, orders, carts
from database.requests import get_account_snapshot


from bot.application.errors import BusinessError, _input, _business_call, _business_await, _required
from bot.application.support_api import SupportAPI
from bot.application.accounts_api import AccountsAPI
from bot.application.access_api import AccessAPI
from bot.application.forms_api import FormsAPI
from bot.application.workflows_api import WorkflowsAPI
from bot.application.marketing_api import MarketingAPI
from bot.application.broadcast_api import BroadcastAPI
from bot.application.jobs_api import JobsAPI
from bot.application.commerce_admin_api import CommerceAdminAPI
from bot.application.resources_api import ResourcesAPI


def _group(row: Mapping[str, Any]) -> GroupSnapshot:
    return GroupSnapshot(
        id=row["id"], key=row["group_key"], name=row["name"],
        description=row["description"],
        **_catalog_media(row, 'groups'),
    )


def _product(row: Mapping[str, Any]) -> ProductSnapshot:
    return ProductSnapshot(
        id=row["id"], group_id=row["group_id"], key=row["product_key"],
        name=row["name"], short_description=row["short_description"],
        min_price_minor=row.get("min_price_minor"), price_currency=row.get("price_currency"),
        price_varies=bool(row.get("price_varies")), sold_out=bool(row.get("sold_out")),
        full_description=row["full_description"],
        **_catalog_media(row, 'products'),
    )


def _catalog_media(row, kind):
    return {'media_url': f'/api/v1/catalog/{kind}/{row["id"]}/media', 'media_type': row['media_type']} \
        if str(row.get('media_file_id') or '').startswith('app-file:') else {}


def _offer(row: Mapping[str, Any]) -> OfferSnapshot:
    return OfferSnapshot(
        id=row["id"], product_id=row["product_id"], group_id=row["group_id"],
        key=row["offer_key"], product_name=row.get("product_name", ""), name=row["name"], description=row["description"],
        price_minor=row["price_minor"], currency=row["currency"],
        purchase_limit=row["purchase_limit"], quantity_mode=row["quantity_mode"],
        requires_form=row["pre_payment_form_revision_id"] is not None,
        stock_enabled=bool(row["stock_enabled"]), available_quantity=row["available_quantity"],
    )


def _order(row: Mapping[str, Any], *, can_fulfill_manually: bool = False) -> OrderSnapshot:
    from database.requests import get_form_session

    items = []
    for item in row["items"]:
        form = get_form_session(item["form_session_id"]) if item["form_session_id"] else None
        items.append(OrderItemSnapshot(
            **{key: item[key] for key in ("id", "position", "group_id", "product_id", "offer_id", "quantity", "quantity_mode",
                "unit_amount_minor", "original_amount_minor", "discount_amount_minor", "payable_amount_minor", "form_session_id", "fulfillment_status")},
            group_name=item["group_name_snapshot"], product_name=item["product_name_snapshot"], offer_name=item["offer_name_snapshot"],
            stock_required=bool(item["stock_required"]), description=item["description_snapshot"], promo_allowed=bool(item["promo_allowed"]),
            requires_form=item["pre_payment_form_revision_id"] is not None, form_status=form["status"] if form else None,
            workflow_run_id=item['workflow_run_id']))
    completed = sum(item.fulfillment_status == "completed" for item in items)
    return OrderSnapshot(
        **{key: row[key] for key in ("public_order_id", "user_id", "quote_version", "version", "stock_status", "stock_expires_at", "original_amount_minor", "discount_percent",
            "discount_amount_minor", "payable_amount_minor", "currency", "promo_code", "checkout_status", "payment_status", "fulfillment_status",
            "created_at", "updated_at", "expires_at", "checkout_completed_at", "payment_attempt_count", "latest_payment_attempt")},
        can_fulfill_manually=can_fulfill_manually, items=tuple(items), fulfilled_item_count=completed, partially_fulfilled=0 < completed < len(items))


def _attempt(row: Mapping[str, Any]) -> PaymentAttemptSnapshot:
    return PaymentAttemptSnapshot(**{key: row.get("intent_id" if key == "public_intent_id" else key) for key in PaymentAttemptSnapshot.model_fields})


@dataclass(frozen=True)
class BusinessAPI(SupportAPI, AccountsAPI, AccessAPI, FormsAPI, WorkflowsAPI, MarketingAPI, BroadcastAPI, JobsAPI, CommerceAdminAPI, ResourcesAPI):
    """Use the shared application with a composition-issued execution context.

    Catalog reads retain the existing public service visibility rules. Account
    and order operations use only the trusted actor, never a client owner ID.
    Authored descriptions remain content; a future UI must handle them safely.
    """

    execution: ExecutionContext

    def __post_init__(self) -> None:
        if not isinstance(self.execution, ExecutionContext):
            raise TypeError("execution must be a trusted ExecutionContext")

    def account_snapshot(self) -> AccountSnapshot:
        actor_id = _business_call(self.execution.require_actor)
        row = _required(get_account_snapshot(actor_id))
        return AccountSnapshot(
            id=row["id"], username=row["username"], first_name=row["first_name"],
            last_name=row["last_name"], locale=row["locale"], timezone=row["timezone"],
            is_banned=bool(row["is_banned"]),
        )

    def catalog_groups(self, *, offset: int = 0, limit: int = 50) -> Page[GroupSnapshot]:
        page = _input(Pagination, {"offset": offset, "limit": limit})
        offset, limit = page.offset, page.limit
        rows, total = _business_call(
            catalog.list_catalog_groups, locale=self.execution.locale,
            offset=offset, limit=limit,
        )
        return Page[GroupSnapshot](items=tuple(_group(row) for row in rows), total=total)

    def catalog_media(self, kind, item_id) -> FileContent:
        from typing import Literal
        from database.db_files import get_asset_file_record
        from database.file_storage import read_file_content
        kind, item_id = _input(Literal['groups', 'products'], kind), _input(Identifier, item_id)
        if kind == 'products':
            self.product(item_id)
            row = catalog.get_catalog_product(item_id)
        else:
            if not self.products(item_id, limit=1).items:
                raise BusinessError('not_found')
            row = catalog.get_catalog_group(item_id)
        file = _required(_business_call(get_asset_file_record, _required(row)['media_file_id']))
        return FileContent(metadata=FileSnapshot(**{key: file[key] for key in FileSnapshot.model_fields}),
                           content=_business_call(read_file_content, file))

    def products(
        self, group_id: int, *, offset: int = 0, limit: int = 50
    ) -> Page[ProductSnapshot]:
        group_id = _input(Identifier, group_id)
        page = _input(Pagination, {"offset": offset, "limit": limit})
        offset, limit = page.offset, page.limit
        rows, total = _business_call(
            catalog.list_catalog_products, group_id, locale=self.execution.locale,
            offset=offset, limit=limit,
        )
        return Page[ProductSnapshot](items=tuple(_product(row) for row in rows), total=total)

    def product(self, product_id: int) -> ProductSnapshot:
        product_id = _input(Identifier, product_id)
        # The common available-offer read already enforces the Product/Group
        # visibility and active/archive rules, including an available Offer.
        offers, _total = _business_call(
            catalog.list_catalog_offers, product_id, locale=self.execution.locale, limit=1,
        )
        if not offers:
            raise BusinessError("not_found")
        row = _business_call(catalog.get_catalog_product, product_id, locale=self.execution.locale)
        return _product(_required(row))

    def offers(
        self, product_id: int, *, offset: int = 0, limit: int = 50
    ) -> Page[OfferSnapshot]:
        product_id = _input(Identifier, product_id)
        page = _input(Pagination, {"offset": offset, "limit": limit})
        offset, limit = page.offset, page.limit
        rows, total = _business_call(
            catalog.list_catalog_offers, product_id, locale=self.execution.locale,
            offset=offset, limit=limit,
        )
        return Page[OfferSnapshot](items=tuple(_offer(row) for row in rows), total=total)

    def offer(
        self, *, offer_id: int | None = None, offer_key: str | None = None,
        allow_hidden: bool = False,
    ) -> OfferSnapshot:
        if (offer_id is None) == (offer_key is None):
            raise BusinessError("invalid_request")
        if offer_id is not None:
            offer_id = _input(Identifier, offer_id)
        if offer_key is not None:
            offer_key = _input(RequestKey, offer_key)
        row = _business_call(
            catalog.get_catalog_offer, offer_id=offer_id, offer_key=offer_key,
            locale=self.execution.locale, allow_hidden=allow_hidden,
        )
        return _offer(_required(row))

    def orders(self, *, offset: int = 0, limit: int = 25) -> Page[OrderSnapshot]:
        page = _input(Pagination, {"offset": offset, "limit": limit})
        offset, limit = page.offset, page.limit
        rows, total = _business_call(
            orders.list_user_orders, self.execution, offset=offset, limit=limit,
        )
        return Page[OrderSnapshot](items=tuple(_order(row) for row in rows), total=total)

    def order(self, public_order_id: str) -> OrderSnapshot:
        public_order_id = _input(RequestKey, public_order_id)
        row = _business_call(
            orders.get_order_for_user, public_order_id, execution=self.execution,
        )
        return _order(_required(row))

    def start_checkout(self, *, idempotency_key: str, items: list[Mapping[str, Any]],
                       promo_code: str | None = None, allow_hidden: bool = False) -> StartCheckoutResult:
        request = _input(StartCheckout, {"idempotency_key": idempotency_key, "items": items, "promo_code": promo_code})
        result = _business_call(orders.start_order_checkout, execution=self.execution,
                               **request.model_dump(exclude_none=True), allow_hidden=allow_hidden)
        return StartCheckoutResult(order=_order(result.order), created=result.created, requires_form=result.requires_form)

    def confirm_checkout(self, public_order_id: str, *, quote_version: int) -> CheckoutResult:
        public_order_id = _input(RequestKey, public_order_id)
        request = _input(ConfirmCheckout, {"quote_version": quote_version})
        result = _business_call(orders.confirm_order_checkout, public_order_id, execution=self.execution, quote_version=request.quote_version)
        return CheckoutResult(order=_order(result.order), changed=result.changed,
                              payment_required=result.payment_required, fulfillment_queued=result.fulfillment_queued)

    def _cart(self, row) -> CartSnapshot:
        items = []
        for item in row["items"]:
            offer = _business_call(catalog.get_catalog_offer, offer_id=item["offer_id"], locale=self.execution.locale, allow_hidden=True) if catalog.catalog_is_available() else None
            items.append(CartItemSnapshot(id=item["id"], offer_id=item["offer_id"], quantity=item["quantity"],
                                         version=item["version"], offer=_offer(offer) if offer else None))
        from database.requests import get_cart_order_record
        previous = get_cart_order_record(user_id=self.execution.require_actor(), cart_version=row["version"])
        issue = None
        if any(not item.offer or (item.offer.stock_enabled and (item.offer.available_quantity or 0) < item.quantity)
               for item in items):
            issue = "unavailable"
        elif len({item.offer.currency for item in items if item.offer}) > 1:
            issue = "mixed_currency"
        return CartSnapshot(version=row["version"], items=tuple(items), checkout_issue=issue,
                            checkout_public_order_id=previous["public_order_id"] if previous else None,
                            checkout_status=previous["checkout_status"] if previous else None)

    def cart(self) -> CartSnapshot:
        return self._cart(_business_call(carts.read_cart, execution=self.execution))

    def add_cart_item(self, *, offer_id: int, quantity: int, expected_version: int, idempotency_key: str) -> CartSnapshot:
        request = _input(AddCartItem, dict(offer_id=offer_id, quantity=quantity, expected_version=expected_version, idempotency_key=idempotency_key))
        return self._cart(_business_call(carts.mutate_cart, execution=self.execution, operation="add", **request.model_dump()))

    def set_cart_item(self, item_id: int, *, quantity: int, expected_version: int, idempotency_key: str) -> CartSnapshot:
        request = _input(SetCartItem, dict(quantity=quantity, expected_version=expected_version, idempotency_key=idempotency_key))
        return self._cart(_business_call(carts.mutate_cart, execution=self.execution, operation="set", item_id=_input(Identifier, item_id), **request.model_dump()))

    def remove_cart_item(self, item_id: int, *, expected_version: int, idempotency_key: str) -> CartSnapshot:
        request = _input(CartMutation, dict(expected_version=expected_version, idempotency_key=idempotency_key))
        return self._cart(_business_call(carts.mutate_cart, execution=self.execution, operation="remove", item_id=_input(Identifier, item_id), **request.model_dump()))

    def clear_cart(self, *, expected_version: int, idempotency_key: str) -> CartSnapshot:
        request = _input(CartMutation, dict(expected_version=expected_version, idempotency_key=idempotency_key))
        return self._cart(_business_call(carts.mutate_cart, execution=self.execution, operation="clear", **request.model_dump()))

    def checkout_cart(self, *, expected_version: int, idempotency_key: str, promo_code: str | None = None, restart: bool = False) -> StartCheckoutResult:
        request = _input(CartCheckout, dict(expected_version=expected_version, idempotency_key=idempotency_key, promo_code=promo_code, restart=restart))
        result = _business_call(carts.checkout_cart, execution=self.execution, **request.model_dump())
        return StartCheckoutResult(order=_order(result.order), created=result.created, requires_form=result.requires_form)

    def apply_order_promo(self, public_order_id: str, *, promo_code: str, quote_version: int) -> OrderSnapshot:
        request = _input(ApplyPromo, dict(promo_code=promo_code, quote_version=quote_version))
        return _order(_business_call(orders.apply_order_promo, _input(RequestKey, public_order_id), execution=self.execution, **request.model_dump()))

    def cancel_checkout(self, public_order_id: str) -> OrderSnapshot:
        return _order(_business_call(orders.cancel_order, _input(RequestKey, public_order_id), execution=self.execution))

    def start_order_form(self, public_order_id: str, item_id: int) -> FormSnapshot:
        from bot.application.forms import start_form_session
        from database.requests import get_form_revision

        order = _required(_business_call(orders.get_order_for_user, _input(RequestKey, public_order_id), execution=self.execution))
        item = _required(next((item for item in order["items"] if item["id"] == _input(Identifier, item_id)), None))
        if not item["pre_payment_form_revision_id"]:
            raise BusinessError("invalid_request")
        revision = _required(get_form_revision(item["pre_payment_form_revision_id"]))
        session = _business_call(start_form_session, revision["form_id"], execution=self.execution, order_id=order["id"], order_item_id=item["id"])
        return self.form(session["form_session_id"])

    def form(self, form_session_id: str) -> FormSnapshot:
        from bot.application.forms import get_owned_form_session
        from bot.application.forms_api import form_snapshot
        session = _business_call(get_owned_form_session, _input(RequestKey, form_session_id), execution=self.execution)
        return form_snapshot(session, self.execution)

    def save_form_answer(self, form_session_id: str, field_key: str, *, value: Any, expected_version: int) -> FormSnapshot:
        from bot.application.forms import save_form_answer
        from bot.application.form_attachments import attachment_answer

        form = self.form(form_session_id)
        field = _required(next((field for field in form.fields if field.key == field_key), None))
        request = _input(SaveFormAnswer, dict(value=value, expected_version=expected_version))
        if field.field_type in {"photo", "video", "audio", "document"}:
            value = _business_call(attachment_answer, _input(RequestKey, request.value), execution=self.execution)
        _business_call(save_form_answer, form_session_id, field_key, value, execution=self.execution, expected_version=request.expected_version)
        return self.form(form_session_id)

    def complete_form(self, form_session_id: str, *, expected_version: int) -> FormSnapshot:
        from bot.application.forms import complete_form_session
        self.form(form_session_id)
        request = _input(FormVersion, dict(expected_version=expected_version))
        _business_call(complete_form_session, form_session_id, execution=self.execution, expected_version=request.expected_version)
        return self.form(form_session_id)

    def cancel_form(self, form_session_id: str, *, expected_version: int) -> FormSnapshot:
        from bot.application.forms import cancel_form_session
        self.form(form_session_id)
        request = _input(FormVersion, dict(expected_version=expected_version))
        _business_call(cancel_form_session, form_session_id, execution=self.execution, expected_version=request.expected_version)
        return self.form(form_session_id)

    async def upload_form_attachment(self, *, form_session_id: str, field_key: str, expected_version: int,
                                     media_type: str, mime_type: str, file_name: str, chunks) -> AttachmentSnapshot:
        from bot.application.form_attachments import upload_form_attachment
        row = await _business_await(upload_form_attachment, execution=self.execution, form_session_id=_input(RequestKey, form_session_id),
            field_key=_input(RequestKey, field_key), expected_version=_input(Identifier, expected_version), media_type=media_type,
            mime_type=mime_type, file_name=file_name, chunks=chunks)
        return AttachmentSnapshot(**{key: row[key] for key in AttachmentSnapshot.model_fields})

    async def upload_file(self, *, media_type: str, mime_type: str, file_name: str, chunks) -> FileSnapshot:
        from bot.application.files import upload_file
        row = await _business_await(upload_file, execution=self.execution, media_type=media_type,
            mime_type=mime_type, file_name=file_name, chunks=chunks)
        return FileSnapshot(**{key: row[key] for key in FileSnapshot.model_fields})

    def read_file(self, file_id: str) -> FileContent:
        from bot.application.files import read_file
        row = _business_call(read_file, _input(RequestKey, file_id), execution=self.execution)
        return FileContent(metadata=FileSnapshot(**{key: row[key] for key in FileSnapshot.model_fields}), content=row['content'])

    def delete_file(self, file_id: str) -> FileDeleteResult:
        from bot.application.files import delete_file
        return FileDeleteResult(deleted=_business_call(delete_file, _input(RequestKey, file_id), execution=self.execution))

    def payment_methods(self, public_order_id: str) -> Page[PaymentMethodSnapshot]:
        from bot.services.payments import list_available_order_payment_methods
        rows = _business_call(list_available_order_payment_methods, _input(RequestKey, public_order_id), execution=self.execution)
        return Page[PaymentMethodSnapshot](items=tuple(PaymentMethodSnapshot(**{key: getattr(row, key) for key in PaymentMethodSnapshot.model_fields}) for row in rows), total=len(rows))

    def payment_attempts(self, public_order_id: str, *, offset: int = 0, limit: int = 25) -> Page[PaymentAttemptSnapshot]:
        from database.requests import list_payment_intent_records
        from bot.services.payments import hydrate_payment_intent
        order = _required(_business_call(orders.get_order_for_user, _input(RequestKey, public_order_id), execution=self.execution))
        page = _input(Pagination, dict(offset=offset, limit=limit))
        rows, total = list_payment_intent_records(order_id=order["id"], user_id=self.execution.require_actor(), **page.model_dump())
        return Page[PaymentAttemptSnapshot](items=tuple(_attempt(hydrate_payment_intent(row)) for row in rows), total=total)

    async def start_payment(self, public_order_id: str, *, provider_id: str, idempotency_key: str, expected_attempt_number: int) -> PaymentStartResult:
        from bot.services.payments import start_order_payment
        request = _input(StartPayment, dict(provider_id=provider_id, idempotency_key=idempotency_key, expected_attempt_number=expected_attempt_number))
        result = await _business_await(start_order_payment, _input(RequestKey, public_order_id), execution=self.execution, **request.model_dump())
        return PaymentStartResult(intent=_attempt(result.intent), created=result.created, confirmed=result.finalized)

    async def check_payment(self, public_intent_id: str) -> PaymentAttemptSnapshot:
        from bot.services.payments import check_payment_intent
        return _attempt(await _business_await(check_payment_intent, _input(RequestKey, public_intent_id), execution=self.execution))


    def inventory_offers(self, *, offset: int = 0, limit: int = 25) -> Page[InventoryOffer]:
        from bot.services.inventory import get_offer_stock
        page = _input(Pagination, {"offset": offset, "limit": limit})
        rows, total = _business_call(catalog.list_catalog_admin, "offers", execution=self.execution,
            locale=self.execution.locale, include_archived=True, **page.model_dump())
        return Page(items=tuple(InventoryOffer(offer=_offer(row), archived=bool(row["is_archived"]),
            stock=self._stock_snapshot(_business_call(get_offer_stock, row["id"], execution=self.execution))) for row in rows), total=total)

    def inventory_access(self) -> InventoryAccess:
        from bot.services.authorization import actor_has_permission
        account = self.account_snapshot()
        manage = not account.is_banned and actor_has_permission(account.id, "core.catalog.manage")
        return InventoryAccess(can_view=actor_has_permission(account.id, "core.catalog.view"), can_manage=manage,
            can_view_orders=actor_has_permission(account.id, "core.orders.view"),
            can_allocate=manage and actor_has_permission(account.id, "core.orders.manage"))

    @staticmethod
    def _stock_snapshot(row) -> StockSnapshot:
        return StockSnapshot(**{key: row[key] for key in StockSnapshot.model_fields})

    def offer_stock(self, offer_id: int) -> StockSnapshot:
        from bot.services.inventory import get_offer_stock
        return self._stock_snapshot(_business_call(get_offer_stock, _input(Identifier, offer_id), execution=self.execution))

    def update_offer_stock(self, offer_id: int, *, enabled: bool, on_hand: int, expected_version: int,
                           reason: str, idempotency_key: str) -> StockSnapshot:
        from bot.services.inventory import update_offer_stock
        request = _input(UpdateStock, dict(enabled=enabled, on_hand=on_hand, expected_version=expected_version,
            reason=reason, idempotency_key=idempotency_key))
        return self._stock_snapshot(_business_call(update_offer_stock, _input(Identifier, offer_id),
            execution=self.execution, **request.model_dump()))

    def stock_history(self, offer_id: int, *, offset: int = 0, limit: int = 25) -> Page[StockMovement]:
        from bot.services.inventory import stock_history
        page = _input(Pagination, dict(offset=offset, limit=limit))
        rows, total = _business_call(stock_history, _input(Identifier, offer_id), execution=self.execution, **page.model_dump())
        return Page(items=tuple(StockMovement(**{key: row[key] for key in StockMovement.model_fields}) for row in rows), total=total)

    def stock_policy(self) -> StockPolicy:
        from bot.services.inventory import get_stock_policy
        return StockPolicy(reservation_seconds=_business_call(get_stock_policy, execution=self.execution))

    def update_stock_policy(self, *, reservation_seconds: int, expected_seconds: int) -> StockPolicy:
        from bot.services.inventory import update_stock_policy
        request = _input(UpdateStockPolicy, dict(reservation_seconds=reservation_seconds, expected_seconds=expected_seconds))
        return StockPolicy(reservation_seconds=_business_call(update_stock_policy, execution=self.execution, **request.model_dump()))

    def inventory_order(self, public_order_id: str) -> OrderSnapshot:
        return _order(_required(_business_call(orders.get_order_admin, public_order_id=_input(RequestKey, public_order_id), execution=self.execution)))

    def allocate_order_stock(self, public_order_id: str, *, expected_version: int) -> OrderSnapshot:
        from bot.services.inventory import allocate_paid_order_stock
        request = _input(AllocateStock, dict(expected_version=expected_version))
        return _order(_business_call(allocate_paid_order_stock, _input(RequestKey, public_order_id),
            execution=self.execution, **request.model_dump()))

__all__ = [
    "AccountSnapshot", "CheckoutResult", "GroupSnapshot", "OfferSnapshot",
    "OrderSnapshot", "Page", "ProductSnapshot", "BusinessAPI",
    "BusinessError", "StartCheckoutResult",
]
