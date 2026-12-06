"""Field contracts for human-edited Telegram drafts."""

from database.db_marketing import AUDIENCE_FILTER_FIELDS


FORM = "title audience description completion_text completion_page_key notify_admins"
WORKFLOW = "title audience description trigger_type trigger_config"
PROMO = "discount_percent scope_type scope_id global_limit starts_at expires_at is_active"
SCHEMAS = {
    "promo_create": "code " + PROMO, "promo_edit": PROMO,
    "coupon_issue": "recipient_telegram_ids code discount_percent lifetime_seconds scope_type scope_id",
    "coupon_auto": "enabled discount_percent lifetime_seconds", "audience": "filters",
    "lapsed": "enabled campaign_key scope_key group_id delay_seconds discount_percent coupon_lifetime_seconds",
    "referrals": "program_enabled levels",
    "stock": "enabled on_hand reason",
    "catalog_group": "name description media_type media_file_id sort_order visible active",
    "catalog_product": "name group_id short_description full_description media_type media_file_id sort_order visible active metadata",
    "catalog_offer": "name description price currency purchase_limit quantity_mode pre_payment_form_revision_id fulfillment_workflow_revision_id access_config sort_order visible active",
    "form_create": "form_key " + FORM, "form_revision": FORM,
    "form_field": "field_key field_type label position is_required help_text error_text options min_length max_length min_value max_value allowed_media_types validation_pattern allow_back allow_cancel",
    "workflow_create": "workflow_key " + WORKFLOW, "workflow_revision": WORKFLOW,
    "workflow_step": "step_key position action_type action_config condition next_step_key false_step_key failure_step_key max_attempts",
    "fulfillment": "template_key workflow_key title offer_id configuration",
    "schedule_create": "schedule_key schedule_type schedule_config timezone misfire_policy target_type target_config status",
    "schedule_edit": "schedule_type schedule_config timezone misfire_policy target_type target_config status",
}
EDITOR_PAGES = {
    "promo_create": "admin_promo_create",
    "promo_edit": "admin_promo_edit",
    "coupon_issue": "admin_coupon_issue",
    "coupon_auto": "admin_coupon_auto",
    "audience": "broadcast_edit_audience",
    "lapsed": "admin_lapsed_edit",
    "referrals": "admin_referrals_edit",
    "stock": "admin_stock_edit",
    "catalog_group": "admin_catalog_editor",
    "catalog_product": "admin_catalog_editor",
    "catalog_offer": "admin_catalog_editor",
    "form_create": "admin_form_create",
    "form_revision": "admin_form_revision_edit",
    "form_field": "admin_form_field_edit",
    "workflow_create": "admin_workflow_create",
    "workflow_revision": "admin_workflow_revision_edit",
    "workflow_step": "admin_workflow_step_edit",
    "fulfillment": "admin_fulfillment_template_create",
    "schedule_create": "admin_schedule_create",
    "schedule_edit": "admin_schedule_edit",
}
NESTED = {
    "levels": "level is_enabled reward_type coefficient_bps fixed_amount_minor coupon_discount_percent coupon_lifetime_seconds access_scope_key access_duration_seconds access_uses extension_policy_key notify_recipient configuration",
    "options": "value label", "schedule_config": "run_at delay_seconds every_seconds start_at expression",
    "target_config": "workflow_key event_type job_type payload actor chat subject context correlation_id",
    "trigger_config": "event_type event_types form_key schedule_key job_type status",
    "action_config": "page_key route_key form_key status action_key extension_id event_type scope_key access_kind duration_seconds remaining_uses feature_key resource_key amount limit quota_key grant_id input_key input_kind payload timeout_seconds job_type workflow_key delay_seconds delivery",
    "configuration": "delivery_action delivery_config scope_key duration_seconds form_key page_key",
}
BOOL = set("enabled is_enabled program_enabled is_required is_active active visible notify_admins notify_recipient allow_back allow_cancel".split())
INTEGER = set("pre_payment_form_revision_id fulfillment_workflow_revision_id max_attempts on_hand discount_percent scope_id global_limit group_id product_id offer_id form_id position sort_order purchase_limit min_length max_length level coefficient_bps fixed_amount_minor coupon_discount_percent coupon_lifetime_seconds lifetime_seconds access_duration_seconds access_uses duration_seconds remaining_uses delay_seconds every_seconds timeout_seconds grant_id user_id".split())
OBJECT = set("params condition access_config metadata configuration action_config trigger_config schedule_config target_config delivery_config payload actor chat subject context".split())
ARRAY = {"filters", "options", "levels"}
SEQUENCES = {"recipient_telegram_ids": "integers", "event_types": "strings", "allowed_media_types": "strings"}
CHOICES = {
    "audience": ("user", "admin", "both"), "scope_type": ("global", "group", "product", "offer"),
    "schedule_type": ("once", "delay", "interval", "cron"), "misfire_policy": ("coalesce", "catch_up"),
    "target_type": ("workflow", "event", "job"), "media_type": ("photo", "video", "animation", "document"),
    "quantity_mode": ("single", "workflow", "access_duration", "access_capacity"),
    "validation_pattern": ("email", "phone", "username", "slug", "digits"),
    "template_key": ("digital_delivery", "service_request", "access_grant"),
    "reward_type": ("balance_percent", "balance_fixed", "coupon", "access_duration", "access_uses", "extension"),
    "delivery_action": ("show_page", "send_generated_file"),
}


def choices(field, mode):
    if field == "type":
        return sorted(AUDIENCE_FILTER_FIELDS)
    if field == "field_type":
        from bot.services.form_definitions import FORM_FIELD_TYPES
        return sorted(FORM_FIELD_TYPES)
    if field == "action_type":
        from bot.services.workflow_actions import WORKFLOW_ACTION_TYPES
        return WORKFLOW_ACTION_TYPES
    if field == "trigger_type":
        from bot.services.workflow_definitions import WORKFLOW_TRIGGER_TYPES
        return sorted(WORKFLOW_TRIGGER_TYPES)
    if field == "status" and mode.startswith("schedule"):
        return ("active", "paused")
    return CHOICES.get(field, ())


def field_kind(field, mode, current=None):
    if choices(field, mode):
        return "choice"
    if field in BOOL or isinstance(current, bool):
        return "bool"
    if field in INTEGER or isinstance(current, int):
        return "int"
    if field in SEQUENCES:
        return SEQUENCES[field]
    if field in ARRAY or isinstance(current, list):
        return "list"
    if field in OBJECT or isinstance(current, dict):
        return "object"
    return "text"
