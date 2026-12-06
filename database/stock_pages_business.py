"""Shared page structure, materialized from stock language catalogs."""
from __future__ import annotations

from localization import text as stock_text


def build_pages(locale: str):
    """Database defaults for business administration screens and notices."""
    from typing import Any


    def _button(key: str, label: str, callback: str, row: int, col: int = 0, **layout: Any) -> dict[str, Any]:
        return {"id": key, "label": label, "action_type": "callback", "action_value": callback,
                "row": row, "col": col, "is_hidden": False, **layout}


    def _back(callback: str, row: int = 90) -> dict[str, Any]:
        return _button("back", stock_text('stock.business.0ea5d3b0ea95', locale), callback, row)


    def _page(key: str, text: str, *buttons: dict[str, Any]) -> dict[str, Any]:
        return {"page_key": key, "text": text, "buttons": list(buttons)}


    def _editor(key):
        return _page(key, "<b>{{title}}</b>\n\n{{#error}}⚠️ {{error}}\n\n{{/error}}{{hint}}",
                     _button("fields", "{{#item.is_field}}✏️ {{/item.is_field}}{{#item.is_choice}}🔘 {{/item.is_choice}}{{item.label}}", "{{item.callback}}", 0, repeat="items", columns=2))


    def _pager(prefix: str, row: int = 80, *, suffix: str = "") -> tuple[dict[str, Any], ...]:
        return (
            _button("previous", stock_text("runtime.navigation.previous_page", locale), prefix + ":{{previous_page}}" + suffix, row, when="has_previous"),
            _button("next", stock_text("runtime.navigation.next_page", locale), prefix + ":{{next_page}}" + suffix, row, 1, when="has_next"),
        )


    def _status(path: str, labels: dict[str, str]) -> str:
        return "".join("{{#" + path + "." + key + "}}" + label + "{{/" + path + "." + key + "}}" for key, label in labels.items())


    _ACCESS_LABELS = {"scheduled": stock_text('stock.business.3ca3c1b92976', locale), "active": stock_text('stock.business.a87a4b39c304', locale), "expired": stock_text('stock.business.85d3fd5f95a2', locale), "exhausted": stock_text('stock.business.0b482117a529', locale), "revoked": stock_text('stock.business.c9b3ac9dd940', locale)}
    _QUOTA_LABELS = {"active": stock_text('stock.business.983ec1306814', locale), "exhausted": stock_text('stock.business.7e6c3f88730c', locale), "expired": stock_text('stock.business.951e38b7eb0a', locale), "revoked": stock_text('stock.business.b51855208240', locale)}
    _PAYMENT_LABELS = {"created": stock_text('stock.business.cfcaf318df8e', locale), "pending": stock_text('stock.business.a659c7b95650', locale), "provider_confirmed": stock_text('stock.business.1460641370ea', locale), "confirmed": stock_text('stock.business.04ab9850362c', locale), "canceled": stock_text('stock.business.cfedf976d477', locale), "failed": stock_text('stock.business.44d4090ae9e4', locale)}
    _ORDER_PAYMENT_LABELS = {"not_required": stock_text('stock.business.32a16a51b5fc', locale), "pending": stock_text('stock.business.c677b1bcc115', locale), "confirmed": stock_text('stock.business.307f8ab3b4f0', locale), "canceled": stock_text('stock.business.01539dd0d48a', locale), "failed": stock_text('stock.business.44d4090ae9e4', locale)}
    _FULFILLMENT_LABELS = {"not_started": stock_text('stock.business.9c67e9156f0b', locale), "queued": stock_text('stock.business.f8ba02ed0672', locale), "running": stock_text('stock.business.bd280ebe5bda', locale), "awaiting_user": stock_text('stock.business.ce0bd9aa8721', locale), "awaiting_admin": stock_text('stock.business.31c0196b04fe', locale), "awaiting_external": stock_text('stock.business.377a17332e03', locale), "completed": stock_text('stock.business.5f9b6607de24', locale), "failed": stock_text('stock.business.44d4090ae9e4', locale), "canceled": stock_text('stock.business.8a097230170f', locale)}
    _CHECKOUT_LABELS = {"awaiting_form": stock_text('stock.business.38257889bd6c', locale), "awaiting_confirmation": stock_text('stock.business.24818db4c617', locale), "completed": stock_text('stock.business.450efe162ea6', locale), "canceled": stock_text('stock.business.cfedf976d477', locale), "expired": stock_text('stock.business.8b99aaf6c736', locale)}


    ACCESS_PAGES = (
        _page("admin_access", stock_text('stock.business.153c284382f4', locale),
              _button("grants", stock_text('stock.business.8dfbae30a63d', locale), "admin_access_grants:0", 0),
              _button("quotas", stock_text('stock.business.c6f75668930c', locale), "admin_access_quotas:0", 1), _back("admin_panel")),
        _page("admin_access_grants", stock_text('stock.business.670862d77ab9', locale),
              _button("grant", "🎟 {{item.scope_key}} · " + _status("item.state", _ACCESS_LABELS) + " · {{item.user_id}}", "admin_access_grant:{{item.id}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_access_grants:{{previous_page}}{{user_suffix}}", 80, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_access_grants:{{next_page}}{{user_suffix}}", 80, 1, when="has_next"), _back("{{back_callback}}")),
        _page("admin_access_grant", stock_text('stock.business.698b7b83c4ad', locale) + _status("state", _ACCESS_LABELS) + stock_text('stock.business.add67e7389a3', locale),
              _button("revoke", stock_text('stock.business.1830923c1b1c', locale), "admin_access_revoke_confirm:{{id}}", 0, when="can_revoke"), _back("{{back_callback}}")),
        _page("admin_access_revoke_confirm", stock_text('stock.business.f7ecd269a179', locale),
              _button("confirm", stock_text('stock.business.5e7abf01f72f', locale), "admin_access_revoke:{{id}}", 0), _back("admin_access_grant:{{id}}")),
        _page("admin_access_revoked", stock_text('stock.business.35df1237087e', locale), _back("admin_access_grants:0")),
        _page("admin_access_quotas", stock_text('stock.business.c39ddc5b16b6', locale),
              _button("quota", "📊 {{item.feature_key}} · {{item.remaining}}/{{item.quota_limit}} · {{item.user_id}}", "admin_access_quota:{{item.id}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_access_quotas:{{previous_page}}{{user_suffix}}", 80, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_access_quotas:{{next_page}}{{user_suffix}}", 80, 1, when="has_next"), _back("{{back_callback}}")),
        _page("admin_access_quota", stock_text('stock.business.dc0fcf80f6ab', locale) + _status("state", _QUOTA_LABELS) + stock_text('stock.business.2c59e5c8e15e', locale),
              _button("compensate", stock_text('stock.business.40461a7ea68c', locale), "admin_quota_compensate_confirm:{{item.operation_id}}", 0, repeat="compensations", columns=1),
              *_pager("admin_access_quota:{{id}}"), _back("{{back_callback}}")),
        _page("admin_quota_compensate_confirm", stock_text('stock.business.09b7b98a224c', locale),
              _button("confirm", stock_text('stock.business.c1961998be25', locale), "admin_quota_compensate:{{operation_id}}", 0), _back("admin_access_quotas:0")),
        _page("admin_quota_compensated", stock_text('stock.business.2ea578cd47a7', locale),
              _button("quota", stock_text('stock.business.f164fba9d0d4', locale), "admin_access_quota:{{id}}", 0), _back("admin_access_quotas:0")),
    )


    COMMERCE_PAGES = (
        _page("payment_duplicate_received", stock_text('stock.business.7f3f7527b10e', locale),
              _button("order", stock_text('stock.business.a08f71e39d1c', locale), "order_detail:{{public_order_id}}", 0)),
        _page("admin_payment_duplicate_received", stock_text('stock.business.c04dcb4c841c', locale),
              _button("payment", stock_text('stock.business.ff928d2284ce', locale), "admin_payment:{{payment_intent_id}}", 0)),
        _page("admin_payment_provider_change_review", stock_text('stock.business.7a4ca5660605', locale),
              _button("confirm", stock_text('stock.business.09c9cbaab06a', locale), "admin_pay_cfg_apply:{{nonce}}", 0),
              _back("admin_payment_provider:{{provider_id}}")),
        _page("admin_orders", stock_text('stock.business.bf91cd461379', locale),
              _button("order", "📦 {{item.public_order_id}} · " + _status("item.payment", _ORDER_PAYMENT_LABELS), "admin_order:{{item.id}}", 0, repeat="items", columns=1),
              _button("filters", stock_text('stock.business.2fa9a731325e', locale), "admin_order_filters", 79),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_orders:{{previous_page}}{{user_suffix}}", 80, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_orders:{{next_page}}{{user_suffix}}", 80, 1, when="has_next"), _back("{{back_callback}}")),
        _page("admin_order_filters", stock_text('stock.business.d37e14e76aae', locale),
              _button("payment", stock_text('stock.business.0629b1a4ed35', locale) + _status("payment_status", {"all": stock_text('stock.business.c3089753a246', locale), **_ORDER_PAYMENT_LABELS}), "admin_order_filter:payment_status", 0),
              _button("fulfillment", stock_text('stock.business.a645e323d3d7', locale) + _status("fulfillment_status", {"all": stock_text('stock.business.c3089753a246', locale), **_FULFILLMENT_LABELS}), "admin_order_filter:fulfillment_status", 1),
              _button("checkout", stock_text('stock.business.41fb536a30a9', locale) + _status("checkout_status", {"all": stock_text('stock.business.c3089753a246', locale), **_CHECKOUT_LABELS}), "admin_order_filter:checkout_status", 2),
              _button("free", stock_text('stock.business.46f283634b99', locale) + _status("free_only", {"all": stock_text('stock.business.8ee7b74b2775', locale), "free": stock_text('stock.business.a569b74ff821', locale), "paid": stock_text('stock.business.accf49196bc9', locale)}), "admin_order_filter:free_only", 3),
              *[_button(key, label + ": {{#" + key + "}}{{" + key + "}}{{/" + key + "}}{{^" + key + stock_text('stock.business.73b76736e114', locale) + key + "}}", "admin_order_filter:" + key, row)
                for row, (key, label) in enumerate((("user_id", stock_text('stock.business.aecc997d3bc7', locale)), ("group_id", stock_text('stock.business.66fb1e7e938e', locale)), ("product_id", stock_text('stock.business.4fb40f52fb5a', locale)), ("offer_id", stock_text('stock.business.c89eba90f1d8', locale)), ("created_from", stock_text('stock.business.2553bb415a9c', locale)), ("created_before", stock_text('stock.business.64cfb55e48ad', locale))), 4)],
              _button("clear", stock_text('stock.business.cd45ec7836b5', locale), "admin_order_filter:clear", 80), _back("admin_orders")),
        _page("admin_order_filter_prompt", stock_text('stock.business.783325c85d57', locale) + _status("field", {"user_id": stock_text('stock.business.aecc997d3bc7', locale), "group_id": stock_text('stock.business.66fb1e7e938e', locale), "product_id": stock_text('stock.business.4fb40f52fb5a', locale), "offer_id": stock_text('stock.business.c89eba90f1d8', locale), "created_from": stock_text('stock.business.8f6e791f7278', locale), "created_before": stock_text('stock.business.6f996b25a3d4', locale)}) + stock_text('stock.business.a968a7533ae1', locale), _back("admin_order_filters")),
        _page("shop_manual_notice", stock_text("shop.manual.notice", locale),
              _button("order", stock_text("shop.manual.view", locale), "admin_order:{{subject.order_id}}", 0)),
        _page("shop_order_fulfilled", stock_text("shop.fulfilled", locale), _back("admin_orders")),
        _page("admin_order_filter_invalid", stock_text('stock.business.3c24bdcc01ec', locale), _back("admin_order_filters")),
        _page("admin_order", stock_text('stock.business.f002a9b3a16a', locale) + _status("item.fulfillment", _FULFILLMENT_LABELS) + stock_text('stock.business.070d6d6a4f15', locale) + _status("payment", _ORDER_PAYMENT_LABELS) + stock_text('stock.business.8d3c8b8e4d23', locale) + _status("fulfillment", _FULFILLMENT_LABELS) + stock_text('stock.business.809f23548c3e', locale),
              _button("payment", "💳 #{{item.attempt_number}} {{item.provider}} · " + _status("item.state", _PAYMENT_LABELS), "admin_payment:{{item.id}}", 0, repeat="payments", columns=1),
              _button("manual", stock_text("shop.fulfill", locale), "shop_finish:{{public_order_id}}", 58, when="can_finish_manual"),
              _button("allocate_stock", stock_text('stock.business.4681707f4a45', locale), "admin_stock_allocate:{{public_order_id}}:{{version}}", 59, when="can_allocate_stock"),
              _button("payment_history", stock_text('stock.business.6951e3feb58e', locale), "admin_order_history:{{id}}:payments:0", 60, when="can_view_payments"),
              _button("snapshot", stock_text('stock.business.519ae9f75fa3', locale), "admin_order_history:{{id}}:snapshot:0", 61),
              _button("forms", stock_text('stock.business.41625404a75f', locale), "admin_order_history:{{id}}:forms:0", 62, when="can_view_forms"),
              _button("jobs", stock_text('stock.business.8cc5e5ada3e5', locale), "admin_order_history:{{id}}:jobs:0", 63, when="can_view_jobs"),
              _button("access", stock_text('stock.business.34654e3cfd62', locale), "admin_order_history:{{id}}:access:0", 64, when="can_view_access"),
              _button("events", stock_text('stock.business.bda1bfeeefec', locale), "admin_order_history:{{id}}:events:0", 65, when="can_view_events"),
              _button("cancel", stock_text('stock.business.44eed7f7798f', locale), "admin_order_cancel:{{id}}", 70, when="can_cancel"),
              _button("workflow", stock_text('stock.business.9e973d1bc6a1', locale), "admin_workflow_run_detail:{{item.workflow_run_id}}", 69, repeat="items", when="item.can_view_workflow"),
              _button("support", stock_text('stock.business.d89386243050', locale), "admin_support_account:{{user_id}}:{{id}}", 71, when="can_support"), _back("{{back_callback}}")),
        _page("admin_order_history", stock_text('stock.business.0d9acf396735', locale) + _status("kind", {"payments": stock_text('stock.business.527369637c83', locale), "forms": stock_text('stock.business.cfe7c14c3489', locale), "jobs": stock_text('stock.business.f7d58877c3f7', locale), "access": stock_text('stock.business.a36fdb04d291', locale), "events": stock_text('stock.business.210d9860bdff', locale)}) + stock_text('stock.business.16235bb22fa2', locale),
              _button("item", _status("data.kind", {"payments": "💳", "forms": "🧾", "jobs": "⚙️", "access": "🎟️", "events": "📨"}) + " {{item.label}}", "{{item.callback}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_order_history:{{order_id}}:{{section}}:{{previous_page}}", 80, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_order_history:{{order_id}}:{{section}}:{{next_page}}", 80, 1, when="has_next"), _back("admin_order:{{order_id}}")),
        _page("admin_order_snapshot", stock_text('stock.business.9e8360e9b9ae', locale),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_order_history:{{order_id}}:snapshot:{{previous_page}}", 80, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_order_history:{{order_id}}:snapshot:{{next_page}}", 80, 1, when="has_next"), _back("admin_order:{{order_id}}")),
        _page("admin_order_canceled", stock_text('stock.business.54d21b4289d3', locale), _button("order", stock_text('stock.business.2d568b0b1338', locale), "admin_order:{{id}}", 0), _back("admin_orders")),
        _page("admin_payments", stock_text('stock.business.b9837c2f4c42', locale),
              _button("providers", stock_text('stock.business.578379c044ea', locale), "admin_payment_providers", 0),
              _button("recovery", stock_text('stock.business.ca80328d6eb7', locale), "admin_payment_recovery", 1), _back("admin_panel")),
        _page("admin_payment_list", stock_text('stock.business.1ba1fad4b1cd', locale),
              _button("payment", "💳 {{item.provider}} · {{item.amount}} · " + _status("item.state", _PAYMENT_LABELS), "admin_payment:{{item.id}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_payment_list:{{previous_page}}{{user_suffix}}", 80, when="has_previous"), _button("next", stock_text("runtime.navigation.next_page", locale), "admin_payment_list:{{next_page}}{{user_suffix}}", 80, 1, when="has_next"), _back("{{back_callback}}")),
        _page("admin_payment", stock_text('stock.business.b3b966dacf77', locale) + _status("state", _PAYMENT_LABELS) + stock_text('stock.business.78ef5097aa61', locale),
              _button("order", stock_text('stock.business.2d568b0b1338', locale), "admin_order:{{order_id}}", 0, when="order_id"), _back("{{back_callback}}")),
        _page("admin_payment_providers", stock_text('stock.business.95f4e30a4679', locale),
              _button("provider", "{{#item.configured}}🟢{{/item.configured}}{{^item.configured}}⚪{{/item.configured}} {{item.title}}", "{{item.callback}}", 0, repeat="items", columns=1),
              _button("visibility", stock_text("visible", locale, namespace="payment_setup"), "pay_visibility", 60),
              _button("rates", stock_text("rates", locale, namespace="payment_setup"), "pay_rates", 61), _back("admin_payments")),
        _page("admin_payment_provider_saved", stock_text('stock.business.e0335ca7eee0', locale), _button("provider", stock_text('stock.business.a1ba41be2746', locale), "admin_payment_provider:{{provider_id}}", 0)),
        _page("admin_payment_recovery", stock_text('stock.business.3045fd4cb9a0', locale), _back("admin_payments")),
        _page("admin_promos", stock_text('stock.business.af8aa7ed21ed', locale),
              _button("promo", "{{#item.archived}}📦{{/item.archived}}{{^item.archived}}{{#item.active}}🟢{{/item.active}}{{^item.active}}⏸{{/item.active}}{{/item.archived}} {{item.code}} · {{item.discount_percent}}%", "admin_promo:{{item.id}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_promos:{{previous_page}}", 80, when="has_previous"), _button("next", stock_text("runtime.navigation.next_page", locale), "admin_promos:{{next_page}}", 80, 1, when="has_next"),
              _button("create", stock_text('stock.business.0b18112cf840', locale), "admin_promo_create", 81, when="can_manage"), _back("admin_marketing")),
        _page("admin_promo", stock_text('stock.business.7b23f6ea0bc7', locale),
              _button("edit", stock_text('stock.business.b89da9193c07', locale), "admin_promo_edit:{{id}}", 0, when="can_manage"),
              _button("archive", stock_text('stock.business.15d394a618c3', locale), "admin_promo_archive:{{id}}:{{archive_value}}", 0, 1, when="can_manage"), _back("admin_promos:0")),
        _editor("admin_promo_create"),
        _editor("admin_promo_edit"),
        _page("admin_promo_saved", stock_text('stock.business.733a3e373342', locale), _button("promo", stock_text('stock.business.dd244e592d05', locale), "admin_promo:{{id}}", 0)),
        _page("admin_promo_archived", stock_text('stock.business.dcc7f6b909ae', locale), _button("promo", stock_text('stock.business.dd244e592d05', locale), "admin_promo:{{id}}", 0), _back("admin_promos:0")),
    )


    from database.stock_payment_setup import build_payment_pages
    COMMERCE_PAGES += build_payment_pages(locale, _page, _button, _back)

    NOTICE_PAGES = tuple(_page(key, text) for key, text in (
        ("admin_business_denied", stock_text('stock.business.0ef775c2a7f6', locale)),
        ("admin_business_invalid_request", stock_text('stock.business.210a09f0f390', locale)),
        ("admin_business_invalid_json", stock_text('stock.business.3d951ff77e5d', locale)),
        ("admin_payment_invalid_configuration", stock_text('stock.business.680a9aaef93e', locale)),
        ("admin_order_missing", stock_text('stock.business.47a132c2c388', locale)), ("admin_order_cancel_denied", stock_text('stock.business.08d9b6102b5f', locale)),
        ("admin_payment_missing", stock_text('stock.business.24040f98f3d3', locale)), ("admin_payment_provider_missing", stock_text('stock.business.0a117c150cf5', locale)),
        ("admin_payment_recovery_started", stock_text('stock.business.f771d39241a3', locale)), ("admin_promo_missing", stock_text('stock.business.b9eb58b3d08c', locale)),
        ("admin_access_missing", stock_text('stock.business.e6ee0dd13624', locale)), ("admin_access_revoke_denied", stock_text('stock.business.d2e48641bfd9', locale)),
        ("admin_access_revoke_notice", stock_text('stock.business.06f373b9a35d', locale)), ("admin_quota_missing", stock_text('stock.business.c370d8bf2590', locale)),
        ("admin_quota_compensation_denied", stock_text('stock.business.7077b9bd711f', locale)), ("admin_quota_compensated_notice", stock_text('stock.business.60685ea1fc06', locale)),
    ))


    MARKETING_MENU_PAGES = (
        _page("admin_marketing", stock_text('stock.business.9ff643d60f1b', locale),
              _button("broadcast", stock_text('stock.business.8d97052947c7', locale), "admin_broadcast", 0, when="can_broadcast"),
              _button("promos", stock_text('stock.business.f994b0d1bbb2', locale), "admin_promos:0", 0, 1, when="can_view_promos"),
              _button("coupons", stock_text('stock.business.9a2dee7dd937', locale), "admin_coupons", 1, when="can_manage_marketing"),
              _button("referrals", stock_text('stock.business.d4fe6b93759b', locale), "admin_referrals", 1, 1, when="can_manage_marketing"),
              _back("admin_panel"), _button("home", stock_text('stock.business.9113e1f07642', locale), "start", 90, 1)),
    )


    _CATALOG_STATE = "{{#archived}}📦{{/archived}}{{#inactive}}⏸{{/inactive}}{{#hidden}}🙈{{/hidden}}{{#visible}}🟢{{/visible}}"
    _CATALOG_ITEM_STATE = _CATALOG_STATE.replace("{{#", "{{#item.").replace("{{/", "{{/item.")
    _CATALOG_ARCHIVE_BUTTONS = (
        _button("restore", stock_text('stock.business.95fddc169208', locale), "admin_catalog_restore:{{kind}}:{{id}}:{{version}}", 2, when="can_restore"),
        _button("archive", stock_text('stock.business.e713a4bdc122', locale), "admin_catalog_archive_confirm:{{kind}}:{{id}}", 2, when="can_archive"),
    )
    CATALOG_PAGES = (
        _page("admin_catalog", stock_text('stock.business.53b25afcf3ae', locale),
              _button("groups", stock_text('stock.business.2e77f8a4ef2b', locale), "admin_catalog_list:groups:0:0", 0), _button("products", stock_text('stock.business.92428c46da47', locale), "admin_catalog_list:products:0:0", 0, 1),
              _button("offers", stock_text("button.catalog_variants", locale), "admin_catalog_list:offers:0:0", 1), _button("preview", stock_text('stock.business.9a8393a2b9ab', locale), "admin_catalog_preview", 1, 1),
              _button("wizard", stock_text('stock.business.5ce32cd5c7db', locale), "admin_catalog_wizard", 2, when="can_manage"),
              _button("enabled", stock_text('stock.business.0532eb5b5372', locale), "admin_catalog_enabled:{{enable_value}}", 2, 1, when="can_manage"), _back("admin_panel")),
        _page("admin_catalog_list", stock_text('stock.business.14c067d9eb09', locale),
              _button("item", _CATALOG_ITEM_STATE + " {{item.name}}{{#data.kinds.offers}} · {{item.price}}{{/data.kinds.offers}}", "admin_catalog_{{item.kind}}:{{item.id}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_catalog_list:{{kind}}:{{parent_id}}:{{previous_page}}", 80, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_catalog_list:{{kind}}:{{parent_id}}:{{next_page}}", 80, 1, when="has_next"),
              _button("create_group", stock_text('stock.business.382112865025', locale), "admin_catalog_group_quick", 81, when="create_group"),
              _button("create_product", stock_text('stock.business.f050924178f4', locale), "{{create_product_callback}}", 81, when="create_product"),
              _button("create_offer", stock_text('stock.business.47289661e88c', locale), "admin_catalog_offer_add:{{parent_id}}", 81, when="create_offer"), _back("{{back_callback}}")),
        _page("admin_catalog_group", stock_text('stock.business.d6fd3b79b635', locale) + _CATALOG_STATE + stock_text('stock.business.fc55096ec817', locale),
              _button("products", stock_text('stock.business.92428c46da47', locale), "admin_catalog_list:products:{{id}}:0", 0),
              _button("edit", stock_text('stock.business.58c9a519343f', locale), "admin_catalog_group_edit:{{id}}", 1, when="can_manage"),
              _button("add", stock_text('stock.business.e9b290768272', locale), "admin_catalog_quick_product:{{id}}", 1, 1, when="can_manage"),
              *_CATALOG_ARCHIVE_BUTTONS, _back("admin_catalog_list:groups:0:0")),
        _page("admin_catalog_product", stock_text('stock.business.d53dccda4573', locale) + _CATALOG_STATE + stock_text('stock.business.f59757a635f5', locale),
              _button("offers", stock_text("button.catalog_variants", locale), "admin_catalog_list:offers:{{id}}:0", 0),
              _button("edit", stock_text('stock.business.58c9a519343f', locale), "admin_catalog_product_edit:{{id}}", 1, when="can_manage"),
              _button("add", stock_text("button.catalog_add_variant", locale), "admin_catalog_offer_add:{{id}}", 1, 1, when="can_manage"),
              *_CATALOG_ARCHIVE_BUTTONS, _back("admin_catalog_group:{{group_id}}")),
        _page("admin_catalog_offer", stock_text('stock.business.0b266b49a16f', locale) + _CATALOG_STATE + stock_text('stock.business.f966087b6c7b', locale),
              _button("stock", stock_text('stock.business.2566e2c6299f', locale), "admin_stock:{{id}}:0", 1),
              _button("edit", stock_text('stock.business.58c9a519343f', locale), "admin_catalog_offer_edit:{{id}}", 0, when="can_manage"), *_CATALOG_ARCHIVE_BUTTONS, _back("admin_catalog_product:{{product_id}}")),
        _page("admin_catalog_group_quick", stock_text('stock.business.1b6b2d71d75c', locale), _back("admin_catalog_list:groups:0:0")),
        _page("admin_catalog_group_created", stock_text('stock.business.cb58fb203c95', locale), _button("open", stock_text('stock.business.76ca1ad6bd1e', locale), "admin_catalog_group:{{id}}", 0)),
        _page("admin_catalog_choose_group", stock_text('stock.business.81a1f3818c81', locale), _button("group", "📂 {{item.name}}", "admin_catalog_quick_product:{{item.id}}", 0, repeat="items", columns=1), _back("admin_catalog", 150)),
        _page("admin_catalog_quick_product", stock_text('stock.business.cf55cc9af1aa', locale), _back("admin_catalog_group:{{group_id}}")),
        _page("admin_catalog_quick_product_price", stock_text('stock.business.750a67a70a39', locale), _back("admin_catalog_group:{{group_id}}")),
        _page("admin_catalog_product_created", stock_text('stock.business.3af756543c45', locale),
              _button("view", stock_text("shop.view_product", locale), "catalog_product:{{id}}", 0),
              _button("another", stock_text("shop.add_another", locale), "admin_catalog_quick_product:{{group_id}}", 1),
              _button("edit", stock_text('stock.business.516667d270ba', locale), "admin_catalog_product:{{id}}", 2)),
        _editor("admin_catalog_editor"),
        _page("admin_catalog_saved", stock_text('stock.business.45c87657b63d', locale), _button("open", stock_text('stock.business.ea1f40824607', locale), "admin_catalog_{{kind}}:{{id}}", 0)),
        _page("admin_catalog_archive_confirm", stock_text('stock.business.8db166d7e4f6', locale), _button("confirm", stock_text('stock.business.c12f50d527fb', locale), "admin_catalog_archive:{{kind}}:{{id}}:{{version}}", 0), _back("admin_catalog_{{kind}}:{{id}}")),
        _page("admin_catalog_archive_changed", stock_text('stock.business.8454417cf8b5', locale), _button("open", stock_text('stock.business.ea1f40824607', locale), "admin_catalog_{{kind}}:{{id}}", 0)),
        _page("admin_catalog_wizard", stock_text('stock.business.347548c4167b', locale),
              _button("home", stock_text('stock.business.12f410530b8c', locale), "start", 0),
              _button("group", stock_text('stock.business.eaa558c13ba7', locale), "admin_catalog_group_quick", 1), _button("product", stock_text('stock.business.e9b290768272', locale), "admin_catalog_choose_group", 1, 1),
              _button("preview", stock_text('stock.business.2fcde1563a00', locale), "admin_catalog_preview", 2), _button("complete", stock_text('stock.business.abcba5459c55', locale), "admin_catalog_wizard_complete", 3, when="ready"), _back("admin_catalog")),
    ) + tuple(_page(key, text) for key, text in (
        ("admin_catalog_group_missing", stock_text('stock.business.a03ea343bf49', locale)), ("admin_catalog_product_missing", stock_text('stock.business.4f7c50b2b62b', locale)),
        ("admin_catalog_offer_missing", stock_text('stock.business.6912a3c4b2e7', locale)), ("admin_catalog_entity_missing", stock_text('stock.business.14814627f9f9', locale)),
        ("admin_catalog_group_create_failed", stock_text('stock.business.732f636398f3', locale)),
        ("admin_catalog_product_create_failed", stock_text('stock.business.f204adcc1d6b', locale)),
        ("admin_catalog_invalid_name", stock_text('stock.business.e37c85110d53', locale)),
        ("admin_catalog_save_failed", stock_text('stock.business.cddac26d3a05', locale)),
        ("admin_catalog_setting_saved", stock_text('stock.business.f974fb7dcc09', locale)),
        ("admin_catalog_wizard_completed", stock_text('stock.business.af264934d4e7', locale)),
        ("admin_catalog_wizard_incomplete", stock_text('stock.business.7e2cc4a06136', locale)),
    ))




    FORM_PAGES = (
        _page("admin_forms", stock_text('stock.business.414dad3f5440', locale),
              _button("form", "🧾 {{item.title}} · {{item.status}}", "admin_form:{{item.id}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_forms_page:{{previous_page}}", 70, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_forms_page:{{next_page}}", 70, 1, when="has_next"),
              _button("create", stock_text('stock.business.c0a6c662d601', locale), "admin_form_create", 80, when="can_manage"), _back("admin_panel")),
        _page("admin_form", stock_text('stock.business.c3982acb200f', locale),
              _button("submissions", stock_text('stock.business.a5f2f58b598b', locale), "admin_form_submissions:{{id}}", 0), _button("revisions", stock_text('stock.business.b9e576d91a5e', locale), "admin_form_revisions:{{id}}", 0, 1),
              _button("start", stock_text('stock.business.390b38b5dc64', locale), "admin_form_start:{{id}}", 1, when="can_start"),
              _button("edit", stock_text('stock.business.c6f4f9e61389', locale), "admin_form_revision_edit:{{draft_revision_id}}", 2, when="can_edit"),
              _button("fields", stock_text('stock.business.e5fd97133530', locale), "admin_form_fields:{{draft_revision_id}}", 2, 1, when="can_edit"),
              _button("publish", stock_text('stock.business.f2645801f24b', locale), "admin_form_publish:{{draft_revision_id}}", 3, when="can_edit"),
              _button("clone", stock_text('stock.business.28f5a3a64f00', locale), "admin_form_clone:{{id}}", 3, when="can_clone"),
              _button("activate", stock_text('stock.business.36aeaa201785', locale), "admin_form_status:{{id}}:active", 4, when="can_activate"),
              _button("archive", stock_text('stock.business.e713a4bdc122', locale), "admin_form_status:{{id}}:archived", 4, when="can_archive"), _back("admin_forms")),
        _editor("admin_form_create"),
        _page("admin_form_created", stock_text('stock.business.c69ce15c21d9', locale), _button("open", stock_text('stock.business.aa276cfdc611', locale), "admin_form:{{id}}", 0)),
        _editor("admin_form_revision_edit"),
        _page("admin_form_revision_saved", stock_text('stock.business.cee90654fadf', locale), _back("admin_form:{{form_id}}")),
        _page("admin_form_fields", stock_text('stock.business.e4f30b44d271', locale),
              _button("edit", "✏️ {{item.position}}. {{item.label}}", "admin_form_field_edit:{{item.id}}", 0, repeat="fields", columns=1),
              _button("delete", stock_text("button.form_delete_field", locale), "admin_form_field_delete:{{item.id}}", 0, 1, repeat="fields", columns=1),
              _button("add", stock_text('stock.business.b4f37dc5597b', locale), "admin_form_field_add:{{revision_id}}", 150), _back("admin_form:{{form_id}}", 151)),
        _editor("admin_form_field_edit"),
        _page("admin_form_field_saved", stock_text('stock.business.e920f704c496', locale), _back("admin_form_fields:{{revision_id}}")),
        _page("admin_form_revisions", stock_text('stock.business.b0a588d183b6', locale), _back("admin_form:{{form_id}}")),
        _page("admin_form_submissions", stock_text('stock.business.6842d2ec9a42', locale),
              _button("submission", "📨 {{item.form_key}} · {{item.status}} · #{{item.user_id}} · {{item.created_at}}", "admin_form_submission:{{item.session_id}}", 0, repeat="items", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_form_submissions:{{form_id}}:{{previous_page}}{{user_suffix}}", 70, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_form_submissions:{{form_id}}:{{next_page}}{{user_suffix}}", 70, 1, when="has_next"), _back("{{back_callback}}")),
        _page("admin_form_submission", stock_text('stock.business.930a2c1c8694', locale),
              _button("attachment", "📎 {{item.label}}", "form_file:{{item.attachment_id}}", 1, repeat="attachments", columns=1),
              _button("previous", stock_text("runtime.navigation.previous_page", locale), "admin_form_submission:{{session_id}}:{{previous_page}}", 70, when="has_previous"),
              _button("next", stock_text("runtime.navigation.next_page", locale), "admin_form_submission:{{session_id}}:{{next_page}}", 70, 1, when="has_next"), _back("{{back_callback}}")),
    ) + tuple(_page(key, text) for key, text in (
        ("admin_form_missing", stock_text('stock.business.cfaeac02836e', locale)), ("admin_form_draft_missing", stock_text('stock.business.6250d5285ecc', locale)),
        ("admin_form_field_missing", stock_text('stock.business.105f7570bab0', locale)), ("admin_form_revision_missing", stock_text('stock.business.08a121190d03', locale)),
        ("admin_form_submission_missing", stock_text('stock.business.60855fd2c862', locale)),
        ("admin_form_create_failed", stock_text('stock.business.494a5a14dae4', locale)),
        ("admin_form_change_failed", stock_text('stock.business.1c876c345669', locale)),
        ("admin_form_field_save_failed", stock_text('stock.business.ba3336e574ad', locale)),
        ("admin_form_publish_failed", stock_text('stock.business.fd1e1d520119', locale)),
        ("admin_form_draft_created", stock_text('stock.business.f56f831bd81e', locale)), ("admin_form_field_deleted", stock_text('stock.business.5789e9fb3479', locale)),
        ("admin_form_published", stock_text('stock.business.32174d68a3d8', locale)), ("admin_form_status_changed", stock_text('stock.business.e7b2f4cb1692', locale)),
        ("admin_form_start_failed", stock_text('stock.business.1eb746d32a1d', locale)),
    ))



    WORKFLOW_PAGES = (
        _page("admin_scenarios", stock_text('stock.business.d4b8b7b20b3c', locale),
              _button("forms", stock_text('stock.business.d8dc979d9cc4', locale), "admin_forms", 0, when="can_view_forms"),
              _button("workflows", stock_text('stock.business.7ace1fffe9e7', locale), "admin_workflows", 1, when="can_view_workflows"),
              _button("events", stock_text('stock.business.a0bbfdc708b4', locale), "admin_events", 2, when="can_view_events"),
              _button("jobs", stock_text('stock.business.c3ec8ece6820', locale), "admin_jobs", 3, when="can_view_jobs"), _back("admin_panel")),
        _page("admin_workflows", stock_text('stock.business.ad8d6c2b14dd', locale),
              _button("workflow", "🔀 {{item.title}} · {{item.status}}", "admin_workflow:{{item.id}}", 0, repeat="items", columns=1),
              *_pager("admin_workflows", 70),
              _button("create", stock_text('stock.business.0b18112cf840', locale), "admin_workflow_create", 80, when="can_manage"),
              _button("template", stock_text('stock.business.c7d59e6af09d', locale), "admin_fulfillment_template_create", 81, when="can_manage"), _back("admin_scenarios")),
        _page("admin_workflow", stock_text('stock.business.c72eaf730d50', locale),
              _button("run", stock_text('stock.business.8975ab5b4e1c', locale), "admin_workflow_run:{{id}}", 0, when="has_active"),
              _button("runs", stock_text('stock.business.660c4cd5cc57', locale), "admin_workflow_runs:{{id}}", 0, 1),
              _button("revisions", stock_text('stock.business.984a5d19526d', locale), "admin_workflow_revisions:{{id}}", 4),
              _button("edit", stock_text('stock.business.689b278a982f', locale), "admin_workflow_revision_edit:{{draft_id}}", 1, when="can_edit"),
              _button("steps", stock_text('stock.business.4b49d26d7281', locale), "admin_workflow_steps:{{draft_id}}", 1, 1, when="can_edit"),
              _button("publish", stock_text('stock.business.f2645801f24b', locale), "admin_workflow_publish:{{draft_id}}", 2, when="can_edit"),
              _button("clone", stock_text('stock.business.f2b716c68d04', locale), "admin_workflow_clone:{{id}}", 2, when="can_clone"),
              _button("status", stock_text('stock.business.0508913930d4', locale), "admin_workflow_status:{{id}}:{{target_status}}", 3, when="can_manage"), _back("admin_workflows")),
        _editor("admin_workflow_create"),
        _page("admin_workflow_created", stock_text('stock.business.10370a70b7ef', locale), _button("open", stock_text('stock.business.ea1f40824607', locale), "admin_workflow:{{id}}", 0)),
        _editor("admin_fulfillment_template_create"),
        _page("admin_fulfillment_template_created", stock_text('stock.business.9abf2bc1456f', locale), _button("open", stock_text('stock.business.e7a0b04ec5b6', locale), "admin_workflow:{{id}}", 0)),
        _editor("admin_workflow_revision_edit"),
        _page("admin_workflow_revision_saved", stock_text('stock.business.03f1f85f879f', locale), _button("open", stock_text('stock.business.ea1f40824607', locale), "admin_workflow:{{id}}", 0)),
        _page("admin_workflow_steps", stock_text('stock.business.bb5b81212e45', locale),
              _button("step", "🧱 {{item.position}}. {{item.step_key}} · {{item.action_type}}", "admin_workflow_step:{{item.id}}", 0, repeat="items", columns=1),
              *_pager("admin_workflow_steps:{{revision_id}}"),
              _button("add", stock_text('stock.business.1c4bedb9b163', locale), "admin_workflow_step_add:{{revision_id}}", 85, when="is_draft"), _back("admin_workflow:{{workflow_id}}")),
        _page("admin_workflow_revisions", stock_text('stock.business.916aeb676ddc', locale),
              _button("revision", "🗂️ {{item.revision_number}} · {{item.status}}", "admin_workflow_steps:{{item.id}}", 0, repeat="items", columns=1),
              *_pager("admin_workflow_revisions:{{workflow_id}}"), _back("admin_workflow:{{workflow_id}}")),
        _page("admin_workflow_step", stock_text('stock.business.bdaaaa9deb84', locale),
              _button("edit", stock_text('stock.business.58c9a519343f', locale), "admin_workflow_step_edit:{{id}}", 0, when="is_draft"),
              _back("admin_workflow_steps:{{workflow_revision_id}}")),
        _editor("admin_workflow_step_edit"),
        _page("admin_workflow_step_saved", stock_text('stock.business.8a7ae1b4bda2', locale), _button("steps", stock_text('stock.business.4892b13762fd', locale), "admin_workflow_steps:{{revision_id}}", 0)),
        _page("admin_workflow_runs", stock_text('stock.business.b8f37c8728fe', locale),
              _button("run", "▶️ {{item.status}} · {{item.short_id}}", "admin_workflow_run_detail:{{item.run_id}}", 0, repeat="items", columns=1),
              *_pager("admin_workflow_runs:{{workflow_id}}"), _back("admin_workflow:{{workflow_id}}")),
        _page("admin_workflow_run", stock_text('stock.business.0f5f6854a6e7', locale),
              _button("resume", stock_text('stock.business.b26f2c85894e', locale), "wf_resume:{{run_id}}:{{version}}", 0, when="can_resume"),
              _button("retry", stock_text('stock.business.97e639ee9f4d', locale), "admin_workflow_run_retry:{{run_id}}", 1, when="can_retry"),
              _button("cancel", stock_text('stock.business.4b4ff0d0b99b', locale), "admin_workflow_run_cancel:{{run_id}}", 2, when="can_cancel"),
              _button("history", stock_text('stock.business.2e8645404701', locale), "admin_workflow_history:{{run_id}}", 3),
              _button("jobs", stock_text('stock.business.dfc2ab9c3af1', locale), "admin_workflow_jobs:{{run_id}}", 4),
              _button("revision", stock_text('stock.business.a20c14448a67', locale), "admin_workflow_steps:{{workflow_revision_id}}", 5),
              _button("step", stock_text('stock.business.605fa0c86482', locale), "admin_workflow_step:{{current_step_id}}", 6, when="current_step_id"),
              _back("admin_workflow_runs:{{workflow_id}}")),
        _page("admin_workflow_history", stock_text('stock.business.c7802d8cb1a3', locale),
              _button("step", "🧱 {{item.step_key}}", "admin_workflow_step:{{item.workflow_step_id}}", 0, repeat="items", columns=1),
              *_pager("admin_workflow_history:{{run_id}}"), _back("admin_workflow_run_detail:{{run_id}}")),
        _page("admin_workflow_jobs", stock_text('stock.business.5a39b5d26dfb', locale),
              _button("job", "⚙️ {{item.job_type}} · {{item.state}}", "admin_job:{{item.job_id}}", 0, repeat="items", columns=1),
              *_pager("admin_workflow_jobs:{{run_id}}"), _back("admin_workflow_run_detail:{{run_id}}")),
        _page("admin_events", stock_text('stock.business.79fdf6f7391d', locale),
              _button("event", "📨 {{item.event_type}} · {{item.status}}", "admin_event:{{item.event_origin}}:{{item.event_ref}}", 0, repeat="items", columns=1),
              *_pager("admin_events"), _back("admin_scenarios")),
        _page("admin_event", stock_text('stock.business.994fee88c8fb', locale),
              _button("retry", stock_text('stock.business.97e639ee9f4d', locale), "admin_event_retry:{{origin}}:{{event_ref}}", 0, when="can_retry"), _back("admin_events")),
    ) + tuple(_page(key, text) for key, text in (
        ("admin_workflow_missing", stock_text('stock.business.81355ef1831b', locale)), ("admin_workflow_revision_missing", stock_text('stock.business.08a121190d03', locale)),
        ("admin_workflow_step_missing", stock_text('stock.business.27beb4b4263c', locale)), ("admin_event_missing", stock_text('stock.business.0cc60868023d', locale)),
        ("admin_workflow_save_failed", stock_text('stock.business.318635c59583', locale)),
        ("admin_workflow_publish_failed", stock_text('stock.business.88c04b45b5d7', locale)),
        ("admin_workflow_revision_created", stock_text('stock.business.0dad6ac9a377', locale)), ("admin_workflow_step_deleted", stock_text('stock.business.cdf8a635977a', locale)),
        ("admin_workflow_published", stock_text('stock.business.994f27d1e321', locale)), ("admin_workflow_status_changed", stock_text('stock.business.5481c95103a7', locale)),
        ("admin_workflow_run_resumed", stock_text('stock.business.768257912b25', locale)), ("admin_workflow_run_retried", stock_text('stock.business.bf2213f0874d', locale)),
        ("admin_workflow_run_canceled", stock_text('stock.business.b0717c829207', locale)), ("admin_event_processed", stock_text('stock.business.4ec51c0b9a4b', locale)),
    ))



    JOB_PAGES = (
        _page("admin_jobs", stock_text('stock.business.22a0de34a0cb', locale),
              _button("schedules", stock_text('stock.business.94e81b34315a', locale), "admin_schedules", 0), _button("jobs", stock_text('stock.business.d77a7dd05169', locale), "admin_background_jobs", 1),
              _button("worker", stock_text('stock.business.89f7e38878ca', locale), "admin_worker_status", 2), _back("admin_scenarios")),
        _page("admin_schedules", stock_text('stock.business.5a3dbfeaea9e', locale),
              _button("schedule", "📅 {{item.schedule_key}} · {{item.status}}", "admin_schedule:{{item.id}}", 0, repeat="items", columns=1),
              *_pager("admin_schedules", 70),
              _button("create", stock_text('stock.business.0b18112cf840', locale), "admin_schedule_create", 80, when="can_manage"), _back("admin_jobs")),
        _page("admin_schedule", stock_text('stock.business.47180f06f822', locale),
              _button("run", stock_text('stock.business.f549eab8d2f9', locale), "admin_schedule_run:{{id}}", 0, when="can_manage"),
              _button("edit", stock_text('stock.business.58c9a519343f', locale), "admin_schedule_edit:{{id}}", 1, when="can_edit"),
              _button("pause", stock_text('stock.business.af7e76b96e26', locale), "admin_schedule_status:{{id}}:paused", 2, when="can_pause"),
              _button("archive", stock_text('stock.business.d03ba4df4d98', locale), "admin_schedule_status:{{id}}:archived", 2, 1, when="can_pause"),
              _button("activate", stock_text('stock.business.ace0636c1d31', locale), "admin_schedule_status:{{id}}:active", 2, when="can_activate"),
              _button("history", stock_text('stock.business.a9768f35281e', locale), "admin_schedule_history:{{id}}:0", 3), _back("admin_schedules")),
        _page("admin_schedule_history", stock_text('stock.business.1ece84110b2d', locale),
              _button("occurrence", "🕘 {{item.scheduled_for}} · {{item.status}}", "admin_occurrence:{{item.occurrence_id}}:{{page}}", 0, repeat="items", columns=1),
              *_pager("admin_schedule_history:{{id}}"), _back("admin_schedule:{{id}}")),
        _page("admin_occurrence", stock_text('stock.business.3c26449000b1', locale),
              _button("retry", stock_text('stock.business.346ae75714ad', locale), "admin_occurrence_retry:{{occurrence_id}}:{{page}}", 0, when="can_retry"),
              _back("admin_schedule_history:{{schedule_definition_id}}:{{page}}")),
        _editor("admin_schedule_create"),
        _page("admin_schedule_created", stock_text('stock.business.f02a088dfdda', locale), _button("open", stock_text('stock.business.ea1f40824607', locale), "admin_schedule:{{id}}", 0)),
        _editor("admin_schedule_edit"),
        _page("admin_schedule_saved", stock_text('stock.business.a260c52eff3a', locale), _button("open", stock_text('stock.business.ea1f40824607', locale), "admin_schedule:{{id}}", 0)),
        _page("admin_background_jobs", stock_text('stock.business.4a17eabe9231', locale),
              _button("job", "⚙️ {{item.job_type}} · {{item.state}}", "admin_job:{{item.job_id}}", 0, repeat="items", columns=1),
              *_pager("admin_background_jobs"), _back("admin_jobs")),
        _page("admin_job", stock_text('stock.business.d4b55222ef9a', locale),
              _button("retry", stock_text('stock.business.97e639ee9f4d', locale), "admin_job_retry:{{job_id}}", 0, when="can_retry"),
              _button("cancel", stock_text('stock.business.4b4ff0d0b99b', locale), "admin_job_cancel:{{job_id}}", 1, when="can_cancel"),
              _button("attempts", stock_text('stock.business.54b621d9ae4c', locale), "admin_job_attempts:{{job_id}}:0", 2), _back("admin_background_jobs")),
        _page("admin_job_attempts", stock_text('stock.business.76bb01beaa94', locale),
              *_pager("admin_job_attempts:{{job_id}}"), _back("admin_job:{{job_id}}")),
        _page("admin_worker_status", stock_text('stock.business.0a3f5e855d58', locale), _back("admin_jobs")),
    ) + tuple(_page(key, text) for key, text in (
        ("admin_schedule_missing", stock_text('stock.business.d8f9c94c311e', locale)), ("admin_schedule_edit_denied", stock_text('stock.business.02102078bf79', locale)),
        ("admin_schedule_save_failed", stock_text('stock.business.ad96e6d9a223', locale)),
        ("admin_schedule_status_changed", stock_text('stock.business.5481c95103a7', locale)), ("admin_schedule_run_created", stock_text('stock.business.5e3fe0e14012', locale)),
        ("admin_occurrence_missing", stock_text('stock.business.6c80fe8768e8', locale)), ("admin_occurrence_retried", stock_text('stock.business.b6bc65141f32', locale)),
        ("admin_occurrence_retry_unavailable", stock_text('stock.business.8043d7547e48', locale)),
        ("admin_job_missing", stock_text('stock.business.52aff16cc8d3', locale)), ("admin_job_retried", stock_text('stock.business.d1549e585970', locale)),
        ("admin_job_canceled", stock_text('stock.business.727318ca46af', locale)),
    ))



    MARKETING_PAGES = (
        _page("admin_coupons", stock_text('stock.business.f683131219f6', locale),
              _button("issue", stock_text('stock.business.4426e1b7fb12', locale), "admin_coupon_issue", 0), _button("automatic", stock_text('stock.business.23ce09bb91d4', locale), "admin_coupon_auto", 0, 1),
              _button("coupon", "🎟 {{item.code}} · {{item.status}}", "admin_coupon:{{item.delivery_id}}", 1, repeat="items", columns=1),
              *_pager("admin_coupons", suffix="{{user_suffix}}"), _back("{{back_callback}}")),
        _page("admin_coupon", stock_text('stock.business.6fc3d92c75be', locale) + _status("field", {
            "code": stock_text('stock.business.1b3a63b288a4', locale), "status": stock_text('stock.business.ca285db3dd75', locale), "recipient_user_id": stock_text('stock.business.aecc997d3bc7', locale), "source_type": stock_text('stock.business.56e46960c104', locale),
            "source_key": stock_text('stock.business.c2d5959ca9a4', locale), "source_order_id": stock_text('stock.business.ff9075f53fb6', locale), "issued_at": stock_text('stock.business.ff2911bc261d', locale),
            "expires_at": stock_text('stock.business.a35bae6246fc', locale), "reserved_order_id": stock_text('stock.business.386574e39bc1', locale), "reserved_at": stock_text('stock.business.69d606027271', locale),
            "redeemed_order_id": stock_text('stock.business.b32b614e7d87', locale), "redeemed_at": stock_text('stock.business.6ea1ef786a42', locale),
        }) + "</b>: {{value}}\n{{/items}}",
              _button("order", stock_text('stock.business.0358c03b188f', locale), "admin_order:{{item.id}}", 0, repeat="orders", columns=1),
              *_pager("admin_coupon:{{delivery_id}}"), _back("{{back_callback}}")),
        _editor("admin_coupon_issue"),
        _editor("admin_coupon_auto"),
        _page("admin_coupon_saved", stock_text('stock.business.01c42079a861', locale), _back("admin_coupons")),
        _page("admin_lapsed_access", stock_text('stock.business.36165d12dfdd', locale),
              _button("edit", stock_text('stock.business.83da45264399', locale), "admin_lapsed_edit", 0), _button("run", stock_text('stock.business.016ee0c14b04', locale), "admin_lapsed_run", 0, 1), _back("admin_marketing")),
        _editor("admin_lapsed_edit"),
        _page("admin_lapsed_saved", stock_text('stock.business.3d8b81f93090', locale), _back("admin_lapsed_access")),
        _page("admin_lapsed_result", stock_text('stock.business.ee7b49c0060e', locale)),
        _page("admin_referrals", stock_text('stock.business.9f98f0c5b8c1', locale),
              _button("edit", stock_text('stock.business.b311a9ecc536', locale), "admin_referrals_edit", 0),
              _button("rewards", stock_text('stock.business.ff8965a5d90e', locale), "admin_referral_rewards:0", 1), _back("admin_marketing")),
        _page("admin_referral_rewards", stock_text('stock.business.8f9ea6c01531', locale),
              _button("order", stock_text('stock.business.77d088d9f0aa', locale), "admin_order:{{item.source_order_id}}", 0, repeat="items", columns=1),
              *_pager("admin_referral_rewards", suffix="{{user_suffix}}"), _back("{{back_callback}}")),
        _editor("admin_referrals_edit"),
        _page("admin_referrals_saved", stock_text('stock.business.e5358eaf8edf', locale), _back("admin_referrals")),
        _page("admin_coupon_save_failed", stock_text('stock.business.8a82b7b1c30a', locale), _back("admin_coupons")),
        _page("admin_lapsed_save_failed", stock_text('stock.business.42a7225555f4', locale), _back("admin_lapsed_access")),
        _page("admin_referrals_save_failed", stock_text('stock.business.10a4fb4faffd', locale), _back("admin_referrals")),
    )



    _BROADCAST_FILTER_LABELS = {
        "all_available": stock_text('stock.business.d8e3ceb2b75e', locale), "has_positive_paid_order": stock_text('stock.business.d48c24cd420d', locale),
        "never_positive_paid_order": stock_text('stock.business.0d3e90ae6427', locale), "completed_order": stock_text('stock.business.c679359c1a67', locale),
        "unfinished_order": stock_text('stock.business.546a4df16e35', locale), "fulfillment_failure": stock_text('stock.business.d137f09ed82f', locale),
        "active_access": stock_text('stock.business.1fa4a4e0201a', locale), "no_active_access": stock_text('stock.business.e8c13ad89cc9', locale), "expired_access": stock_text('stock.business.9ad819c2bb0b', locale),
        "bought_group": stock_text('stock.business.ecc3d5174c66', locale), "bought_product": stock_text('stock.business.1a1733422ada', locale), "bought_offer": stock_text('stock.business.fcfaf4add283', locale),
        "did_not_buy_product": stock_text('stock.business.3d00199350d6', locale), "did_not_buy_offer": stock_text('stock.business.47ef705b931b', locale),
        "received_free_order": stock_text('stock.business.cee944991dd2', locale), "registered_period": stock_text('stock.business.54dcb6551412', locale),
        "access_scope": stock_text('stock.business.22c5fb9ab3ca', locale), "quota_feature": stock_text('stock.business.102af5bd5cd6', locale),
        "extension": stock_text('stock.business.c10faedee462', locale),
    }
    _BROADCAST_AUDIENCE = stock_text('stock.business.12a4963a3109', locale) + _status("filter_types", _BROADCAST_FILTER_LABELS) + "\n{{/filters}}"
    _BROADCAST_POLL_KIND = stock_text('stock.business.1567a648b0e9', locale)
    _BROADCAST_EDITOR_BUTTONS = (
        _button("preview", stock_text('stock.business.3ecd8dadf492', locale), "broadcast_editor_preview", 0),
        _button("save", stock_text('stock.business.5ee521f44de9', locale), "broadcast_editor_save", 1),
        _button("launch", stock_text('stock.business.61a976f280c3', locale), "broadcast_editor_launch", 1, 1), _button("exit", stock_text('stock.business.6750e747cca0', locale), "broadcast_editor_exit", 2),
    )
    _BROADCAST_EXIT_BUTTONS = (
        _button("exit_save", stock_text('stock.business.43072777b430', locale), "broadcast_editor_exit_save", 0),
        _button("exit_discard", stock_text('stock.business.8bb35f21123c', locale), "broadcast_editor_exit_discard", 1),
        _button("continue", stock_text('stock.business.d28f7a770667', locale), "broadcast_editor_exit_continue", 2),
    )
    _BROADCAST_CONFIRM_BUTTONS = (
        _button("confirm", stock_text('stock.business.6c4697a42938', locale), "broadcast_confirm:{{token}}", 0), _back("admin_broadcast"),
    )
    BROADCAST_PAGES = (
        _page("admin_broadcast", stock_text('stock.business.fa3021bcfc99', locale) + _BROADCAST_POLL_KIND + stock_text('stock.business.7394d7d10dd5', locale) + _BROADCAST_AUDIENCE + stock_text('stock.business.7a4734d1c672', locale) + _status("style_tone", {"friendly_professional": stock_text('stock.business.3bc4662156ff', locale), "professional": stock_text('stock.business.249a71309b41', locale), "friendly": stock_text('stock.business.98e79db1a92e', locale), "empathetic": stock_text('stock.business.e1069fdb6aa0', locale), "formal": stock_text('stock.business.7e64f36ea574', locale), "informal": stock_text('stock.business.2d473f4f9554', locale)}) + ", " + _status("style_emoji", {"none": stock_text('stock.business.39bc3e580130', locale), "low": stock_text('stock.business.86a1dc8121a3', locale), "medium": stock_text('stock.business.be5f8296df26', locale), "high": stock_text('stock.business.a9809fff3c7c', locale)}) + ", " + _status("style_length", {"compact": stock_text('stock.business.ffdc6d1dcef5', locale), "standard": stock_text('stock.business.0151d05d5af3', locale), "detailed": stock_text('stock.business.4107029ee2b6', locale)}) + stock_text('stock.business.5faa9be445b3', locale),
              _button("material", stock_text('stock.business.a25b372c3271', locale), "broadcast_edit_message", 0),
              _button("preview", stock_text('stock.business.3ecd8dadf492', locale), "broadcast_preview", 0, 1),
              _button("audience", stock_text('stock.business.9277c3ded4a4', locale), "broadcast_edit_audience", 1),
              _button("stop", stock_text('stock.business.6ed95a486f69', locale), "broadcast_stop", 2, when="in_progress"),
              _button("start", stock_text('stock.business.96d189841fea', locale), "broadcast_start", 2, when="can_start"),
              _button("empty", stock_text('stock.business.f54b4eb35307', locale), "broadcast_empty_audience", 2, when="empty_audience"),
              _back("admin_marketing"), _button("home", stock_text('stock.business.9113e1f07642', locale), "start", 90, 1)),
        _editor("broadcast_edit_audience"),
        _page("broadcast_audience_saved", stock_text('stock.business.c8f04ea1f5cb', locale)),
        _page("broadcast_edit_message", stock_text('stock.business.3bab61639189', locale), _back("admin_broadcast")),
        _page("broadcast_poll_mode", stock_text('stock.business.9dc0452ed139', locale),
              _button("clean", stock_text('stock.business.a7e1f5a12714', locale), "broadcast_poll_mode:clean", 0),
              _button("preserve", stock_text('stock.business.43e15e341723', locale), "broadcast_poll_mode:preserve", 1), _back("admin_broadcast")),
        _page("broadcast_content_saved", stock_text('stock.business.fc4d14f3ba1c', locale)),
        _page("broadcast_confirm", stock_text('stock.business.d9eeaff92398', locale) + _BROADCAST_POLL_KIND + stock_text('stock.business.f1c7686653dd', locale) + _BROADCAST_AUDIENCE + stock_text('stock.business.af26b074a43b', locale), *_BROADCAST_CONFIRM_BUTTONS),
        _page("broadcast_confirm_expired", stock_text('stock.business.4f2274d57166', locale), *_BROADCAST_CONFIRM_BUTTONS),
        _page("broadcast_stopping", stock_text('stock.business.cdf9f2a3f3c3', locale)),
        _page("broadcast_progress", stock_text('stock.business.74d4a02001f9', locale), _button("stop", stock_text('stock.business.6ed95a486f69', locale), "broadcast_stop", 0)),
        _page("broadcast_result", stock_text('stock.business.49e3b1b4a1e1', locale),
              _button("close", stock_text('stock.business.2963ce50cf6f', locale), "broadcast_poll_close:{{poll_chat_id}}:{{poll_message_id}}", 0, when="can_close"),
              _button("home", stock_text('stock.business.9113e1f07642', locale), "start", 1)),
        _page("broadcast_poll_closed", stock_text('stock.business.f1e53dcdbd7d', locale), _button("home", stock_text('stock.business.9113e1f07642', locale), "start", 0)),
        _page("broadcast_editor_controls", stock_text('stock.business.207b48de9365', locale), *_BROADCAST_EDITOR_BUTTONS),
        _page("broadcast_editor_dirty_exit_controls", stock_text('stock.business.14c5ccef94de', locale), *_BROADCAST_EXIT_BUTTONS),
        _page("broadcast_editor_error", stock_text('stock.business.e69b6ebba8bb', locale),
              *(dict(button, unless="exiting") for button in _BROADCAST_EDITOR_BUTTONS),
              *(dict(button, when="exiting") for button in _BROADCAST_EXIT_BUTTONS)),
        _page("broadcast_editor_saved", stock_text('stock.business.f04fe429d2a5', locale), *_BROADCAST_EDITOR_BUTTONS),
        _page("broadcast_editor_launch_failed", stock_text('stock.business.7335aef88d2d', locale), *_BROADCAST_EDITOR_BUTTONS),
        _page("broadcast_editor_confirm", stock_text('stock.business.5041375db066', locale) + _BROADCAST_AUDIENCE + stock_text('stock.business.18e0b476cd79', locale), *_BROADCAST_CONFIRM_BUTTONS),
        _page("broadcast_editor_continue", stock_text('stock.business.54901e4d34d4', locale), *_BROADCAST_EDITOR_BUTTONS),
    ) + tuple(_page(key, text, _back("admin_broadcast")) for key, text in (
        ("broadcast_audience_save_failed", stock_text('stock.business.dbb91b9b14d3', locale)),
        ("broadcast_content_unsupported", stock_text('stock.business.d43d2f0ba3ea', locale)),
        ("broadcast_poll_protected", stock_text('stock.business.f7e3d86d83a5', locale)),
        ("broadcast_poll_already_closed", stock_text('stock.business.ad0a2ccc1743', locale)),
        ("broadcast_poll_copy_failed", stock_text('stock.business.3ac8d68e1df9', locale)),
        ("broadcast_content_save_failed", stock_text('stock.business.27b0d1acb374', locale)),
    )) + tuple(_page(key, text) for key, text in (
        ("broadcast_audience_locked", stock_text('stock.business.b351fe2ab00b', locale)),
        ("broadcast_poll_mode_invalid", stock_text('stock.business.51c7c46f7056', locale)),
        ("broadcast_poll_draft_expired", stock_text('stock.business.5931ed65bdab', locale)),
        ("broadcast_poll_prepare_failed", stock_text('stock.business.d25fc64fcf96', locale)),
        ("broadcast_poll_saved", stock_text('stock.business.4a0c1eeeeb30', locale)), ("broadcast_content_missing", stock_text('stock.business.63238f33617d', locale)),
        ("broadcast_poll_unavailable", stock_text('stock.business.c7abcccc1646', locale)),
        ("broadcast_preview_sent", stock_text('stock.business.6d15f50f78ef', locale)), ("broadcast_preview_sending", stock_text('stock.business.6609c2397fb2', locale)),
        ("broadcast_empty_audience", stock_text('stock.business.6285e94c6342', locale)),
        ("broadcast_in_progress", stock_text('stock.business.3456a458bde8', locale)),
        ("broadcast_confirmation_failed", stock_text('stock.business.05e8fd57b0b7', locale)),
        ("broadcast_stop_requested", stock_text('stock.business.7d9b4039dc32', locale)), ("broadcast_stale_reset", stock_text('stock.business.dcef42442347', locale)),
        ("broadcast_not_running", stock_text('stock.business.bb45156aa7b2', locale)), ("broadcast_confirmation_refreshed", stock_text('stock.business.e2dc1df18a9a', locale)),
        ("broadcast_poll_reference_invalid", stock_text('stock.business.2e1b700029b1', locale)),
        ("broadcast_poll_close_failed", stock_text('stock.business.733913b58131', locale)),
        ("broadcast_poll_close_retry", stock_text('stock.business.5f9ce36c877a', locale)),
        ("broadcast_poll_closed_notice", stock_text('stock.business.b541b0a0e497', locale)),
        ("broadcast_interrupted", stock_text('stock.business.162ce322d92f', locale)), ("broadcast_editor_closed", stock_text('stock.business.c3fe92d30c1c', locale)),
        ("broadcast_content_invalid", stock_text('stock.business.3bbd36223ab7', locale)),
        ("broadcast_preview_failed", stock_text('stock.business.251718a3a0e1', locale)),
        ("broadcast_editor_not_saved", stock_text('stock.business.c5805f8b9d79', locale)), ("broadcast_editor_saved_notice", stock_text('stock.business.2fe8f2fd7243', locale)),
        ("broadcast_launch_not_ready", stock_text('stock.business.ef1c51cc9164', locale)), ("broadcast_confirmation_pending", stock_text('stock.business.661f867065dc', locale)),
    ))

    MARKETING_NOTIFICATION_PAGES = (
        _page("marketing_coupon_issued", stock_text('stock.business.91b94b166d10', locale)),
        _page("marketing_referral_rewarded", stock_text('stock.business.d7872cea39f4', locale)),
    )

    BOT_COMMAND_PAGES = tuple(_page(f"bot_command_{command}", description) for command, description in (
        ("start", stock_text('stock.business.d328e53dc456', locale)), ("help", stock_text('stock.business.3e202cd422f5', locale)), ("support", stock_text('stock.business.f0012086d52e', locale)), ("catalog", stock_text('stock.business.d0ef3540b088', locale)),
        ("orders", stock_text('stock.business.13fac71919ff', locale)), ("accesses", stock_text('stock.business.5713d9db1e0d', locale)), ("quotas", stock_text('stock.business.467ecfabe095', locale)),
        ("balance", stock_text('stock.business.bf66030005c2', locale)), ("topup", stock_text('stock.business.2aa2c8fadb67', locale)), ("promo", stock_text('stock.business.7bbf8e03cccf', locale)),
        ("forms", stock_text('stock.business.cfe7c14c3489', locale)), ("workflows", stock_text('stock.business.35e17838db65', locale)), ("id", stock_text('stock.business.f68ba3d8ae6a', locale)),
    ))

    UPDATE_RESULT_PAGES = (
        _page("admin_custom_reset_scheduled", stock_text('stock.business.a8caf5157e0b', locale)),
        _page("admin_maintenance_result", stock_text('stock.business.1a8ba2fe012a', locale)),
        _page("admin_rollback_result", stock_text('stock.business.e55c5e912a75', locale)),
        _page("admin_update_result", stock_text('stock.business.398d324c09df', locale)),
    )

    EXTENSION_NOTICE_PAGES = (
        _page("extension_command_unavailable", stock_text('stock.business.11c060fc0be9', locale)),
        _page("extension_command_failed", stock_text('stock.business.ff01a799362c', locale)),
        _page("extension_callback_unavailable", stock_text('stock.business.ea13e0e09455', locale)),
        _page("extension_callback_failed", stock_text('stock.business.e9cf8fd57e9f', locale)),
    )


    INVENTORY_PAGES = (
        _page("inventory_error", stock_text('stock.business.b9c0d2d8e969', locale), _back("admin_catalog")),
        _page("admin_stock", stock_text('stock.business.c8927d15487e', locale),
            _button("edit", stock_text('stock.business.49c30befd4ab', locale), "admin_stock_edit:{{offer_id}}", 0),
            _button("policy", stock_text('stock.business.2bcabd71ca04', locale), "admin_stock_policy", 1), *_pager("admin_stock:{{offer_id}}"), _back("admin_catalog_offer:{{offer_id}}")),
        _editor("admin_stock_edit"),
        _page("admin_stock_saved", stock_text('stock.business.ad42e5a76d1a', locale), _back("admin_stock:{{offer_id}}:0")),
        _page("admin_stock_policy", stock_text('stock.business.35ff8c09bac8', locale), _back("admin_catalog")),
        _page("admin_stock_policy_saved", stock_text('stock.business.eddfec86fb1b', locale), _back("admin_catalog")),
        _page("admin_stock_allocated", stock_text('stock.business.489ef3251a06', locale), _back("admin_orders")),
    )

    STOCK_PAGES = INVENTORY_PAGES + ACCESS_PAGES + COMMERCE_PAGES + NOTICE_PAGES + MARKETING_MENU_PAGES + CATALOG_PAGES + FORM_PAGES + WORKFLOW_PAGES + JOB_PAGES + MARKETING_PAGES + BROADCAST_PAGES + MARKETING_NOTIFICATION_PAGES + BOT_COMMAND_PAGES + UPDATE_RESULT_PAGES + EXTENSION_NOTICE_PAGES

    # Page access is shared by every locale variant. Result/denial notices, including
    # durable delivery recipients, intentionally stay public; their controls do not.
    from .stock_pages_access import MARKETING, PROMOTIONS, SCENARIOS, apply_access_metadata, permission_groups

    _PAGE_POLICIES = permission_groups((
        ({"permissions": "core.access.view"}, "admin_access admin_access_grants admin_access_grant admin_access_quotas admin_access_quota"),
        ({"permissions": "core.access.manage"}, "admin_access_revoke_confirm admin_access_revoked admin_quota_compensate_confirm admin_quota_compensated"),
        ({"permissions": "core.orders.view"}, "admin_orders admin_order admin_order_filters admin_order_filter_prompt admin_order_filter_invalid admin_order_history admin_order_snapshot"),
        ({"permissions": "core.orders.manage"}, "admin_order_canceled shop_order_fulfilled shop_manual_notice"),
        ({"permissions": "core.payments.view"}, "admin_payments admin_payment_list admin_payment admin_payment_providers"),
        ({"permissions": "core.payments.manage"}, "admin_payment_provider_saved admin_payment_recovery admin_payment_provider_change_review admin_payment_duplicate_received"),
        (PROMOTIONS, "admin_promos admin_promo"),
        ({"permissions": "core.promotions.manage"}, "admin_promo_create admin_promo_edit admin_promo_saved admin_promo_archived"),
        (MARKETING, "admin_marketing"),
        ({"permissions": "core.catalog.view"}, "admin_stock admin_catalog admin_catalog_list admin_catalog_group admin_catalog_product admin_catalog_offer"),
        ({"permissions": ["core.catalog.manage", "core.orders.manage"]}, "admin_stock_allocated"),
        ({"permissions": "core.catalog.manage"}, "admin_stock_edit admin_stock_saved admin_stock_policy admin_stock_policy_saved admin_catalog_group_quick admin_catalog_group_created admin_catalog_choose_group admin_catalog_quick_product admin_catalog_quick_product_price admin_catalog_product_created admin_catalog_editor admin_catalog_saved admin_catalog_archive_confirm admin_catalog_archive_changed admin_catalog_wizard"),
        ({"permissions": "core.forms.view"}, "admin_forms admin_form admin_form_revisions admin_form_submissions admin_form_submission"),
        ({"permissions": "core.forms.manage"}, "admin_form_create admin_form_created admin_form_revision_edit admin_form_revision_saved admin_form_fields admin_form_field_edit admin_form_field_saved"),
        (SCENARIOS, "admin_scenarios"),
        ({"permissions": "core.workflows.view"}, "admin_workflows admin_workflow admin_workflow_steps admin_workflow_runs admin_workflow_run admin_workflow_step admin_workflow_history admin_workflow_revisions"),
        ({"permissions": ["core.workflows.view", "core.jobs.view"]}, "admin_workflow_jobs"),
        ({"permissions": "core.workflows.manage"}, "admin_workflow_create admin_workflow_created admin_fulfillment_template_create admin_fulfillment_template_created admin_workflow_revision_edit admin_workflow_revision_saved admin_workflow_step_edit admin_workflow_step_saved"),
        ({"permissions": "core.events.view"}, "admin_events admin_event"),
        ({"permissions": "core.jobs.view"}, "admin_jobs admin_schedules admin_schedule admin_schedule_history admin_occurrence admin_background_jobs admin_job admin_job_attempts admin_worker_status"),
        ({"permissions": "core.jobs.manage"}, "admin_schedule_create admin_schedule_created admin_schedule_edit admin_schedule_saved"),
        ({"permissions": "core.marketing.manage"}, "admin_coupons admin_coupon admin_coupon_issue admin_coupon_auto admin_coupon_saved admin_lapsed_access admin_lapsed_edit admin_lapsed_saved admin_lapsed_result admin_referrals admin_referrals_edit admin_referrals_saved admin_referral_rewards"),
        ({"permissions": "core.marketing.broadcast"}, "admin_broadcast broadcast_edit_audience broadcast_audience_saved broadcast_edit_message broadcast_poll_mode broadcast_content_saved broadcast_confirm broadcast_editor_controls broadcast_editor_dirty_exit_controls broadcast_editor_confirm broadcast_editor_continue"),
    ))
    from bot.services.payment_gateways.specs import PROVIDER_FIELDS
    for provider, fields in PROVIDER_FIELDS.items():
        _PAGE_POLICIES["admin_payment_setup_" + provider] = {"permissions": "core.payments.view"}
        for field in fields:
            _PAGE_POLICIES[f"admin_pay_field_{provider}_{field}"] = {"permissions": "core.payments.manage"}
    for key in ("admin_pay_visibility", "admin_pay_rates", "admin_pay_rate_input"):
        _PAGE_POLICIES[key] = {"permissions": ["core.payments.manage", "core.roles.assign_owner"]}
    STOCK_PAGES = apply_access_metadata(STOCK_PAGES, _PAGE_POLICIES, button_policies={
        ("admin_stock", "edit"): {"permissions": "core.catalog.manage"},
        ("admin_stock", "policy"): {"permissions": "core.catalog.manage"},
        ("admin_catalog_offer", "stock"): {"permissions": "core.catalog.view"},
        ("admin_order", "allocate_stock"): {"permissions": ["core.catalog.manage", "core.orders.manage"]},
        ("admin_catalog_list", "item"): {"permissions": "core.catalog.view"},
        ("admin_catalog_list", "back"): {"permissions": "core.catalog.view"},
        ("admin_catalog_list", "create_product"): {"permissions": "core.catalog.manage"},
        ("admin_catalog_saved", "open"): {"permissions": "core.catalog.view"},
        ("admin_catalog_archive_confirm", "back"): {"permissions": "core.catalog.view"},
        ("admin_catalog_archive_changed", "open"): {"permissions": "core.catalog.view"},
        ("admin_payment_providers", "provider"): {"permissions": "core.payments.view"},
    })

    return tuple(STOCK_PAGES)


STOCK_PAGES = build_pages("ru")
