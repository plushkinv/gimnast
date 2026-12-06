"""Seed-only access declarations shared by stock navigation controls.

The renderer reads persisted metadata; it never imports this callback catalog.
Callbacks remain subject to the handler and application authorization checks.
"""

from copy import deepcopy


ADMIN = {"permissions": "core.admin.access"}
MARKETING = {"any_permissions": ["core.marketing.broadcast", "core.marketing.manage", "core.promotions.manage"]}
SCENARIOS = {"any_permissions": ["core.forms.view", "core.workflows.view", "core.events.view", "core.jobs.view"]}
SETTINGS = {"any_permissions": ["core.admin.access", "core.extensions.manage", "core.system.manage", "core.updates.manage", "core.customization.manage", "core.system.view"]}
PROMOTIONS = {"any_permissions": ["core.payments.view", "core.promotions.manage"]}


def permission_groups(groups):
    """Expand explicit groups without interpreting page names or runtime data."""
    return {key: deepcopy(policy) for policy, keys in groups for key in keys.split()}


_CALLBACK_POLICIES = permission_groups((
    ({"permissions": ["core.admin.access", "core.customization.manage"]}, "admin_web_project admin_web_blank admin_web_enable admin_web_disable admin_bot_setup_telegram"),
    (ADMIN, "admin_panel admin_bot_templates admin_author_support admin_yadreno admin_yadreno_build_status admin_yadreno_set_key admin_yadreno_new_chat admin_yadreno_cancel admin_yadreno_nudge"),
    ({"permissions": ["core.payments.manage", "core.roles.assign_owner"]}, "pay_visibility pay_visible pay_rates pay_rate"),
    ({"permissions": "core.payments.manage"}, "pay_field pay_choice pay_enable"),
    ({"permissions": ["core.system.manage", "core.roles.assign_owner"]}, "admin_backups admin_backup_create admin_backup_preview admin_backup_confirm"),
    (MARKETING, "admin_marketing"),
    (SCENARIOS, "admin_scenarios"),
    (SETTINGS, "admin_bot_settings"),
    (PROMOTIONS, "admin_promos admin_promo"),
    ({"permissions": "core.catalog.view"}, "admin_catalog admin_catalog_list admin_catalog_group admin_catalog_product admin_catalog_offer admin_catalog_preview"),
    ({"permissions": "core.catalog.manage"}, "admin_catalog_wizard admin_catalog_enabled admin_catalog_group_quick admin_catalog_choose_group admin_catalog_quick_product admin_catalog_product_edit admin_catalog_group_edit admin_catalog_offer_add admin_catalog_offer_edit admin_catalog_restore admin_catalog_archive_confirm admin_catalog_archive admin_catalog_wizard_complete"),
    ({"permissions": "core.orders.view"}, "admin_orders admin_order admin_order_filters admin_order_filter_prompt admin_order_filter_invalid admin_order_history admin_order_snapshot"),
    ({"permissions": "core.orders.manage"}, "admin_order_cancel shop_finish"),
    ({"permissions": "core.payments.view"}, "admin_payments admin_payment_list admin_payment admin_payment_providers admin_payment_provider"),
    ({"permissions": "core.payments.manage"}, "admin_payment_recovery"),
    ({"permissions": "core.promotions.manage"}, "admin_promo_create admin_promo_edit admin_promo_archive"),
    ({"permissions": "core.access.view"}, "admin_access admin_access_grants admin_access_grant admin_access_quotas admin_access_quota"),
    ({"permissions": "core.access.manage"}, "admin_access_revoke_confirm admin_access_revoke admin_quota_compensate_confirm admin_quota_compensate"),
    ({"permissions": "core.forms.view"}, "admin_forms admin_form admin_form_revisions admin_form_submissions admin_form_submission admin_form_start"),
    ({"permissions": "core.forms.manage"}, "admin_form_create admin_form_revision_edit admin_form_fields admin_form_field_edit admin_form_field_delete admin_form_field_add admin_form_publish admin_form_clone admin_form_status"),
    ({"permissions": "core.workflows.view"}, "admin_workflows admin_workflow admin_workflow_steps admin_workflow_runs admin_workflow_run_detail admin_workflow_step admin_workflow_history admin_workflow_revisions"),
    ({"permissions": ["core.workflows.view", "core.jobs.view"]}, "admin_workflow_jobs"),
    ({"permissions": "core.workflows.manage"}, "admin_workflow_create admin_fulfillment_template_create admin_workflow_revision_edit admin_workflow_step_edit admin_workflow_step_delete admin_workflow_step_add admin_workflow_publish admin_workflow_clone admin_workflow_status admin_workflow_run admin_workflow_run_cancel wf_resume admin_workflow_run_retry"),
    ({"permissions": "core.events.view"}, "admin_events admin_event"),
    ({"permissions": "core.events.manage"}, "admin_event_retry"),
    ({"permissions": "core.jobs.view"}, "admin_jobs admin_schedules admin_schedule admin_schedule_history admin_occurrence admin_background_jobs admin_job admin_job_attempts admin_worker_status"),
    ({"permissions": "core.jobs.manage"}, "admin_schedule_create admin_schedule_edit admin_schedule_run admin_schedule_status admin_occurrence_retry admin_job_cancel admin_job_retry"),
    ({"permissions": "core.marketing.manage"}, "admin_coupons admin_coupon admin_coupon_auto admin_coupon_issue admin_lapsed_access admin_lapsed_edit admin_lapsed_run admin_referrals admin_referrals_edit admin_referral_rewards"),
    ({"permissions": "core.marketing.broadcast"}, "admin_broadcast broadcast_edit_audience broadcast_edit_message broadcast_poll_mode broadcast_preview broadcast_start broadcast_confirm broadcast_empty_audience broadcast_stop broadcast_poll_close broadcast_exit broadcast_editor_preview broadcast_editor_save broadcast_editor_launch broadcast_editor_exit broadcast_editor_exit_continue broadcast_editor_exit_discard broadcast_editor_exit_save"),
    ({"permissions": "core.users.view"}, "admin_users admin_users_filter admin_account_view admin_user_search"),
    ({"permissions": "core.users.manage"}, "admin_account_ban_confirm admin_account_ban_apply"),
    ({"permissions": "core.roles.view"}, "admin_account_roles"),
    ({"permissions": ["core.users.view", "core.resources.view"]}, "admin_account_resources"),
    ({"permissions": "core.resources.view"}, "admin_resources admin_resource_view"),
    ({"permissions": "core.resources.manage"}, "admin_resource_add admin_resource_verify admin_resource_archive"),
    ({"permissions": "core.support.manage"}, "admin_support_account admin_support_reply"),
    ({"permissions": "core.customization.manage"}, "admin_edit_texts admin_custom_reset_confirm admin_custom_reset_cancel msg_editor_show_help msg_editor_back_to_preview msg_editor_delete_media edit_link edit_link_url edit_link_name toggle_link_hidden edit_page"),
    ({"permissions": "core.system.view"}, "admin_logs_menu admin_download_log_full admin_download_log_errors"),
    ({"permissions": "core.system.manage"}, "admin_stop_bot admin_stop_bot_confirm admin_clear_logs_confirm admin_clear_logs_do"),
    ({"permissions": ["core.system.view", "core.admin.access"]}, "admin_send_log_to_yadreno"),
    ({"permissions": "core.updates.manage"}, "admin_update_bot admin_update_bot_confirm admin_update_rollback admin_rb_pick admin_rb_go admin_rb_files admin_force_overwrite admin_force_overwrite_confirm"),
    ({"permissions": "core.extensions.manage"}, "admin_extensions_diagnostics admin_extensions_set admin_ext_section admin_ext_action admin_ext_collection admin_ext_collection_item admin_ext_collection_search admin_ext_form admin_ext_form_value admin_ext_form_skip admin_ext_form_submit admin_ext_settings admin_ext_set admin_ext_edit admin_ext_clear"),
    ({"permissions": ["core.admin.access", "core.customization.manage", "core.roles.assign_owner"]}, "admin_yadreno_core_toggle admin_yadreno_core_enable_confirm"),
))

