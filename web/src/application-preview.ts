import { t } from '@gimnast/project-i18n';
import { getLanguage } from './localization';
/** Synthetic application examples. No private installation records enter preview. */
import type { components } from './api.generated';
import { commercePreview } from './commerce-preview';
type Models = components['schemas'];
const time = '2026-01-01 12:00:00';
const form = { ...(commercePreview['/api/v1/forms/preview_form'] as Models['FormSnapshot']), order_item_id: null, expires_at: '2050-01-01 00:00:00' } satisfies Models['FormSnapshot'];
const session = { form_session_id: 'preview_form', form_id: 1, form_key: 'request', actor_user_id: 1, status: 'active', version: 1, created_at: time, expires_at: '2050-01-01 00:00:00' } satisfies Models['FormSessionEntry'];
const workflow = { run_id: 'preview_run', workflow_key: 'request', title: t("app.8dcde16298cf"), status: 'awaiting_user', version: 1, current_step_key: 'answer', created_at: time, updated_at: time, last_error_code: null, input: { kind: 'text', step_key: 'answer', step_version: 1 }, form_session_id: null, steps: [{ step_key: 'answer', action_type: 'await_user', status: 'awaiting_user', version: 1, attempts: 1, last_error_code: null }], telegram_delivery_required: false, files: [] } satisfies Models['WorkflowRun'];
const account = { id: 1, username: 'preview', first_name: t("app.25f4b213274e"), last_name: null, locale: getLanguage(), timezone: 'Europe/Moscow', is_banned: false, created_at: time, roles: ['owner'] } satisfies Models['AccountAdmin'];
const thread = { id: 1, user_id: 1, public_order_id: null, assigned_admin_id: null, status: 'open', created_at: time, updated_at: time, last_message_at: time } satisfies Models['SupportThread'];
const quota = { quota_id: 'preview_quota', user_id: 1, feature_key: 'consultations', resource_type: 'user', resource_key: '', quota_limit: 5, used: 1, remaining: 4, period: 'month', reset_at: '2026-02-01 00:00:00', expires_at: null, state: 'active' } satisfies Models['QuotaSnapshot'];
const grant = { grant_id: 'preview_access', user_id: 1, scope_key: 'consultations', state: 'active', starts_at: time, expires_at: null, remaining_uses: null, is_effective: true, source_order_id: null } satisfies Models['AccessSnapshot'];
const page = <T,>(...items: T[]) => ({ items, total: items.length });
const permissions = ['resources.view', 'resources.manage', 'users.view', 'users.manage', 'roles.view', 'roles.manage', 'catalog.view', 'catalog.manage', 'orders.view', 'orders.manage', 'payments.view', 'payments.manage', 'forms.view', 'forms.manage', 'workflows.view', 'workflows.manage', 'access.view', 'access.manage', 'marketing.manage', 'marketing.broadcast', 'promotions.manage', 'support.manage', 'jobs.view', 'jobs.manage', 'events.view', 'events.manage'].map(value => 'core.' + value);
export const applicationPreview: Record<string, unknown> = {
    '/api/v1/account': account,
    '/api/v1/account/capabilities': { permissions },
    '/api/v1/forms': page({ id: 1, form_key: 'request', title: t("app.f20e4e4f476d"), status: 'active', active_revision_id: 1 } satisfies Models['FormListEntry']),
    '/api/v1/forms/preview_form': form,
    '/api/v1/form-sessions': page(session),
    '/api/v1/workflows': page({ id: 1, workflow_key: 'request', title: t("app.8dcde16298cf"), status: 'active', active_revision_id: 1 } satisfies Models['WorkflowListEntry']),
    '/api/v1/workflow-runs': page(workflow), '/api/v1/workflow-runs/preview_run': workflow,
    '/api/v1/accesses': page(grant), '/api/v1/quotas': page(quota), '/api/v1/quotas/preview_quota/history': page(),
    '/api/v1/coupons': page({ delivery_id: 'preview_coupon', recipient_user_id: 1, code: 'EXAMPLE', source_type: 'manual', discount_percent: 10, status: 'available', created_at: time, expires_at: null } satisfies Models['CouponSnapshot']),
    '/api/v1/referrals': { referral_code: 'EXAMPLE', direct_referrals: 2, rewards: [] } satisfies Models['ReferralOverview'],
    '/api/v1/referrals/rewards': page(), '/api/v1/balance': page({ currency: 'RUB', balance_minor: 50000, operation_count: 1, updated_at: time } satisfies Models['BalanceSnapshot']),
    '/api/v1/balance/history': page(), '/api/v1/payments': page(),
    '/api/v1/support': page(thread), '/api/v1/support/1/messages': page({ id: 1, thread_id: 1, sender_type: 'user', sender_user_id: 1, text_html: t("app.8766741625d2"), created_at: time, files: [] } satisfies Models['SupportMessage']),
    '/api/v1/admin/resources': page(),
    '/api/v1/admin/support': page(thread), '/api/v1/admin/accounts': page(account),
    '/api/v1/admin/roles': page({ role_key: 'owner', display_name: t("app.e26fad285382"), description: t("app.0c52ae61c69c"), is_system: true, permission_keys: permissions } satisfies Models['RoleSnapshot']),
    '/api/v1/admin/forms': page({ id: 1, form_key: 'request', title: t("app.f20e4e4f476d"), status: 'active', active_revision_id: 1 }),
    '/api/v1/admin/forms/1': { id: 1, form_key: 'request', status: 'active', active_revision_id: 1, revisions: [{ id: 1, form_id: 1, revision_number: 1, status: 'published', title: t("app.f20e4e4f476d"), audience: 'user', fields: [{ id: 1, field_key: 'details', field_type: 'textarea', label: t("app.799eb8ad389f"), is_required: true, position: 0 }] }] } satisfies Models['FormDefinition'],
    '/api/v1/admin/form-sessions': page(session), '/api/v1/admin/form-sessions/preview_form': form,
    '/api/v1/admin/workflows': page({ id: 1, workflow_key: 'request', title: t("app.8dcde16298cf"), status: 'active', active_revision_id: 1 }),
    '/api/v1/admin/workflows/1': { id: 1, workflow_key: 'request', status: 'active', active_revision_id: 1, revisions: [{ id: 1, workflow_id: 1, revision_number: 1, status: 'published', title: t("app.8dcde16298cf"), steps: [{ id: 1, step_key: 'answer', position: 0, action_type: 'await_user', action_config: { input_key: 'answer', input_kind: 'text' } }] }] } satisfies Models['WorkflowDefinition'],
    '/api/v1/admin/workflow-runs': page(workflow), '/api/v1/admin/workflow-runs/preview_run': workflow,
    '/api/v1/admin/accesses': page(grant), '/api/v1/admin/quotas': page(quota), '/api/v1/admin/quotas/preview_quota/history': page(),
    '/api/v1/admin/catalog/settings': { enabled: true }, '/api/v1/admin/catalog/groups': page(), '/api/v1/admin/catalog/products': page(), '/api/v1/admin/catalog/offers': page(),
    '/api/v1/admin/orders': commercePreview['/api/v1/orders'], '/api/v1/admin/orders/ord_preview': commercePreview['/api/v1/orders/ord_preview'],
    '/api/v1/admin/orders/ord_preview/forms': page(session), '/api/v1/admin/orders/ord_preview/payments': page(),
    '/api/v1/admin/payments': page(), '/api/v1/admin/payments/providers': page(), '/api/v1/admin/promos': page(), '/api/v1/admin/coupons': page(),
    '/api/v1/admin/referrals': { enabled: false, levels: [1, 2, 3].map(level => ({ level, is_enabled: false, reward_type: 'balance_percent' as const, coefficient_bps: 500 })) } satisfies Models['ReferralProgram'],
    '/api/v1/admin/coupons/automatic': { enabled: false, discount_percent: 10, lifetime_seconds: 604800 } satisfies Models['AutomaticCoupons'],
    '/api/v1/admin/marketing/lapsed-campaign': { campaign: { enabled: false, campaign_key: 'example' }, deliveries: [], occurrences: [], pending: 0 } satisfies Models['CampaignStats'],
    '/api/v1/admin/broadcast': { stage_exists: false, stage_expired: false, generation: null, stage_revision: 0, config_revision: 1, config_conflict: false, dirty_fields: [], material: { kind: 'none' }, audience: { filters: [{ type: 'all_available' }] }, recipient_count: 0, ready_to_launch: false, has_validation_error: false, in_progress: false, style_rewrite_required: false, style: { schema_version: 1, tone: 'friendly_professional', address: 'polite_you', emoji_level: 'medium', length: 'compact', headline: 'emoji_bold', paragraphs: 'short', cta: 'direct_calm', use_lists: true, custom_instructions: '' } } satisfies Models['BroadcastState'],
    '/api/v1/admin/jobs': page(), '/api/v1/admin/jobs/overview': { counts: {}, stuck: 0, registered_types: [] } satisfies Models['JobOverview'],
    '/api/v1/admin/schedules': page(), '/api/v1/admin/events': page(),
};
