"""Shared page structure, materialized from stock language catalogs."""
from __future__ import annotations

from localization import text as stock_text


def build_pages(locale: str):
    """Database defaults for user pages and support presentation."""

    from typing import Any
    from bot.services.payment_gateways.specs import INTERNATIONAL_PROVIDERS


    def _enum(path: str, labels: dict[str, str]) -> str:
        """Expand stock definitions once; labels are stored with each page variant."""
        return "".join("{{#" + path + "." + key + "}}" + value + "{{/" + path + "." + key + "}}" for key, value in labels.items())


    _ACCESS_LABELS = {"scheduled": stock_text('stock.user.3ca3c1b92976', locale), "active": stock_text('stock.user.a87a4b39c304', locale), "expired": stock_text('stock.user.85d3fd5f95a2', locale), "exhausted": stock_text('stock.user.0b482117a529', locale), "revoked": stock_text('stock.user.c9b3ac9dd940', locale)}
    _QUOTA_LABELS = {"active": stock_text('stock.user.983ec1306814', locale), "exhausted": stock_text('stock.user.7e6c3f88730c', locale), "expired": stock_text('stock.user.951e38b7eb0a', locale), "revoked": stock_text('stock.user.b51855208240', locale)}
    _ORDER_PAYMENT_LABELS = {"not_required": stock_text('stock.user.32a16a51b5fc', locale), "pending": stock_text('stock.user.c677b1bcc115', locale), "confirmed": stock_text('stock.user.307f8ab3b4f0', locale), "canceled": stock_text('stock.user.01539dd0d48a', locale), "failed": stock_text('stock.user.44d4090ae9e4', locale)}
    _FULFILLMENT_LABELS = {"not_started": stock_text('stock.user.9c67e9156f0b', locale), "queued": stock_text('stock.user.f8ba02ed0672', locale), "running": stock_text('stock.user.bd280ebe5bda', locale), "awaiting_user": stock_text('stock.user.ce0bd9aa8721', locale), "awaiting_admin": stock_text('stock.user.31c0196b04fe', locale), "awaiting_external": stock_text('stock.user.377a17332e03', locale), "completed": stock_text('stock.user.5f9b6607de24', locale), "failed": stock_text('stock.user.44d4090ae9e4', locale), "canceled": stock_text('stock.user.8a097230170f', locale)}
    _PROVIDER_LABELS = {
        "telegram_stars": "⭐ Telegram Stars", "crypto_pay": "💎 Crypto Pay",
        "telegram_payments": "💳 Telegram Payments", "yookassa": stock_text("stock.user.0dcb2f8a1113", locale),
        "wata": "🌊 WATA", "platega": "💸 Platega", "cardlink": "🔗 Cardlink", "ya_seller": "💎 Ya.Seller",
        **{key: f"{icon} {name}" for key, (name, icon, _) in INTERNATIONAL_PROVIDERS.items()},
        "balance": stock_text("stock.user.ee2d4e518a09", locale), "demo": stock_text("stock.user.cb536cac7c8b", locale),
    }
    _PAYMENT_ERRORS = (
        stock_text('stock.user.978c1584cb7f', locale)
    )
    _FORM_ERRORS = {
        "required": stock_text('stock.user.4911b84e4b8d', locale),
        "text": stock_text('stock.user.3442f4b85d08', locale),
        "datetime": stock_text('stock.user.eb664b638ffc', locale),
        "choice": stock_text('stock.user.55fe0f51f523', locale),
        "media": stock_text('stock.user.9dc9dacc023b', locale),
        "media_type": stock_text('stock.user.b0f58af18e56', locale),
        "media_size": stock_text('stock.user.50e99ba9a679', locale),
        "media_reference_size": stock_text('stock.user.f6c481ca00fd', locale),
        "min_length": stock_text('stock.user.a265e760556b', locale), "max_length": stock_text('stock.user.136c3700875a', locale),
        "pattern": stock_text('stock.user.1921f83f3773', locale), "number": stock_text('stock.user.0caabae7af04', locale),
        "number_nonfinite": stock_text('stock.user.53840e989039', locale), "number_size": stock_text('stock.user.84912c9ac893', locale),
        "min_value": stock_text('stock.user.f4c1723c995e', locale), "max_value": stock_text('stock.user.0a5f99257e29', locale),
        "date": stock_text('stock.user.a447bf8cee6d', locale), "contact": stock_text('stock.user.7d65c059c304', locale),
        "contact_phone": stock_text('stock.user.6af921c76fa8', locale), "location": stock_text('stock.user.702ec46d707b', locale),
        "location_invalid": stock_text('stock.user.ff4488e8acf4', locale), "location_range": stock_text('stock.user.d1b1352397b9', locale),
        "confirmation": stock_text('stock.user.b2f163864a38', locale), "confirmation_required": stock_text('stock.user.144b942e9f8d', locale),
    }


    def _button(
        button_id: str,
        label: str,
        action_type: str,
        action_value: str,
        row: int,
        col: int = 0,
        **options: Any,
    ) -> dict[str, Any]:
        return {
            "id": button_id,
            "label": label,
            "action_type": action_type,
            "action_value": action_value,
            "row": row,
            "col": col,
            "is_hidden": False,
            **options,
        }


    _SUPPORT_USER = (
        stock_text('stock.user.1f97b2a2c84d', locale)
    )
    _SUPPORT_NAV = [
        _button("back_order", stock_text('stock.user.0ea5d3b0ea95', locale), "callback", "admin_order:{{order_id}}", 0, when="back_to_order"),
        _button("back_account", stock_text('stock.user.0ea5d3b0ea95', locale), "callback", "admin_account_view:{{user_id}}", 0, when="back_to_account"),
        _button("home", stock_text('stock.user.af36dffcb331', locale), "callback", "admin_panel", 0, 1),
    ]


    def _support_notice(key: str, text: str) -> dict[str, Any]:
        return {"page_key": key, "text": text,
                "buttons": [_button("home", stock_text('stock.user.af36dffcb331', locale), "callback", "admin_panel", 0)]}


    STOCK_PAGES: tuple[dict[str, Any], ...] = (
        {"page_key": "telegram_invoice_title", "text": stock_text('stock.user.bfe20ee4c9a3', locale), "buttons": []},
        {"page_key": "telegram_invoice_description", "text": stock_text('stock.user.bfe20ee4c9a3', locale), "buttons": []},
        {"page_key": "telegram_invoice_price", "text": stock_text('stock.user.bfe20ee4c9a3', locale), "buttons": []},
        {"page_key": "telegram_pre_checkout_error", "text": _enum("errors", {
            "account_action_forbidden": stock_text('stock.user.e1f340f17173', locale),
            "payment_not_found": stock_text('stock.user.c4eb1f8ff3e7', locale),
            "payment_provider_mismatch": stock_text('stock.user.a10efc214ee5', locale),
            "payment_already_terminal": stock_text('stock.user.5bef8bb5b091', locale),
            "payment_amount_mismatch": stock_text('stock.user.33a51fdefe2d', locale),
            "order_not_pending_payment": stock_text('stock.user.cb4acc08c4cb', locale),
            "stock_reservation_expired": stock_text('stock.user.dae58225b780', locale),
        }), "buttons": []},
        {"page_key": "referral_disabled", "text": stock_text('stock.user.4358a96070c3', locale), "buttons": []},
        {"page_key": "referral_link_unavailable", "text": stock_text('stock.user.7004c27d9017', locale), "buttons": []},
        {"page_key": "referral_bound", "text": stock_text('stock.user.b8ecaaa829e3', locale), "buttons": []},
        {
            "page_key": "admin_support_compose",
            "text": (
                stock_text('stock.user.104826f1a6a2', locale)
                + _SUPPORT_USER + stock_text('stock.user.39260dccd411', locale)
            ),
            "buttons": _SUPPORT_NAV,
        },
        {
            "page_key": "admin_support_card",
            "text": (
                stock_text('stock.user.f0c4bbba2ec5', locale)
                + _SUPPORT_USER + stock_text('stock.user.b0a0902eb899', locale)
            ),
            "buttons": [_button("reply", stock_text('stock.user.45ebc56c16b2', locale), "callback", "admin_support_reply:{{thread_id}}", 0)],
        },
        {"page_key": "admin_support_unsupported", "text": stock_text('stock.user.72ee265f2b59', locale), "buttons": _SUPPORT_NAV},
        _support_notice("admin_support_denied", stock_text('stock.user.0ef775c2a7f6', locale)),
        _support_notice("admin_support_invalid_user", stock_text('stock.user.0f8a2ceda097', locale)),
        _support_notice("admin_support_user_missing", stock_text('stock.user.2f63e8b5a5cf', locale)),
        _support_notice("admin_support_no_binding", stock_text('stock.user.c145e6fc7a92', locale)),
        _support_notice("admin_support_order_mismatch", stock_text('stock.user.f3e99a048bca', locale)),
        _support_notice("admin_support_invalid_thread", stock_text('stock.user.0ca029851359', locale)),
        _support_notice("admin_support_thread_missing", stock_text('stock.user.3c760a8a3363', locale)),
        _support_notice("admin_support_claimed", stock_text('stock.user.323172f7fe8d', locale)),
        _support_notice("admin_support_create_failed", stock_text('stock.user.5240de6f007d', locale)),
        _support_notice("admin_support_state_invalid", stock_text('stock.user.fac88e2bd1e0', locale)),
        _support_notice("admin_support_bot_blocked", stock_text('stock.user.aa4d2340bb41', locale)),
        _support_notice("admin_support_delivery_failed", stock_text('stock.user.b5248ed08727', locale)),
        _support_notice("admin_support_sent", stock_text('stock.user.a300102c2edf', locale)),
        {"page_key": "admin_form_received", "text": stock_text('stock.user.02257cb5b51b', locale), "buttons": []},
        {"page_key": "workflow_service_request_notice", "text": stock_text('stock.user.814b3cfd8cd7', locale), "buttons": []},
        {"page_key": "workflow_generated_file", "text": stock_text('stock.user.dcabb9c52c91', locale), "buttons": []},
        {"page_key": "interaction_stale", "text": stock_text('stock.user.501b0c81525e', locale), "buttons": []},
        {"page_key": "interaction_done", "text": stock_text('stock.user.ef05d57959cf', locale), "buttons": []},
        {"page_key": "payment_method_unavailable", "text": stock_text('stock.user.ad20ec1bc8d3', locale), "buttons": []},
        {"page_key": "payment_check_failed", "text": stock_text('stock.user.b5f14c36ce1b', locale), "buttons": []},
        {"page_key": "order_promo_help", "text": stock_text('stock.user.899e96b1a0da', locale), "buttons": []},
        {
            "page_key": "main",
            "text": stock_text('stock.user.6fc701f21db5', locale),
            "buttons": [
                _button("mini_app", stock_text('stock.user.1e7886fba8a9', locale), "web_app", "/", 1),
                _button("admin_panel", stock_text('stock.user.2b3144241602', locale), "callback", "admin_panel", 9999,
                        access_policy={"permissions": "core.admin.access"}),
            ],
        },
        {
            "page_key": "help",
            "text": (
                stock_text('stock.user.c7bbde9cadba', locale)
            ),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "custom_profile",
            "text": (
                stock_text('stock.user.2f918204470d', locale)
            ),
            "buttons": [
                _button("show_id", stock_text('stock.user.a9d5f8a064fb', locale), "internal", "cmd_show_id", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
            "hooks": ["widget_profile"],
        },
        {
            "page_key": "show_id",
            "text": stock_text('stock.user.51a54f1ed229', locale),
            "buttons": [_button("back", stock_text('stock.user.0ea5d3b0ea95', locale), "route", "profile", 0)],
        },
        {
            "page_key": "access_blocked",
            "text": stock_text('stock.user.55bac3baa054', locale),
            "buttons": [],
        },
        {
            "page_key": "action_unavailable",
            "text": stock_text('stock.user.d1582d40109e', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "screen_unavailable",
            "text": stock_text('stock.user.8242c765f11d', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "support_start",
            "text": stock_text('stock.user.7a2ce31aa092', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
            "hooks": ["widget_support"],
        },
        {
            "page_key": "support_status",
            "text": (
                stock_text('stock.user.ba495e5721cd', locale)
            ),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
            "hooks": ["widget_support"],
        },
        {
            "page_key": "support_reply_start",
            "text": stock_text('stock.user.e322253bd26e', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "support_reply",
            "text": "",
            "buttons": [
                _button("btn_support_reply", stock_text('stock.user.603a761fd6f6', locale), "system", "", 0),
                _button("btn_back_main", stock_text('stock.user.572e78d4cdcb', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "support_sent",
            "text": stock_text('stock.user.283076927de5', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "support_failed",
            "text": stock_text('stock.user.99288d697c8e', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "support_format_unsupported",
            "text": stock_text('stock.user.9c4f7369905d', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "support_thread_unavailable",
            "text": stock_text('stock.user.e35734e21e0f', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "catalog_empty",
            "text": (
                stock_text('stock.user.d93785b37a93', locale)
            ),
            "buttons": [
                _button("setup", stock_text("shop.first_product", locale), "callback", "admin_catalog_choose_group", 0,
                        access_policy={"permissions": "core.catalog.manage"}),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 100),
            ],
        },
        {
            "page_key": "catalog_disabled",
            "text": stock_text('stock.user.3ecb55892042', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "catalog_groups",
            "text": stock_text('stock.user.f63afbd2f362', locale),
            "buttons": [
                _button("catalog_groups", "📂 {{item.name_short}}", "callback", "catalog_group:{{item.id}}:0", 0, repeat="groups"),
                _button("previous", stock_text('stock.user.0ea5d3b0ea95', locale), "callback", "catalog_groups_page:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text('stock.user.ba6fe5afcd17', locale), "callback", "catalog_groups_page:{{next_page}}", 90, 1, when="has_next"),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 100),
            ],
        },
        {
            "page_key": "catalog_products",
            "text": stock_text('stock.user.e0bb6660e4dc', locale),
            "buttons": [
                _button("catalog_products", stock_text("shop.catalog_price", locale), "callback", "catalog_product:{{item.id}}", 0, repeat="products"),
                _button("previous", stock_text('stock.user.0ea5d3b0ea95', locale), "callback", "catalog_group:{{group_id}}:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text('stock.user.ba6fe5afcd17', locale), "callback", "catalog_group:{{group_id}}:{{next_page}}", 90, 1, when="has_next"),
                _button("cart", stock_text('stock.user.ec1808413ddc', locale), "internal", "cmd_cart", 95),
                _button("catalog_root", stock_text('stock.user.8057153423e3', locale), "internal", "cmd_catalog", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "catalog_product",
            "text": "<b>%product%</b>{{#description}}\n{{description}}{{/description}}",
            "buttons": [
                _button("catalog_offers", "🔖 {{item.name_short}} · {{item.price}}", "callback", "catalog_offer:{{item.id}}", 0, repeat="offers"),
                _button("previous", stock_text('stock.user.0ea5d3b0ea95', locale), "callback", "catalog_product:{{product_id}}:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text('stock.user.ba6fe5afcd17', locale), "callback", "catalog_product:{{product_id}}:{{next_page}}", 90, 1, when="has_next"),
                _button("catalog_root", stock_text('stock.user.b353adf597d3', locale), "callback", "catalog_group:{{group_id}}:0", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "catalog_product_single_offer",
            "text": (
                stock_text('stock.user.c95844b4141d', locale)
            ),
            "buttons": [
                _button("btn_cart_add", stock_text('stock.user.4a252fb127a9', locale), "system", "", 0, color="primary"),
                _button("btn_catalog_buy", stock_text('stock.user.364dcb8aa7c8', locale), "system", "", 1),
                _button("cart", stock_text('stock.user.ec1808413ddc', locale), "internal", "cmd_cart", 2),
                _button("catalog_root", stock_text('stock.user.b353adf597d3', locale), "callback", "catalog_group:{{group_id}}:0", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "catalog_offer",
            "text": (
                stock_text('stock.user.de5afb8a2ddd', locale)
            ),
            "buttons": [
                _button("btn_cart_add", stock_text('stock.user.4a252fb127a9', locale), "system", "", 0, color="primary"),
                _button("btn_catalog_buy", stock_text('stock.user.364dcb8aa7c8', locale), "system", "", 1),
                _button("cart", stock_text('stock.user.ec1808413ddc', locale), "internal", "cmd_cart", 2),
                _button("catalog_root", stock_text('shop.back_product', locale), "callback", "catalog_product:{{product_id}}", 100, when="from_product"),
                _button("catalog_home", stock_text('stock.user.b353adf597d3', locale), "internal", "cmd_catalog", 100, when="direct_link"),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "catalog_unavailable",
            "text": stock_text('stock.user.12958d8019aa', locale),
            "buttons": [
                _button("catalog_root", stock_text('stock.user.b353adf597d3', locale), "internal", "cmd_catalog", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "order_checkout",
            "text": (
                stock_text('stock.user.ce72b26f1892', locale)
            ),
            "buttons": [
                _button("btn_order_confirm", stock_text('stock.user.91e0781be28b', locale), "system", "", 0),
                _button("btn_order_continue", stock_text('stock.user.60db74890eeb', locale), "system", "", 3),
                _button("btn_order_promo", stock_text('stock.user.9dd3edfc48a1', locale), "system", "", 1),
                _button("btn_order_cancel", stock_text('stock.user.f30ec77c7f5d', locale), "system", "", 2),
                _button("orders", stock_text('stock.user.63bf93b8aa35', locale), "internal", "cmd_orders", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "payment_methods",
            "text": (
                stock_text('stock.user.9456747c8ec0', locale)
            ),
            "buttons": [
                _button("payment_methods", "{{#item.is_extension}}{{item.name}}{{/item.is_extension}}" + _enum("item.stock", _PROVIDER_LABELS), "callback", "payment_method:{{data.order.id}}:{{item.token}}:{{data.order.latest_payment_attempt}}", 0, repeat="methods"),
                _button("btn_order_cancel", stock_text('stock.user.f30ec77c7f5d', locale), "system", "", 100),
                _button("orders", stock_text('stock.user.63bf93b8aa35', locale), "internal", "cmd_orders", 101),
            ],
        },
        {
            "page_key": "payment_pending",
            "text": (
                stock_text('stock.user.b5b2e7024da4', locale)
            ),
            "buttons": [
                _button("btn_payment_open", stock_text('stock.user.c659bb61994b', locale), "system", "", 0),
                _button("btn_payment_check", stock_text('stock.user.2edc32dafc36', locale), "system", "", 1),
                _button("btn_payment_switch", stock_text('stock.user.7b272da32a59', locale), "system", "", 2),
                _button("btn_order_detail", stock_text('stock.user.2d568b0b1338', locale), "system", "", 3),
            ],
        },
        {
            "page_key": "payment_confirmed",
            "text": (
                stock_text('stock.user.ad99e8c3b57f', locale) + _enum("order.payment_states", _ORDER_PAYMENT_LABELS) + stock_text('stock.user.8d3c8b8e4d23', locale) + _enum("order.fulfillment_states", _FULFILLMENT_LABELS) + stock_text('stock.user.f2fe78d18e20', locale)
            ),
            "buttons": [
                _button("btn_order_detail", stock_text('stock.user.2d568b0b1338', locale), "system", "", 0),
                _button("orders", stock_text('stock.user.63bf93b8aa35', locale), "internal", "cmd_orders", 1),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 2),
            ],
        },
        {
            "page_key": "order_queued",
            "text": (
                stock_text('stock.user.84323728404a', locale) + _enum("order.payment_states", _ORDER_PAYMENT_LABELS) + stock_text('stock.user.8d3c8b8e4d23', locale) + _enum("order.fulfillment_states", _FULFILLMENT_LABELS) + stock_text('stock.user.1e93b0bb4d52', locale)
            ),
            "buttons": [
                _button("btn_order_detail", stock_text('stock.user.2d568b0b1338', locale), "system", "", 0),
                _button("orders", stock_text('stock.user.63bf93b8aa35', locale), "internal", "cmd_orders", 1),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 2),
            ],
        },
        {
            "page_key": "payment_failed",
            "text": (
                stock_text('stock.user.fc0ed796c0d4', locale)
                + _PAYMENT_ERRORS
            ),
            "buttons": [
                _button("btn_payment_switch", stock_text('stock.user.fbf0c1785fc0', locale), "system", "", 0),
                _button("providers", stock_text("shop.providers", locale), "callback", "admin_payment_providers", 1, when="error.no_methods",
                        access_policy={"permissions": "core.payments.manage"}),
                _button("btn_order_detail", stock_text('stock.user.2d568b0b1338', locale), "system", "", 2),
            ],
        },
        {
            "page_key": "accesses_list",
            "text": stock_text('stock.user.3bf24e3cd4df', locale),
            "buttons": [
                _button("accesses_list", "🎟 {{item.scope_short}} · " + _enum("item.states", _ACCESS_LABELS), "callback", "access_detail:{{item.grant_id}}", 0, repeat="accesses"),
                _button("previous", stock_text("runtime.navigation.previous_page", locale), "callback", "accesses_page:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text("runtime.navigation.next_page", locale), "callback", "accesses_page:{{next_page}}", 90, 1, when="has_next"),
                _button("quotas", stock_text('stock.user.10a1f039e5a2', locale), "internal", "cmd_quotas", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "accesses_empty",
            "text": stock_text('stock.user.53e89ab6e290', locale),
            "buttons": [
                _button("catalog", stock_text('stock.user.b353adf597d3', locale), "internal", "cmd_catalog", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "access_detail",
            "text": (
                stock_text('stock.user.2d6d8fba1626', locale) + _enum("access.states", _ACCESS_LABELS) + stock_text('stock.user.ba8acde474b0', locale)
            ),
            "buttons": [
                _button("accesses", stock_text('stock.user.e3237881e045', locale), "internal", "cmd_accesses", 0),
                _button("quotas", stock_text('stock.user.10a1f039e5a2', locale), "internal", "cmd_quotas", 1),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 2),
            ],
        },
        {
            "page_key": "access_unavailable",
            "text": stock_text('stock.user.9b0c45c1f48b', locale),
            "buttons": [
                _button("accesses", stock_text('stock.user.e3237881e045', locale), "internal", "cmd_accesses", 0),
            ],
        },
        {
            "page_key": "quotas_list",
            "text": stock_text('stock.user.24b1067e30a0', locale),
            "buttons": [
                _button("quotas_list", "📊 {{item.feature_short}} · {{item.remaining}}/{{item.quota_limit}}", "callback", "quota_detail:{{item.quota_id}}", 0, repeat="quotas"),
                _button("previous", stock_text("runtime.navigation.previous_page", locale), "callback", "quotas_page:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text("runtime.navigation.next_page", locale), "callback", "quotas_page:{{next_page}}", 90, 1, when="has_next"),
                _button("accesses", stock_text('stock.user.d22a5debb8b4', locale), "internal", "cmd_accesses", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "quotas_empty",
            "text": stock_text('stock.user.e866a9aad826', locale),
            "buttons": [
                _button("accesses", stock_text('stock.user.d22a5debb8b4', locale), "internal", "cmd_accesses", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "quota_detail",
            "text": (
                stock_text('stock.user.5172616c846b', locale) + _enum("quota.states", _QUOTA_LABELS) + stock_text('stock.user.40a00126e6d0', locale)
            ),
            "buttons": [
                _button("quotas", stock_text('stock.user.2505e3c46f02', locale), "internal", "cmd_quotas", 0),
                _button("accesses", stock_text('stock.user.d22a5debb8b4', locale), "internal", "cmd_accesses", 1),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 2),
            ],
        },
        {
            "page_key": "quota_unavailable",
            "text": stock_text('stock.user.baf8e5b1e715', locale),
            "buttons": [
                _button("quotas", stock_text('stock.user.2505e3c46f02', locale), "internal", "cmd_quotas", 0),
            ],
        },
        {
            "page_key": "access_expiring",
            "text": (
                stock_text('stock.user.428c297a9b78', locale)
            ),
            "buttons": [
                _button("accesses", stock_text('stock.user.d22a5debb8b4', locale), "internal", "cmd_accesses", 0),
            ],
        },
        {
            "page_key": "access_expired",
            "text": (
                stock_text('stock.user.5088175f3b8e', locale)
            ),
            "buttons": [
                _button("accesses", stock_text('stock.user.d22a5debb8b4', locale), "internal", "cmd_accesses", 0),
                _button("catalog", stock_text('stock.user.b353adf597d3', locale), "internal", "cmd_catalog", 1),
            ],
        },
        {
            "page_key": "orders_list",
            "text": stock_text('stock.user.d46153d5fa2d', locale),
            "buttons": [
                _button("orders_list", "📦 {{item.public_order_id}} · " + _enum("item.payment_states", _ORDER_PAYMENT_LABELS), "callback", "order_detail:{{item.public_order_id}}", 0, repeat="orders"),
                _button("previous", stock_text("runtime.navigation.previous_page", locale), "callback", "orders_page:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text("runtime.navigation.next_page", locale), "callback", "orders_page:{{next_page}}", 90, 1, when="has_next"),
                _button("catalog", stock_text('stock.user.b353adf597d3', locale), "internal", "cmd_catalog", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "orders_empty",
            "text": stock_text('stock.user.33f2bba16597', locale),
            "buttons": [
                _button("catalog", stock_text('stock.user.b353adf597d3', locale), "internal", "cmd_catalog", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "order_detail",
            "text": (
                stock_text('stock.user.0f794a54bfbf', locale) + _enum("item.fulfillment_states", _FULFILLMENT_LABELS) + stock_text('stock.user.d66a6bd6b2e9', locale) + _enum("order.payment_states", _ORDER_PAYMENT_LABELS) + stock_text('stock.user.8d3c8b8e4d23', locale) + _enum("order.fulfillment_states", _FULFILLMENT_LABELS) + stock_text('stock.user.31112a102353', locale)
            ),
            "buttons": [
                _button("btn_order_continue", stock_text('stock.user.f34cd4f502c8', locale), "system", "", 0),
                _button("btn_order_cancel", stock_text('stock.user.f30ec77c7f5d', locale), "system", "", 1),
                _button("btn_order_support", stock_text('stock.user.db6d648c03f7', locale), "system", "", 2),
                _button("orders", stock_text('stock.user.63bf93b8aa35', locale), "internal", "cmd_orders", 100),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 101),
            ],
        },
        {
            "page_key": "order_stock_unavailable",
            "text": stock_text('stock.user.70b2ddcd0344', locale),
            "buttons": [_button("orders", stock_text('stock.user.13fac71919ff', locale), "internal", "cmd_orders", 0), _button("cart", stock_text('stock.user.ec1808413ddc', locale), "internal", "cmd_cart", 1)],
        },
        {
            "page_key": "order_unavailable",
            "text": stock_text('stock.user.c8dc141bfbb6', locale),
            "buttons": [
                _button("orders", stock_text('stock.user.63bf93b8aa35', locale), "internal", "cmd_orders", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "promo_landing",
            "text": (
                stock_text('stock.user.afdcc2bdbe0a', locale)
            ),
            "buttons": [
                _button("catalog", stock_text('stock.user.3cb36cb968ca', locale), "internal", "cmd_catalog", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "promo_invalid",
            "text": stock_text('stock.user.dbc5242edcca', locale),
            "buttons": [
                _button("catalog", stock_text('stock.user.3cb36cb968ca', locale), "internal", "cmd_catalog", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "referral",
            "text": (
                stock_text('stock.user.38f6666b27a1', locale) + _enum("item.states", {"pending": stock_text('stock.user.8cec5d19420f', locale), "applied": stock_text('stock.user.84509e68aa93', locale), "skipped": stock_text('stock.user.921707c26dcb', locale), "failed": stock_text('stock.user.44d4090ae9e4', locale)}) + stock_text('stock.user.87e075104d24', locale)
            ),
            "buttons": [
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0),
            ],
        },
        {
            "page_key": "balance",
            "text": (
                stock_text('stock.user.dde63af97452', locale)
            ),
            "buttons": [
                _button("orders", stock_text('stock.user.63bf93b8aa35', locale), "internal", "cmd_orders", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "topup_methods",
            "text": (
                stock_text('stock.user.480a9040fa6f', locale)
            ),
            "buttons": [
                _button("payment_methods", "{{#item.is_extension}}{{item.name}}{{/item.is_extension}}" + _enum("item.stock", _PROVIDER_LABELS), "callback", "topup_method:{{data.amount_minor}}:{{data.currency}}:{{item.token}}", 0, repeat="methods"),
                _button("balance", stock_text('stock.user.3bda299940df', locale), "internal", "cmd_balance", 100),
            ],
        },
        {
            "page_key": "topup_pending",
            "text": (
                stock_text('stock.user.d0203690e1a7', locale)
            ),
            "buttons": [
                _button("btn_payment_open", stock_text('stock.user.c659bb61994b', locale), "system", "", 0),
                _button("btn_payment_check", stock_text('stock.user.2edc32dafc36', locale), "system", "", 1),
                _button("balance", stock_text('stock.user.3bda299940df', locale), "internal", "cmd_balance", 100),
            ],
        },
        {
            "page_key": "topup_confirmed",
            "text": (
                stock_text('stock.user.506d89ceac23', locale)
            ),
            "buttons": [
                _button("balance", stock_text('stock.user.485a34f3e4c9', locale), "internal", "cmd_balance", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "topup_failed",
            "text": (
                stock_text('stock.user.1494fd494163', locale) + _PAYMENT_ERRORS
            ),
            "buttons": [
                _button("balance", stock_text('stock.user.3bda299940df', locale), "internal", "cmd_balance", 0),
            ],
        },
        {
            "page_key": "forms_list",
            "text": stock_text('stock.user.4bba7012e874', locale),
            "buttons": [
                _button("forms", "🧾 {{item.title_short}}", "callback", "form_start:{{item.id}}", 0, repeat="forms"),
                _button("previous", stock_text('stock.user.0ea5d3b0ea95', locale), "callback", "forms_page:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text('stock.user.ba6fe5afcd17', locale), "callback", "forms_page:{{next_page}}", 90, 1, when="has_next"),
                _button("resume", stock_text('stock.user.284c701784db', locale), "callback", "form_resume", 91, when="has_open_form"),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 100),
            ],
        },
        {
            "page_key": "forms_empty",
            "text": stock_text('stock.user.512f6d205af4', locale),
            "buttons": [
                _button("resume", stock_text('stock.user.284c701784db', locale), "callback", "form_resume", 0, when="has_open_form"),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "form_prompt",
            "text": (
                stock_text('stock.user.6c70a98b60c2', locale) + _enum("error.kinds", _FORM_ERRORS) + "{{/error.is_stock}}"
            ),
            "buttons": [
                _button("form_options", stock_text('stock.user.a60389a99249', locale), "interaction", "{{item.action}}", 0,
                        repeat="options", columns=2, action_params={"field_id": "$item.field_id", "value": "$item.value"}),
                _button("form_next", stock_text('stock.user.8be7038ff54f', locale), "interaction", "form.next", 50),
                _button("form_back", stock_text('stock.user.0ea5d3b0ea95', locale), "interaction", "form.back", 51, 0),
                _button("form_cancel", stock_text('stock.user.02c953a4bb24', locale), "interaction", "form.cancel", 51, 1),
            ],
        },
        {
            "page_key": "form_review",
            "text": (
                stock_text('stock.user.8abffafc71b8', locale)
            ),
            "buttons": [
                _button("review_previous", stock_text('stock.user.2b5e45aa3fed', locale), "interaction", "form.review_page", 2, when="has_previous", action_params={"page": "$data.previous_page"}),
                _button("review_next", stock_text('stock.user.27ffc10bda20', locale), "interaction", "form.review_page", 2, 1, when="has_next", action_params={"page": "$data.next_page"}),
                _button("attachment", "📎 {{item.label}}", "callback", "form_file:{{item.attachment_id}}", 3, repeat="attachments", columns=1),
                _button("form_submit", stock_text('stock.user.3bb92498fdc3', locale), "interaction", "form.submit", 0),
                _button("form_back", stock_text('stock.user.0ea5d3b0ea95', locale), "interaction", "form.back", 1, 0),
                _button("form_cancel", stock_text('stock.user.02c953a4bb24', locale), "interaction", "form.cancel", 1, 1),
            ],
        },
        {
            "page_key": "form_completed",
            "text": stock_text('stock.user.de513211c91e', locale),
            "buttons": [
                _button("forms", stock_text('stock.user.3c300ec8c2ed', locale), "internal", "cmd_forms", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "form_cancelled",
            "text": stock_text('stock.user.60e28810f84c', locale),
            "buttons": [
                _button("forms", stock_text('stock.user.3c300ec8c2ed', locale), "internal", "cmd_forms", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "form_conflict",
            "text": (
                stock_text('stock.user.149eabf4940e', locale)
            ),
            "buttons": [
                _button("resume", stock_text('stock.user.284c701784db', locale), "callback", "form_resume", 0, when="has_open_form"),
                _button("replace", stock_text('stock.user.e274f50dbcce', locale), "callback", "form_r:{{form_id}}:{{replacement_state}}", 1, when="can_replace"),
                _button("forms", stock_text('stock.user.3c300ec8c2ed', locale), "internal", "cmd_forms", 2),
            ],
        },
        {
            "page_key": "form_configuration_changed",
            "text": (
                stock_text('stock.user.b7a9b22e282c', locale)
            ),
            "buttons": [
                _button("order", stock_text('stock.user.2d568b0b1338', locale), "callback", "order_detail:{{public_order_id}}", 0, when="has_order"),
                _button("support", stock_text('stock.user.db6d648c03f7', locale), "callback", "order_support:{{public_order_id}}", 1, when="has_order"),
                _button("forms", stock_text('stock.user.3c300ec8c2ed', locale), "internal", "cmd_forms", 0, unless="has_order"),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 2),
            ],
        },
        {
            "page_key": "form_unavailable",
            "text": stock_text('stock.user.9e0448748594', locale),
            "buttons": [
                _button("forms", stock_text('stock.user.3c300ec8c2ed', locale), "internal", "cmd_forms", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "workflows_list",
            "text": stock_text('stock.user.364f036f7b4f', locale),
            "buttons": [
                _button("workflows", "🔀 {{item.title_short}}", "callback", "workflow_start:{{item.id}}", 0, repeat="workflows"),
                _button("previous", stock_text('stock.user.0ea5d3b0ea95', locale), "callback", "workflows_page:{{previous_page}}", 90, when="has_previous"),
                _button("next", stock_text('stock.user.ba6fe5afcd17', locale), "callback", "workflows_page:{{next_page}}", 90, 1, when="has_next"),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 100),
            ],
        },
        {
            "page_key": "workflows_empty",
            "text": stock_text('stock.user.197db49e36bc', locale),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "workflow_status",
            "text": (
                stock_text('stock.user.ae8485fab277', locale)
            ),
            "buttons": [
                _button("continue", stock_text('stock.user.f34cd4f502c8', locale), "callback", "workflow_continue:{{workflow_run_id}}", 0, when="data.can_continue"),
                _button("workflows", stock_text('stock.user.2ab58f61a95e', locale), "internal", "cmd_workflows", 1),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 2),
            ],
        },
        {
            "page_key": "workflow_awaiting_user",
            "text": stock_text('stock.user.b9252a2c4025', locale),
            "buttons": [
                _button(
                    "workflow_cancel",
                    stock_text('stock.user.fdcbff2c6b07', locale),
                    "interaction",
                    "workflow.cancel",
                    0,
                )
            ],
        },
        {
            "page_key": "workflow_conflict",
            "text": (
                stock_text('stock.user.ce0776135391', locale)
            ),
            "buttons": [_button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 0)],
        },
        {
            "page_key": "workflow_configuration_changed",
            "text": (
                stock_text('stock.user.7d40f95db584', locale)
            ),
            "buttons": [
                _button("order", stock_text('stock.user.2d568b0b1338', locale), "callback", "order_detail:{{public_order_id}}", 0, when="needs_admin_resolution"),
                _button("support", stock_text('stock.user.db6d648c03f7', locale), "callback", "order_support:{{public_order_id}}", 1, when="needs_admin_resolution"),
                _button("workflows", stock_text('stock.user.2ab58f61a95e', locale), "internal", "cmd_workflows", 0, unless="needs_admin_resolution"),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 2),
            ],
        },
        {
            "page_key": "workflow_unavailable",
            "text": stock_text('stock.user.62e36eabc499', locale),
            "buttons": [
                _button("workflows", stock_text('stock.user.2ab58f61a95e', locale), "internal", "cmd_workflows", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
        {
            "page_key": "workflow_canceled",
            "text": stock_text('stock.user.0b9180b0b935', locale),
            "buttons": [
                _button("workflows", stock_text('stock.user.2ab58f61a95e', locale), "internal", "cmd_workflows", 0),
                _button("home", stock_text('stock.user.9113e1f07642', locale), "internal", "cmd_start", 1),
            ],
        },
    )

    STOCK_PAGES += (
        {"page_key": "cart", "text": stock_text('stock.user.76598470a7c9', locale),
         "buttons": [
             _button("checkout", stock_text('stock.user.3b853f94a6cb', locale), "callback", "{{checkout}}", 0, when="can_checkout", color="primary"),
             _button("order", stock_text('shop.open_order', locale), "callback", "order_continue:{{previous_order}}", 0, when="previous_order", color="primary"),
             _button("edit", stock_text('shop.edit_cart_item', locale), "callback", "cart_item:{{item.id}}", 10, repeat="items"),
             _button("previous", stock_text('stock.user.1a9fb1f3cf8e', locale), "callback", "cart_page:{{previous_page}}", 80, when="has_previous"),
             _button("next", stock_text('stock.user.dc9450d2c273', locale), "callback", "cart_page:{{next_page}}", 81, when="has_next"),
             _button("catalog", stock_text('shop.continue_shopping', locale), "internal", "cmd_catalog", 90),
             _button("orders", stock_text('stock.user.13fac71919ff', locale), "internal", "cmd_orders", 91),
             _button("clear", stock_text("stock.user.8986af2ea000", locale), "callback", "cart_clear_prompt", 99, when="can_clear")]},
        {"page_key": "cart_item", "text": stock_text("shop.cart_item", locale),
         "buttons": [
             _button("minus", "−1", "callback", "{{decrease}}", 0, when="can_decrease"),
             _button("plus", "+1", "callback", "{{increase}}", 0, 1, when="can_increase"),
             _button("remove", stock_text("shop.remove_item", locale), "callback", "{{remove}}", 1),
             _button("back", stock_text("shop.back_cart", locale), "callback", "cart_page:{{page}}", 2)]},
        {"page_key": "cart_confirm_clear", "text": stock_text("shop.clear_cart_question", locale),
         "buttons": [
             _button("back", stock_text("shop.keep_items", locale), "internal", "cmd_cart", 0),
             _button("clear", stock_text("stock.user.8986af2ea000", locale), "callback", "{{clear}}", 1, color="danger")]},
        {"page_key": "cart_changed", "text": stock_text('stock.user.5e9a1366c727', locale), "buttons": []},
    )

    from .stock_pages_access import apply_access_metadata

    # Notification delivery does not introduce a new recipient permission check.
    STOCK_PAGES += (
        {"page_key": "account_link_confirm", "text": (
            stock_text('stock.user.c7e73496514b', locale)),
         "buttons": [_button("confirm", stock_text('stock.user.20b9ad09dad8', locale), "callback", "account_link:confirm:{{token}}", 0),
                     _button("cancel", stock_text('stock.user.7c47f7292ba4', locale), "callback", "account_link:cancel:{{token}}", 1)]},
        {"page_key": "account_link_confirmed", "text": stock_text('stock.user.93dc725c7126', locale), "buttons": []},
        {"page_key": "account_link_cancelled", "text": stock_text('stock.user.077010c51477', locale), "buttons": []},
        {"page_key": "account_link_invalid", "text": stock_text('stock.user.e68929790f43', locale), "buttons": []},
    )


    STOCK_PAGES = apply_access_metadata(STOCK_PAGES, {
        "admin_support_compose": {"permissions": "core.support.manage"},
    })

    return tuple(STOCK_PAGES)


STOCK_PAGES = build_pages("ru")