# These fields previously duplicated only a permission check. Object state and
# selected-landing availability (can_admin) remain independent template inputs.
_PERMISSION_CONDITIONS = frozenset({
    "can_manage", "can_broadcast", "can_view_promos", "can_manage_marketing",
    "can_view_forms", "can_view_workflows", "can_view_events", "can_view_jobs",
    "can_view_catalog", "can_view_orders", "can_view_payments", "can_view_access",
    "can_view_users", "can_view_resources", "can_open_scenarios", "can_open_marketing",
    "can_open_settings", "can_manage_extensions",
    "can_customize", "can_view_system", "can_manage_system", "can_send_to_yadreno",
    "can_clear", "can_manage_user", "can_view_roles", "can_manage_catalog",
})


def apply_access_metadata(pages, page_policies, *, button_policies=None):
    """Materialize declarations into the same records written by the DB seeder."""
    overrides = button_policies or {}
    result = []
    for source in pages:
        page = deepcopy(source)
        key = page["page_key"]
        page["access_policy"] = deepcopy(page_policies.get(key, {}))
        for button in page.get("buttons", []):
            override = overrides.get((key, button.get("id")))
            policy = override
            if policy is None and button.get("action_type") == "callback":
                callback = str(button.get("action_value") or "").split(":", 1)[0]
                policy = _CALLBACK_POLICIES.get(callback)
            if policy is not None:
                button["access_policy"] = deepcopy(policy)
                if button.get("when") in _PERMISSION_CONDITIONS:
                    button.pop("when")
                if key == "admin_bot_settings" and button.get("id") == "updates":
                    button.pop("when", None)
        result.append(page)
    return tuple(result)
