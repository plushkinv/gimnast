"""Editable Telegram pages for individual provider settings."""
from localization import text, catalog
from bot.services.payment_gateways.specs import PROVIDER_FIELDS


_FIELD_ICONS = {
    "api_token": "🔑", "provider_token": "🔑", "token": "🔑", "api_key": "🔑",
    "secret_key": "🔐", "secret": "🔐", "signing_key": "🔐", "password": "🔐",
    "client_secret": "🔐", "server_key": "🔐", "shop_id": "🏪", "merchant_id": "🏪",
    "client_id": "🆔", "profile_id": "🆔", "currency": "💱", "receipt": "🧾",
    "method": "💳", "item_id": "🔗", "email": "✉️", "environment": "⚙️", "region": "🌍",
}


def build_payment_pages(locale, page, button, back):
    def phrase(key):
        return text(key, locale, namespace="payment_setup")

    manager = {"permissions": "core.payments.manage"}
    values = catalog("ru", "payment_setup")
    result = [
        page("admin_pay_visibility", phrase("visible"),
             button("provider", phrase("visibility_button"), "pay_visible:{{item.id}}:{{item.next}}", 0, repeat="items"), back("admin_payment_providers")),
        page("admin_pay_rates", phrase("rate_list"),
             button("currency", "💱 {{item.label}}", "pay_rate:{{item.currency}}", 0, repeat="items"), back("admin_payment_providers")),
        page("admin_pay_rate_input", "{{#invalid}}" + phrase("invalid") + "{{/invalid}}" + phrase("rate_prompt"), back("pay_rates")),
        page("admin_pay_private", phrase("private")),
        page("admin_pay_rate_saved", text("payment.rate_saved", locale), back("pay_rates")),
    ]
    for provider, fields in PROVIDER_FIELDS.items():
        parent = "admin_payment_provider:" + provider
        field_buttons = []
        for index, field in enumerate(fields):
            label = f"{_FIELD_ICONS[field]} {phrase(field)}"
            field_buttons.append(button(field, label + " · {{" + field + "}}", f"pay_field:{provider}:{field}",
                                        1 + index // 2, index % 2, access_policy=manager))
            key = f"prompt.{provider}.{field}"
            prompt = phrase(key if key in values else "input")
            result.append(page(f"admin_pay_field_{provider}_{field}",
                "{{#invalid}}" + phrase("invalid") + "{{/invalid}}" + prompt,
                button("choice", _FIELD_ICONS[field] + " {{item.label}}", "pay_choice:{{item.token}}", 0, repeat="choices", columns=2), back(parent)))
        status = "{{#enabled}}" + phrase("status_on") + "{{/enabled}}{{^enabled}}" + phrase("status_off") + "{{/enabled}}"
        result.append(page("admin_payment_setup_" + provider, phrase("help." + provider) + "\n\n" + status,
            button("enable", phrase("enabled"), f"pay_enable:{provider}:1", 0, unless="enabled", access_policy=manager),
            button("disable", phrase("disable"), f"pay_enable:{provider}:0", 0, when="enabled", access_policy=manager),
            *field_buttons, back("admin_payment_providers")))
    return tuple(result)
