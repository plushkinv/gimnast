import { t } from '@gimnast/project-i18n';
/** Synthetic private commerce data; never derived from installation accounts. */
import type { components } from './api.generated';
type Models = components['schemas'];
const offer: Models['OfferSnapshot'] = {
    id: 900000001, product_id: 900000001, group_id: 900000001, key: 'preview_service',
    name: t("app.50992df66b93"), description: t("app.ec538965fa9f"),
    price_minor: 150000, currency: 'RUB', purchase_limit: null, quantity_mode: 'workflow', requires_form: true, stock_enabled: true, available_quantity: 7,
};
const order: Models['OrderSnapshot'] = {
    public_order_id: 'ord_preview', user_id: 1, quote_version: 1, version: 1, stock_status: 'not_required', stock_expires_at: null,
    items: [{ workflow_run_id: null, id: 1, position: 0, group_id: offer.group_id, product_id: offer.product_id, offer_id: offer.id,
            group_name: t("app.d190b24bce7f"), product_name: t("app.d6f31e4be09f"), offer_name: offer.name, description: offer.description,
            quantity: 2, quantity_mode: 'workflow', unit_amount_minor: offer.price_minor, original_amount_minor: 300000,
            promo_allowed: true, discount_amount_minor: 30000, payable_amount_minor: 270000, requires_form: true,
            form_session_id: 'preview_form', form_status: 'active', fulfillment_status: 'not_started', stock_required: true }],
    original_amount_minor: 300000, discount_percent: 10, discount_amount_minor: 30000, payable_amount_minor: 270000,
    currency: 'RUB', promo_code: 'PREVIEW', checkout_status: 'awaiting_form', payment_status: 'pending',
    fulfillment_status: 'not_started', fulfilled_item_count: 0, partially_fulfilled: false,
    payment_attempt_count: 0, latest_payment_attempt: 0, created_at: '2026-01-01 12:00:00', updated_at: '2026-01-01 12:00:00',
    expires_at: '2026-01-02 12:00:00', checkout_completed_at: null,
};
const form: Models['FormSnapshot'] = {
    form_session_id: 'preview_form', order_item_id: 1, title: t("app.026cf1bb11aa"), status: 'active', version: 1,
    fields: [{ key: 'details', label: t("app.799eb8ad389f"), field_type: 'textarea', required: true, options: [], allowed_media_types: [], help_text: '' }],
    answers: [{ field_key: 'details', value: t("app.c9eba0db0528") }], expires_at: '2026-01-02 12:00:00',
};
export const commercePreview: Record<string, unknown> = {
    '/api/v1/admin/inventory/access': { can_view: true, can_manage: true, can_view_orders: true, can_allocate: true },
    '/api/v1/admin/inventory/offers': { items: [{ offer, archived: false, stock: { offer_id: offer.id, enabled: true, on_hand: 9, reserved: 2, available: 7, version: 1 } }], total: 1 },
    '/api/v1/admin/inventory/policy': { reservation_seconds: 1800 },
    '/api/v1/admin/inventory/offers/900000001/history': { items: [], total: 0 },
    '/api/v1/cart': { version: 1, items: [{ id: 1, offer_id: offer.id, quantity: 2, version: 1, offer }],
        checkout_public_order_id: order.public_order_id, checkout_status: order.checkout_status } satisfies Models['CartSnapshot'],
    '/api/v1/orders': { items: [order], total: 1 },
    '/api/v1/orders/ord_preview': order,
    '/api/v1/orders/ord_preview/payment-methods': { items: [], total: 0 },
    '/api/v1/orders/ord_preview/payments': { items: [], total: 0 },
    '/api/v1/forms/preview_form': form,
};
