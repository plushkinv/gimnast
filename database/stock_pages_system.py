"""Shared page structure, materialized from stock language catalogs."""
from __future__ import annotations

from localization import text as stock_text


def build_pages(locale: str):
    """Database-backed stock presentation for system and identity administration."""

    from typing import Any


    def _button(button_id: str, label: str, value: str, row: int, col: int = 0, **fields: Any) -> dict[str, Any]:
        return {
            "id": button_id, "label": label, "action_type": "callback", "action_value": value,
            "row": row, "col": col, "is_hidden": False, **fields,
        }


    _EXTENSION_SETTING_DISPLAY = (
        stock_text('stock.system.c4971a9b88c1', locale)
    )

    _SCHEDULING_FAILURE_TEXT = (
        stock_text('stock.system.4b9b9c3f6f1d', locale)
    )


    STOCK_PAGES: tuple[dict[str, Any], ...] = (
        {
            'page_key': 'admin_web_project',
            'access_policy': {'permissions': ['core.admin.access', 'core.customization.manage']},
            'text': (stock_text('stock.system.a186242332a1', locale)),
            'buttons': [
                _button('blank', stock_text('stock.system.1d6f1378955f', locale), 'admin_web_blank', 0, when='can_create'),
                _button('enable', stock_text('stock.system.a277d7733cff', locale), 'admin_web_enable', 1, when='can_enable'),
                _button('disable', stock_text('stock.system.5a90598cb230', locale), 'admin_web_disable', 1, when='can_disable'),
                _button('editor', stock_text('stock.system.da332bf70cc5', locale), '/__gimnast__/', 2, action_type='web_app'),
                _button('back', stock_text('stock.system.6fe08017d007', locale), 'admin_panel', 3),
            ],
        },
        {
            'page_key': 'admin_web_project_error',
            'access_policy': {'permissions': ['core.admin.access', 'core.customization.manage']},
            'text': stock_text('stock.system.e6b1e3d3f05a', locale),
            'buttons': [_button('back', stock_text('stock.system.d1005e64bfaf', locale), 'admin_web_project', 0)],
        },
        {
            "page_key": "admin_bot_templates",
            "text": stock_text('stock.system.2d1e17498c02', locale),
            "buttons": [
                _button("template", "{{item.title}}", "admin_bot_template:{{item.id}}", 0, repeat="items"),
                _button("telegram_only", stock_text('stock.system.1c91893bd190', locale), "admin_bot_setup_telegram", 2, when="initial",
                        access_policy={"permissions": ["core.admin.access", "core.customization.manage"]}),
                _button("previous", "⬅️", "admin_bot_templates:{{previous}}", 1, when="has_previous"),
                _button("next", "➡️", "admin_bot_templates:{{next}}", 1, 1, when="has_next"),
                _button("admin", stock_text('stock.system.40680e5a9667', locale), "admin_panel", 3),
            ],
        },
        {
            "page_key": "admin_bot_template_review",
            "text": stock_text('stock.system.dc0519fc9f9f', locale),
            "buttons": [
                _button("apply", stock_text('stock.system.b54bf6f996e7', locale), "admin_bot_template_apply:{{nonce}}", 0, when="ready"),
                _button("extensions", stock_text('stock.system.9b315505d90f', locale), "admin_extensions_diagnostics", 1,
                        access_policy={"permissions": "core.extensions.manage"}),
                _button("back", stock_text('stock.system.2df994e31833', locale), "admin_bot_templates", 2),
            ],
        },
        {
            "page_key": "admin_bot_template_scheduled",
            "text": stock_text('stock.system.32f63e761069', locale),
            "buttons": [_button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0)],
        },
        {
            "page_key": "admin_bot_template_unavailable",
            "text": stock_text('stock.system.8b505cfe5473', locale),
            "buttons": [_button("back", stock_text('stock.system.2df994e31833', locale), "admin_bot_templates", 0)],
        },
        {
            "page_key": "admin_custom_reset_report",
            "text": (
                stock_text('stock.system.558674b9428c', locale)
            ),
            "buttons": [
                _button("apply", stock_text('stock.system.14e8d1c1d5f7', locale), "admin_custom_reset_confirm", 0, when="dry_run"),
                _button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_custom_reset_cancel", 1, when="dry_run"),
                _button("settings", stock_text('stock.system.204e5a41e480', locale), "admin_bot_settings", 0, unless="dry_run"),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, unless="dry_run"),
            ],
        },
        {
            "page_key": "admin_custom_reset_confirm",
            "text": stock_text('stock.system.e05e8d0b880b', locale),
            "buttons": [_button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_custom_reset_cancel", 0)],
        },
        {
            "page_key": "admin_custom_reset_phrase_invalid",
            "text": stock_text('stock.system.5e48d8dba705', locale),
            "buttons": [_button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_custom_reset_cancel", 0)],
        },
        {"page_key": "admin_custom_reset_busy", "text": stock_text('stock.system.eca1c3bd2d13', locale), "buttons": []},
        {"page_key": "admin_custom_reset_progress", "text": stock_text('stock.system.d79c990574a0', locale), "buttons": []},
        {"page_key": "admin_custom_reset_unavailable", "text": stock_text('stock.system.4c44172c08b9', locale), "buttons": []},
        {
            "page_key": "admin_custom_reset_cancelled", "text": stock_text('stock.system.196c35668033', locale),
            "buttons": [_button("settings", stock_text('stock.system.204e5a41e480', locale), "admin_bot_settings", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1)],
        },
        {
            "page_key": "admin_custom_reset_failed", "text": stock_text('stock.system.2df702805c2b', locale),
            "buttons": [_button("settings", stock_text('stock.system.204e5a41e480', locale), "admin_bot_settings", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1)],
        },
        {
            "page_key": "admin_stop_confirm",
            "text": stock_text('stock.system.0e517eb0ec92', locale),
            "buttons": [_button("confirm", stock_text('stock.system.fc68df09f643', locale), "admin_stop_bot_confirm", 0), _button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_bot_settings", 1)],
        },
        {"page_key": "admin_stopping", "text": stock_text('stock.system.314c4212d864', locale), "buttons": []},
        {
            "page_key": "admin_logs",
            "text": stock_text('stock.system.ff72d9f3dff7', locale),
            "buttons": [
                _button("full", stock_text('stock.system.866cd23a313f', locale), "admin_download_log_full", 0),
                _button("errors", stock_text('stock.system.26b0450738f6', locale), "admin_download_log_errors", 0, 1),
                _button("yadreno", stock_text('stock.system.f72690079b08', locale), "admin_send_log_to_yadreno", 1, when="can_send_to_yadreno"),
                _button("clear", stock_text('stock.system.ba06407f353d', locale), "admin_clear_logs_confirm", 2, when="can_clear"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_bot_settings", 3),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 3, 1),
            ],
        },
        {"page_key": "admin_log_full_document", "text": stock_text('stock.system.11be524077e0', locale), "buttons": []},
        {"page_key": "admin_log_errors_document", "text": stock_text('stock.system.185e710538a6', locale), "buttons": []},
        {
            "page_key": "admin_logs_clear_confirm",
            "text": stock_text('stock.system.1a1fff081808', locale),
            "buttons": [_button("confirm", stock_text('stock.system.b9360b2a744c', locale), "admin_clear_logs_do", 0), _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_logs_menu", 1)],
        },
        {
            "page_key": "admin_link_editor",
            "text": (
                stock_text('stock.system.9d57e8f73506', locale)
            ),
            "buttons": [
                _button("url", stock_text('stock.system.d16234906508', locale), "edit_link_url:{{link_type}}", 0),
                _button("visibility", stock_text('stock.system.4e84e66c93be', locale), "toggle_link_hidden:{{link_type}}", 1),
                _button("label", stock_text('stock.system.d90a0015d5db', locale), "edit_link_name:{{link_type}}", 2),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_edit_texts", 3),
            ],
        },
        {
            "page_key": "admin_link_url_prompt",
            "text": (
                stock_text('stock.system.ec2fdec47205', locale)
            ),
            "buttons": [_button("cancel", stock_text('stock.system.02c953a4bb24', locale), "edit_link:{{link_type}}", 0)],
        },
        {
            "page_key": "admin_link_name_prompt",
            "text": (
                stock_text('stock.system.18cba2b3f9c5', locale)
            ),
            "buttons": [_button("cancel", stock_text('stock.system.02c953a4bb24', locale), "edit_link:{{link_type}}", 0)],
        },
        {
            "page_key": "admin_link_url_invalid",
            "text": stock_text('stock.system.1a08dbfcf3b8', locale),
            "buttons": [_button("cancel", stock_text('stock.system.02c953a4bb24', locale), "{{back_callback}}", 0)],
        },
        {
            "page_key": "admin_link_name_invalid",
            "text": stock_text('stock.system.513b6fa28dfa', locale),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0, 1)],
        },
        {
            "page_key": "admin_link_url_saved", "text": stock_text('stock.system.1f5150de2d91', locale),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0, 1)],
        },
        {
            "page_key": "admin_link_name_saved", "text": stock_text('stock.system.8f0c4fcfb953', locale),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0, 1)],
        },
        {
            "page_key": "admin_page_texts",
            "text": stock_text('stock.system.6e399ba5fb37', locale),
            "buttons": [
                _button("pages", "📝 {{item.key}}", "edit_page:{{data.nonce}}:{{item.index}}", 0, repeat="pages"),
                _button("previous", "⬅️", "admin_edit_texts:{{previous_page}}", 100, when="previous_page"),
                _button("next", "➡️", "admin_edit_texts:{{next_page}}", 100, 1, when="next_page"),
                _button("news", stock_text('stock.system.6470849391cf', locale), "edit_link:news", 101),
                _button("support", stock_text('stock.system.2816e8a9f807', locale), "edit_link:support", 102),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_bot_settings", 103),
            ],
        },
        {
            "page_key": "message_editor_preview",
            "text": stock_text('stock.system.a742b6778342', locale),
            "buttons": [
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 0),
                _button("home", stock_text('stock.system.af36dffcb331', locale), "start", 0, 1),
                _button("delete_media", stock_text('stock.system.a9340ddf2ff5', locale), "msg_editor_delete_media", 1, when="can_delete_media"),
                _button("help", stock_text('stock.system.f584aa1a0987', locale), "msg_editor_show_help", 2),
            ],
        },
        {
            "page_key": "message_editor_help",
            "text": (
                stock_text('stock.system.f5b007e5be3d', locale)
            ),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "msg_editor_back_to_preview", 0)],
        },
        {
            "page_key": "system_update_available",
            "text": stock_text('stock.system.17eefbe68393', locale),
            "buttons": [_button("update", stock_text('stock.system.590439f7ddaf', locale), "admin_update_bot", 0)],
        },
        {"page_key": "system_backup_failed", "text": stock_text('stock.system.5ca2ee1e9be6', locale), "buttons": []},
        {"page_key": "system_backup_document", "text": stock_text('stock.system.99d40c6e3f1d', locale), "buttons": []},
        {"page_key": "admin_bot_bundle_scheduled", "text": stock_text('stock.system.a586c2bb1e2a', locale), "buttons": []},
        {"page_key": "admin_bot_bundle_document", "text": (
            stock_text('stock.system.173fecd7ce3a', locale)
        ), "buttons": []},
        {"page_key": "admin_bot_bundle_import_help", "text": (
            stock_text('stock.system.8bd891dac2dc', locale)
        ), "buttons": []},
        {"page_key": "admin_bot_bundle_import_review", "text": (
            stock_text('stock.system.9a23dad34ff6', locale)
        ), "buttons": [_button("apply", stock_text('stock.system.7e8356a1627b', locale), "admin_bundle_import:{{nonce}}", 0),
                       _button("cancel", stock_text('stock.system.8fbe9b75cbdf', locale), "admin_bundle_cancel", 1)]},
        {"page_key": "admin_bot_bundle_import_scheduled", "text": stock_text('stock.system.dc2629c685be', locale), "buttons": []},
        {"page_key": "admin_bot_bundle_error", "text": (
            stock_text('stock.system.d0d26558e9cc', locale)
        ), "buttons": []},
        {
            "page_key": "admin_update_status",
            "text": (
                stock_text('stock.system.37d65a54fae9', locale)
            ),
            "buttons": [
                _button("update", stock_text('stock.system.564c108a7528', locale), "admin_update_bot_confirm", 0, when="can_update"),
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 1, when="has_rollback_points"),
                _button("overwrite", stock_text('stock.system.42e3336ec85d', locale), "admin_force_overwrite", 2),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_bot_settings", 3),
            ],
        },
        {
            "page_key": "admin_update_blocked",
            "text": (
                stock_text('stock.system.98757acea3e6', locale)
            ),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_bot_settings", 1, unless="notification"),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1, unless="notification"),
                _button("dismiss", "✅ OK", "dismiss_msg", 1, when="notification"),
            ],
        },
        {
            "page_key": "admin_update_rollback_points",
            "text": (
                stock_text('stock.system.5b9bb096ff39', locale)
            ),
            "buttons": [
                _button("point", stock_text('stock.system.a5aa2e5de3a3', locale), "admin_rb_pick:{{item.snapshot_id}}", 0, repeat="points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_update_bot", 100),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 100, 1),
            ],
        },
        {
            "page_key": "admin_update_rollback_confirm",
            "text": (
                stock_text('stock.system.124f6d0df860', locale)
            ),
            "buttons": [
                _button("confirm", stock_text('stock.system.71384677c1af', locale), "admin_rb_go:{{snapshot_id}}", 0),
                _button("files", stock_text('stock.system.97e347e17f7d', locale), "admin_rb_files:{{snapshot_id}}", 1),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_update_rollback", 2),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 2, 1),
            ],
        },
        {
            "page_key": "admin_rollback_files_help",
            "text": (
                stock_text('stock.system.ddb7eb6ce001', locale)
            ),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_rb_pick:{{snapshot_id}}", 0)],
        },
        {
            "page_key": "admin_update_rollback_starting",
            "text": (
                stock_text('stock.system.cb5486e144eb', locale)
            ), "buttons": [],
        },
        {
            "page_key": "admin_update_overwrite_confirm",
            "text": (
                stock_text('stock.system.e02616976294', locale)
            ),
            "buttons": [
                _button("confirm", stock_text('stock.system.18bef7c5a2c4', locale), "admin_force_overwrite_confirm", 0),
                _button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_bot_settings", 1),
            ],
        },
        {
            "page_key": "admin_extension_section",
            "text": stock_text('stock.system.9e6fc919414c', locale),
            "buttons": [
                _button("actions", "{{item.label}}", "admin_ext_action:{{item.token}}", 0, repeat="actions"),
                _button("collections", "📋 {{item.title}}", "admin_ext_collection:{{item.token}}", 100, repeat="collections"),
                _button("forms", "➕ {{item.title}}", "admin_ext_form:{{item.token}}", 200, repeat="forms"),
                _button("back", stock_text('stock.system.272da8058af8', locale), "admin_extensions_diagnostics", 300),
            ],
        },
        {
            "page_key": "admin_extension_confirm",
            "text": stock_text('stock.system.0f17882ad136', locale),
            "buttons": [
                _button("confirm", stock_text('stock.system.91e0781be28b', locale), "admin_ext_action:{{confirmed_token}}", 0),
                _button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_ext_section:{{back_token}}", 0, 1),
            ],
        },
        {
            "page_key": "admin_extension_collection",
            "text": (
                stock_text('stock.system.0dd42dd7753b', locale)
            ),
            "buttons": [
                _button("items", "{{item.short_title}}", "{{item.callback}}", 0, repeat="items"),
                _button("filters", stock_text('stock.system.167d62a9913c', locale), "admin_ext_collection:{{item.token}}", 100, repeat="filter_actions"),
                _button("previous", "⬅️", "admin_ext_collection:{{previous_token}}", 200, when="previous_token"),
                _button("next", "➡️", "admin_ext_collection:{{next_token}}", 200, 1, when="next_token"),
                _button("search", stock_text('stock.system.d77e11e93cc8', locale), "admin_ext_collection_search:{{search_token}}", 201, when="search_token"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_ext_section:{{back_token}}", 202),
            ],
        },
        {
            "page_key": "admin_extension_collection_search",
            "text": stock_text('stock.system.dd2c444cc9c1', locale),
            "buttons": [_button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_ext_collection:{{back_token}}", 0)],
        },
        {
            "page_key": "admin_extension_item",
            "text": "<b>{{title}}</b>\n\n{{body}}",
            "buttons": [
                _button("actions", "{{item.label}}", "admin_ext_action:{{item.token}}", 0, repeat="actions"),
                _button("forms", "✏️ {{item.title}}", "admin_ext_form:{{item.token}}", 100, repeat="forms"),
                _button("back", stock_text('stock.system.1c963378024b', locale), "admin_ext_collection:{{back_token}}", 200),
            ],
        },
        {
            "page_key": "admin_extension_form",
            "text": (
                stock_text('stock.system.696633be1e42', locale)
            ),
            "buttons": [
                _button("yes", stock_text('stock.system.5e6ac267b588', locale), "admin_ext_form_value:{{true_token}}", 0, when="true_token"),
                _button("no", stock_text('stock.system.314b397e5c9c', locale), "admin_ext_form_value:{{false_token}}", 1, when="false_token"),
                _button("choices", "{{item.label}}", "admin_ext_form_value:{{item.token}}", 0, repeat="choices"),
                _button("skip", stock_text('stock.system.300b13a7f26d', locale), "admin_ext_form_skip:{{skip_token}}", 100, when="skip_token"),
                _button("submit", "✅ {{submit_label}}", "admin_ext_form_submit:{{submit_token}}", 100, when="complete"),
                _button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_ext_section:{{back_token}}", 101),
            ],
        },
        {"page_key": "extension_search_long", "text": stock_text('stock.system.58909b2ec9de', locale), "buttons": []},
        {"page_key": "extension_choose_button", "text": stock_text('stock.system.1477cd3400c0', locale), "buttons": []},
        {"page_key": "extension_invalid_value", "text": stock_text('stock.system.811a72c09f3f', locale), "buttons": []},
        {"page_key": "extension_action_done", "text": stock_text('stock.system.099353d39e6a', locale), "buttons": []},
        {"page_key": "extension_form_saved", "text": stock_text('stock.system.d52c7104ca06', locale), "buttons": []},
        {"page_key": "system_state_error", "text": stock_text('stock.system.87a769f16f34', locale), "buttons": []},
        {"page_key": "system_operation_error", "text": stock_text('stock.system.ccaf895a7b2a', locale), "buttons": []},
        {
            "page_key": "admin_extension_settings",
            "text": (
                stock_text('stock.system.2418b0b67411', locale) + _EXTENSION_SETTING_DISPLAY + stock_text('stock.system.e6cd7e649408', locale)
            ),
            "buttons": [
                _button("bool_on", stock_text('stock.system.6e956b686c83', locale), "admin_ext_set:{{item.true_token}}", 0, repeat="fields", when="item.is_bool"),
                _button("bool_off", stock_text('stock.system.bbfb836b3ab9', locale), "admin_ext_set:{{item.false_token}}", 0, 1, repeat="fields", when="item.is_bool"),
                _button("choice", "🎚 {{item.short_label}}", "admin_ext_edit:{{item.token}}", 0, repeat="fields", when="item.is_choice"),
                _button("secret", stock_text('stock.system.59b54f5c55db', locale), "admin_ext_edit:{{item.token}}", 0, repeat="fields", when="item.is_secret"),
                _button("clear", stock_text('stock.system.c841fbc38bc7', locale), "admin_ext_clear:{{item.token}}", 0, 1, repeat="fields", when="item.is_secret"),
                _button("edit", "✏️ {{item.short_label}}", "admin_ext_edit:{{item.token}}", 0, repeat="fields", when="item.is_text"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_extensions_diagnostics", 100),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 100, 1),
            ],
        },
        {
            "page_key": "admin_extension_choice",
            "text": stock_text('stock.system.6bd6ec71118b', locale),
            "buttons": [
                _button("choice", "{{#item.selected}}🟢{{/item.selected}}{{^item.selected}}⚪{{/item.selected}} {{item.label}}", "admin_ext_set:{{item.token}}", 0, repeat="choices"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_ext_settings:{{back_token}}", 100),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 100, 1),
            ],
        },
        {
            "page_key": "admin_extension_setting_edit",
            "text": (
                stock_text('stock.system.3bf54691141d', locale) + _EXTENSION_SETTING_DISPLAY + stock_text('stock.system.1730b722bd68', locale)
            ),
            "buttons": [_button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_ext_settings:{{back_token}}", 0)],
        },
        {
            "page_key": "admin_bot_settings",
            "text": stock_text('stock.system.9ef5a8879754', locale),
            "buttons": [
                _button("updates", stock_text('stock.system.fef2157b22b2', locale), "admin_update_bot", 0, when="can_update"),
                _button("pages", stock_text('stock.system.a20129bad71b', locale), "admin_edit_texts", 1, when="can_customize"),
                _button("logs", stock_text('stock.system.548e401fbb3a', locale), "admin_logs_menu", 2, when="can_view_system"),
                _button("stop", stock_text('stock.system.d96d102dad99', locale), "admin_stop_bot", 3, when="can_manage_system"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_panel", 4),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 4, 1),
            ],
        },
        {
            "page_key": "admin_extensions_diagnostics",
            "text": (
                stock_text('stock.system.47ce5a31bd51', locale)
            ),
            "buttons": [
                _button("enable", stock_text('stock.system.cfac56079696', locale), "admin_extensions_set:1", 0),
                _button("disable", stock_text('stock.system.46e571295364', locale), "admin_extensions_set:0", 0, 1),
                _button("settings", "🧩 {{item.title}}", "admin_ext_settings:{{item.token}}", 1, repeat="settings"),
                _button("sections", "🧩 {{item.title}}", "admin_ext_section:{{item.token}}", 100, repeat="sections"),
                _button("unknown_operations", "⚠️ {{item.extension_id}} · {{item.operation_type}}", "admin_ext_op_review:{{item.operation_id}}", 150, repeat="unknown_operations"),
                _button("refresh", stock_text('stock.system.54d8c397dbbe', locale), "admin_extensions_diagnostics", 200),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_panel", 201),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 201, 1),
            ],
        },
        {
            "page_key": "admin_extension_operation_review",
            "text": (
                stock_text('stock.system.dabd693fe85c', locale)
            ),
            "buttons": [
                _button("retry", stock_text('stock.system.ae94f4e2b62c', locale), "admin_ext_op_retry:{{operation_id}}:{{attempt_count}}", 0, when="unknown"),
                _button("back", stock_text('stock.system.272da8058af8', locale), "admin_extensions_diagnostics", 1),
            ],
        },
        {"page_key": "extension_operation_retry_allowed", "text": stock_text('stock.system.16a677279d27', locale), "buttons": []},
        {"page_key": "system_access_denied", "text": stock_text('stock.system.0ef775c2a7f6', locale), "buttons": []},
        {"page_key": "system_invalid_request", "text": stock_text('stock.system.210a09f0f390', locale), "buttons": []},
        {"page_key": "system_action_unavailable", "text": stock_text('stock.system.e3c3ea3a8510', locale), "buttons": []},
        {
            "page_key": "admin_home",
            "hooks": ["widget_admin_home"],
            "text": (
                stock_text('stock.system.7007e626a3f2', locale)
            ),
            "buttons": [
                _button("catalog", stock_text('stock.system.8c0837bedda5', locale), "admin_catalog", 0, when="can_view_catalog"),
                _button("orders", stock_text('stock.system.111dc9b30d35', locale), "admin_orders", 1, when="can_view_orders"),
                _button("payments", stock_text('stock.system.4515708b362c', locale), "admin_payments", 1, 1, when="can_view_payments"),
                _button("access", stock_text('stock.system.6d76d08439aa', locale), "admin_access", 2, when="can_view_access"),
                _button("first_run", stock_text('stock.system.2bdcdd490303', locale), "admin_bot_templates", 3),
                _button("users", stock_text('stock.system.b3996959fe50', locale), "admin_users", 4, when="can_view_users"),
                _button("resources", stock_text('stock.system.326a2d67038e', locale), "admin_resources", 4, 1, when="can_view_resources"),
                _button("scenarios", stock_text('stock.system.224b62ae8597', locale), "admin_scenarios", 5, when="can_open_scenarios"),
                _button("marketing", stock_text('stock.system.337206621c56', locale), "admin_marketing", 6, when="can_open_marketing"),
                _button("settings", stock_text('stock.system.204e5a41e480', locale), "admin_bot_settings", 7, when="can_open_settings"),
                _button("extensions", stock_text('stock.system.9b315505d90f', locale), "admin_extensions_diagnostics", 7, 1, when="can_manage_extensions"),
                _button("customization", stock_text('stock.system.1c06b47e38c5', locale), "admin_yadreno_customization", 8, when="can_use_yadreno_admin"),
                _button("web_project", stock_text('stock.system.0eaa2723b859', locale), "admin_web_project", 8, 1),
                _button("yadreno", "🤖 Yadreno Admin", "admin_yadreno", 9, when="can_use_yadreno_admin"),
                _button("author", stock_text('stock.system.558c1f782195', locale), "admin_author_support", 10),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 11),
            ],
        },
        {
            "page_key": "admin_author",
            "text": (
                stock_text('stock.system.0f406e1b073d', locale)
            ),
            "buttons": [
                {**_button("cards", stock_text('stock.system.79e4fde008dd', locale), "https://yoomoney.ru/fundraise/1GJ73GGRJBC.260318", 0), "action_type": "url"},
                {**_button("usdt", "💰 USDT", "{{seller_url}}", 0, 1), "action_type": "url"},
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_panel", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_resources",
            "text": (
                stock_text('stock.system.af60105381b0', locale)
            ),
            "buttons": [
                _button("resources", "{{#item.is_topic}}#{{/item.is_topic}}{{^item.is_topic}}💬{{/item.is_topic}} {{item.short_title}}", "admin_resource_view:{{item.resource_id}}", 0, repeat="resources"),
                _button("add", stock_text('stock.system.85d066a69b38', locale), "admin_resource_add", 100, when="can_manage"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_panel", 101),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 101, 1),
            ],
        },
        {
            "page_key": "admin_user_resources",
            "text": stock_text('stock.system.da57ff3b5935', locale),
            "buttons": [
                _button("resources", "{{#item.is_topic}}#{{/item.is_topic}}{{^item.is_topic}}💬{{/item.is_topic}} {{item.short_title}}", "admin_resource_view:{{item.resource_id}}", 0, repeat="resources"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_account_view:{{owner_user_id}}", 100),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 100, 1),
            ],
        },
        {
            "page_key": "admin_resource",
            "text": (
                stock_text('stock.system.7f5641e4792a', locale)
            ),
            "buttons": [
                _button("verify", stock_text('stock.system.6fbbc72d7f1b', locale), "admin_resource_verify:{{resource_id}}", 0, when="can_manage"),
                _button("archive", stock_text('stock.system.d03ba4df4d98', locale), "admin_resource_archive:{{resource_id}}", 1, when="can_manage"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_resources", 2),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 2, 1),
            ],
        },
        {
            "page_key": "admin_resource_bind",
            "text": (
                stock_text('stock.system.1e6f94946cb4', locale)
            ),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_resources", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0, 1)],
        },
        {
            "page_key": "admin_users",
            "text": (
                stock_text('stock.system.922ee0dd5434', locale)
            ),
            "buttons": [
                _button("all", stock_text('stock.system.6fa09b35fc2a', locale), "admin_users_filter:all:1", 0),
                _button("available", stock_text('stock.system.c86de0dc8dee', locale), "admin_users_filter:available:1", 1),
                _button("banned", stock_text('stock.system.233ef9140cf0', locale), "admin_users_filter:banned:1", 2),
                _button("blocked", stock_text('stock.system.dee4a62c763c', locale), "admin_users_filter:bot_blocked:1", 3),
                _button("search", stock_text('stock.system.856258f4a484', locale), "admin_user_search", 4),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_panel", 5),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 5, 1),
            ],
        },
        {
            "page_key": "admin_users_list",
            "text": (
                stock_text('stock.system.bcb86ea11b8a', locale)
            ),
            "buttons": [
                _button("users", "{{#item.is_banned}}🚫{{/item.is_banned}}{{^item.is_banned}}{{#item.is_bot_blocked}}📵{{/item.is_bot_blocked}}{{^item.is_bot_blocked}}👤{{/item.is_bot_blocked}}{{/item.is_banned}} {{#item.username}}@{{item.short_username}}{{/item.username}}{{^item.username}}{{#item.name}}{{item.short_name}}{{/item.name}}{{^item.name}}{{item.user_id}}{{/item.name}}{{/item.username}}", "admin_account_view:{{item.user_id}}", 0, repeat="users"),
                _button("previous", "⬅️", "admin_users_filter:{{filter_key}}:{{previous_page}}", 100, when="previous_page"),
                _button("next", "➡️", "admin_users_filter:{{filter_key}}:{{next_page}}", 100, 1, when="next_page"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_users", 101),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 101, 1),
            ],
        },
        {
            "page_key": "admin_user",
            "text": (
                stock_text('stock.system.7e9418d2db20', locale)
            ),
            "buttons": [
                _button("ban", stock_text('stock.system.e0c4b78d3edd', locale), "admin_account_ban_confirm:{{user_id}}", 0, when="can_manage_user"),
                _button("support", stock_text('stock.system.d99078800564', locale), "admin_support_account:{{user_id}}", 1, when="telegram_id"),
                _button("roles", stock_text('stock.system.cbbe43ad4c0e', locale), "admin_account_roles:{{user_id}}", 2, when="can_view_roles"),
                _button("resources", stock_text('stock.system.1c0d87a8bfa0', locale), "admin_account_resources:{{user_id}}", 3, when="managed_resource_count"),
                _button("orders", stock_text('stock.system.111dc9b30d35', locale), "admin_orders:0:{{user_id}}", 4),
                _button("payments", stock_text('stock.system.4515708b362c', locale), "admin_payment_list:0:{{user_id}}", 4, 1),
                _button("accesses", stock_text('stock.system.e82f793cc9cb', locale), "admin_access_grants:0:{{user_id}}", 5),
                _button("quotas", stock_text('stock.system.67ec1f6626d4', locale), "admin_access_quotas:0:{{user_id}}", 5, 1),
                _button("forms", stock_text('stock.system.6c7929706aeb', locale), "admin_form_submissions:0:0:{{user_id}}", 6),
                _button("coupons", stock_text('stock.system.9a2dee7dd937', locale), "admin_coupons:0:{{user_id}}", 6, 1),
                _button("rewards", stock_text('stock.system.1fb75977c0f2', locale), "admin_referral_rewards:0:{{user_id}}", 7),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_users", 9),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 9, 1),
            ],
        },
        {
            "page_key": "admin_user_roles",
            "text": (
                stock_text('stock.system.d0f8286132ee', locale)
            ),
            "buttons": [
                _button("roles", "{{#item.assigned}}✅{{/item.assigned}}{{^item.assigned}}⚪{{/item.assigned}} {{item.name}}", "{{#item.can_change}}admin_account_role_toggle:{{data.user_id}}:{{item.role_key}}:{{item.next_assigned}}{{/item.can_change}}{{^item.can_change}}noop{{/item.can_change}}", 0, repeat="roles"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_account_view:{{user_id}}", 100),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 100, 1),
            ],
        },
        {
            "page_key": "admin_user_ban_confirm",
            "text": stock_text('stock.system.d90298d54060', locale),
            "buttons": [
                _button("apply", stock_text('stock.system.ea60909dc6fc', locale), "admin_account_ban_apply:{{user_id}}:{{next_banned}}", 0),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_account_view:{{user_id}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_user_search",
            "text": stock_text('stock.system.efe9ee267ed0', locale),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_users", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0, 1)],
        },
        {
            "page_key": "admin_user_search_empty",
            "text": stock_text('stock.system.ee63a4775547', locale),
            "buttons": [_button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_users", 0), _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0, 1)],
        },
    )

    STOCK_PAGES += tuple(
        {"page_key": key, "text": text, "buttons": []}
        for key, text in (
            ("admin_user_not_found", stock_text('stock.system.8ef54e373b98', locale)),
            ("admin_user_invalid", stock_text('stock.system.87e690d2ba66', locale)),
            ("admin_users_filter_invalid", stock_text('stock.system.02d48d2d11df', locale)),
            ("admin_role_unknown", stock_text('stock.system.98c27aedfe34', locale)),
            ("admin_role_user_required", stock_text('stock.system.2353108b9bd3', locale)),
            ("admin_role_owner_self", stock_text('stock.system.775834925975', locale)),
            ("admin_role_owner_required", stock_text('stock.system.be99a01660d7', locale)),
        )
    )

    STOCK_PAGES += tuple(
        {"page_key": key, "text": text, "buttons": [
            _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "admin_resources", 0),
            _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 0, 1),
        ]}
        for key, text in (
            ("admin_resource_not_found", stock_text('stock.system.115c4d19db3a', locale)),
            ("admin_resource_invalid", stock_text('stock.system.a4361fb5c8ad', locale)),
            ("admin_resource_unverified", stock_text('stock.system.d8fe180c956c', locale)),
            ("admin_resource_archived_notice", stock_text('stock.system.b46c16918ec2', locale)),
            ("admin_resource_reference_required", stock_text('stock.system.74a848b81d74', locale)),
            ("admin_resource_reference_invalid", stock_text('stock.system.26c7d7c7a6b3', locale)),
            ("admin_resource_thread_invalid", stock_text('stock.system.1b84288ccd64', locale)),
            ("admin_resource_kind_invalid", stock_text('stock.system.fd99a18d7334', locale)),
            ("admin_resource_topic_invalid", stock_text('stock.system.185b36e69460', locale)),
            ("admin_resource_actor_not_admin", stock_text('stock.system.f38fa3d26df0', locale)),
            ("admin_resource_bot_not_member", stock_text('stock.system.b020dfd25094', locale)),
            ("admin_resource_owner_conflict", stock_text('stock.system.987aba3e0b4b', locale)),
            ("admin_resource_archived", stock_text('stock.system.b8299126419b', locale)),
            ("admin_resource_error", stock_text('stock.system.6345daa9f5c4', locale)),
        )
    )

    STOCK_PAGES += (
        {"page_key": "extension_loading_saved", "text": stock_text('stock.system.af453b10d6e6', locale), "buttons": []},
        {"page_key": "extension_refresh", "text": stock_text('stock.system.040c33e2db3d', locale), "buttons": []},
        {"page_key": "extension_refresh_section", "text": stock_text('stock.system.08a661e455c1', locale), "buttons": []},
        {"page_key": "extension_action_invalid", "text": stock_text('stock.system.877762e599c1', locale), "buttons": []},
        {"page_key": "extension_action_missing", "text": stock_text('stock.system.2739ce0dfd47', locale), "buttons": []},
        {"page_key": "extension_action_failed", "text": stock_text('stock.system.55b64c99aa69', locale), "buttons": []},
        {"page_key": "extension_collection_invalid", "text": stock_text('stock.system.1d7762740da4', locale), "buttons": []},
        {"page_key": "extension_item_missing", "text": stock_text('stock.system.a769ca3afbe1', locale), "buttons": []},
        {"page_key": "extension_form_invalid", "text": stock_text('stock.system.6e7f4b2fb780', locale), "buttons": []},
        {"page_key": "extension_form_unavailable", "text": stock_text('stock.system.b71f865383e5', locale), "buttons": []},
        {"page_key": "extension_form_refresh", "text": stock_text('stock.system.cd22aa073bab', locale), "buttons": []},
        {"page_key": "extension_form_changed", "text": stock_text('stock.system.496691b2eed7', locale), "buttons": []},
        {"page_key": "extension_form_failed", "text": stock_text('stock.system.c2c40f0356a8', locale), "buttons": []},
        {"page_key": "extension_use_toggle", "text": stock_text('stock.system.13849bcb9e15', locale), "buttons": []},
        {"page_key": "system_saved", "text": stock_text('stock.system.2fe8f2fd7243', locale), "buttons": []},
        {"page_key": "system_cleared", "text": stock_text('stock.system.f062505be11b', locale), "buttons": []},
        {"page_key": "update_rollback_started", "text": stock_text('stock.system.cbfdfabd7914', locale), "buttons": []},
        {"page_key": "update_started_notice", "text": stock_text('stock.system.d8f16baff2ef', locale), "buttons": []},
        {"page_key": "update_paused_notice", "text": stock_text('stock.system.8b0a3b6643e0', locale), "buttons": []},
        {"page_key": "update_overwrite_started_notice", "text": stock_text('stock.system.9615789f23c9', locale), "buttons": []},
        {"page_key": "system_invalid_parameter", "text": stock_text('stock.system.712848f882c7', locale), "buttons": []},
        {"page_key": "system_stopping_notice", "text": stock_text('stock.system.c830fa025862', locale), "buttons": []},
        {"page_key": "system_log_missing", "text": stock_text('stock.system.1f68dd4e64fe', locale), "buttons": []},
        {"page_key": "system_log_error", "text": stock_text('stock.system.06d1f42f5236', locale), "buttons": []},
        {"page_key": "system_log_empty", "text": stock_text('stock.system.fe80c0845fed', locale), "buttons": []},
        {"page_key": "system_logs_cleared", "text": stock_text('stock.system.c7b13785d6f7', locale), "buttons": []},
    )

    STOCK_PAGES += (
        {
            "page_key": "admin_update_emergency", "text": stock_text('stock.system.8340e0329b95', locale),
            "buttons": [],
        },
        {
            "page_key": "admin_update_emergency_error", "text": stock_text('stock.system.a6a13a5777d7', locale) + _SCHEDULING_FAILURE_TEXT,
            "buttons": [],
        },
        {
            "page_key": "admin_update_emergency_started", "text": stock_text('stock.system.3c5d9c90d703', locale),
            "buttons": [],
        },
        {
            "page_key": "admin_update_policy_error", "text": stock_text('stock.system.2d62dbcb7173', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_github_missing", "text": stock_text('stock.system.8f7adef65052', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_checking", "text": stock_text('stock.system.d5a3c9401290', locale),
            "buttons": [],
        },
        {
            "page_key": "admin_update_check_error", "text": stock_text('stock.system.a9efb9711f72', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_rollback_error", "text": stock_text('stock.system.d4789f1d6395', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_rollback_missing", "text": stock_text('stock.system.1aa0d477302a', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_rollback_failed", "text": stock_text('stock.system.09e4a558cba3', locale) + _SCHEDULING_FAILURE_TEXT + stock_text('stock.system.5a7e9f9fa57c', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_preparing", "text": stock_text('stock.system.59b816430c34', locale),
            "buttons": [],
        },
        {
            "page_key": "admin_update_not_started", "text": stock_text('stock.system.2b7d331499cf', locale) + _SCHEDULING_FAILURE_TEXT + stock_text('stock.system.a66e4ca02e0e', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_started", "text": stock_text('stock.system.3129bfeda9ce', locale),
            "buttons": [],
        },
        {
            "page_key": "admin_update_overwrite_cancelled", "text": stock_text('stock.system.864baba330df', locale),
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_overwrite_preparing", "text": stock_text('stock.system.81998fc1519b', locale),
            "buttons": [],
        },
        {
            "page_key": "admin_update_overwrite_error", "text": stock_text('stock.system.7651111129ea', locale) + _SCHEDULING_FAILURE_TEXT,
            "buttons": [
                _button("rollback", stock_text('stock.system.b813a54f8ebb', locale), "admin_update_rollback", 0, when="has_rollback_points"),
                _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 1),
                _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 1, 1),
            ],
        },
        {
            "page_key": "admin_update_overwrite_started", "text": stock_text('stock.system.68c504867c86', locale),
            "buttons": [],
        },
    )

    _YAA_BUTTONS = [
        _button("original", stock_text('stock.system.download_original', locale), "{{original_url}}", 0,
                action_type="url", when="original_url"),
        _button("set_key", stock_text('stock.system.ce19dad3267f', locale), "admin_yadreno_set_key", 0, when="controls_no_key", color="primary"),
        _button("open_hub", stock_text('stock.system.8e4e19e76c3b', locale), "{{hub_bot_url}}", 1, action_type="url", when="controls_no_key"),
        _button("new_chat", stock_text('stock.system.80924f27bfea', locale), "admin_yadreno_new_chat:{{topic_id}}", 0, when="controls_chat"),
        _button("replace_key", stock_text('stock.system.e339a679bdfb', locale), "admin_yadreno_set_key", 0, 1, when="show_key_action"),
        _button("build_status", stock_text('stock.system.1e5f58b17453', locale), "admin_yadreno_build_status", 1, when="controls_customization"),
        _button("core_toggle", stock_text('stock.system.7b6ab219f50a', locale), "admin_yadreno_core_toggle", 2, when="show_core_toggle"),
        _button("confirm_core", stock_text('stock.system.f970c014fe72', locale), "admin_yadreno_core_enable_confirm", 0, when="controls_warning", color="danger"),
        _button("cancel_key", stock_text('stock.system.02c953a4bb24', locale), "admin_yadreno", 0, when="controls_key"),
        _button("viewer", stock_text('stock.system.9528f87f0afd', locale), "{{viewer_url}}", 0, action_type="url", when="viewer_url"),
        _button("cancel", stock_text('stock.system.02c953a4bb24', locale), "admin_yadreno_cancel:{{topic_id}}", 1, when="agent_active"),
        _button("exit", stock_text('stock.system.6750e747cca0', locale), "admin_panel", 1, when="agent_idle"),
        _button("nudge", stock_text('stock.system.be8221a34061', locale), "admin_yadreno_nudge:{{topic_id}}", 1, 1, when="controls_agent"),
        _button("preview", stock_text('stock.system.3ecd8dadf492', locale), "broadcast_editor_preview", 0, when="controls_broadcast"),
        _button("save", stock_text('stock.system.5ee521f44de9', locale), "broadcast_editor_save", 0, 1, when="controls_broadcast"),
        _button("launch", stock_text('stock.system.61a976f280c3', locale), "broadcast_editor_launch", 1, when="controls_broadcast"),
        _button("broadcast_exit", stock_text('stock.system.6750e747cca0', locale), "broadcast_editor_exit", 2, when="controls_broadcast"),
        _button("back", stock_text('stock.system.0ea5d3b0ea95', locale), "{{back_callback}}", 3, when="show_navigation", access_policy={"permissions": "core.admin.access"}),
        _button("home", stock_text('stock.system.9113e1f07642', locale), "start", 3, 1, when="show_navigation"),
    ]
    STOCK_PAGES += tuple(
        {"page_key": key, "text": text, "buttons": [dict(button) for button in _YAA_BUTTONS] if controls else []}
        for key, text, controls in (
            ("yaa_new_chat", stock_text('stock.system.8315cf982492', locale), True),
            ("yaa_orphan_cleared", stock_text('stock.system.ca61a7cbaa10', locale), True),
            ("yaa_cancelling", stock_text('stock.system.e03ee1287b6f', locale), True),
            ("yaa_key_invalid", stock_text('stock.system.52f6cbf8cc44', locale), True),
            ("yaa_thinking", stock_text('stock.system.aef9c87465a1', locale), True),
            ("yaa_upload_album", stock_text('stock.system.898e0f2a794b', locale), True),
            ("yaa_broadcast_photo_conflict", stock_text('stock.system.f9c441697b70', locale), True),
            ("yaa_broadcast_preparing", stock_text('stock.system.f7a51e3569b5', locale), True),
            ("yaa_page_context_missing", stock_text('stock.system.13de02e171c4', locale), True),
            ("yaa_working", stock_text('stock.system.2c9dad2e2ce8', locale), True),
            ("yaa_broadcast_photo_stale", stock_text('stock.system.913467ccd9c5', locale), True),
            ("yaa_metadata_task_required", stock_text('stock.system.d4d28e91de1f', locale), True),
            ("yaa_intro", stock_text('stock.system.55f040bad150', locale), True),
            ("yaa_customization", stock_text('stock.system.6b432345633d', locale), True),
            ("yaa_core_warning", stock_text('stock.system.45ea205365b1', locale), True),
            ("yaa_no_key", stock_text('stock.system.44bf25a42fec', locale), True),
            ("yaa_build_status", stock_text('stock.system.562cf7f44660', locale), True),
            ("yaa_progress", stock_text('stock.system.2d1c041cd26c', locale), True),
            ("yaa_final", stock_text('stock.system.5b0d080fd995', locale), True),
            ("yaa_generated_image", "{{caption}}", True),
            ("yaa_originals_unconfirmed", stock_text('stock.system.originals_unconfirmed', locale), False),
            ("yaa_idle", stock_text('stock.system.46cd67fc0497', locale), True),
            ("yaa_footer_broadcast", stock_text('stock.system.8ab712f1ef94', locale), False),
            ("yaa_footer_page", stock_text('stock.system.f202471c774b', locale), False),
            ("yaa_unsafe_unknown", stock_text('stock.system.4ba5c97064e2', locale), True),
            ("yaa_orphan_check", stock_text('stock.system.91d6a6628938', locale), True),
            ("yaa_key_prompt", stock_text('stock.system.517692da86f1', locale), True),
            ("yaa_key_saved", stock_text('stock.system.768d4d4fdfd7', locale), True),
            ("yaa_cancel_state", stock_text('stock.system.8f47bfbfa261', locale), True),
            ("yaa_broadcast_busy", stock_text('stock.system.f3d30a42f87b', locale), True),
            ("yaa_command_prompt", stock_text('stock.system.efeba4c574a6', locale), True),
            ("yaa_backup_failed", stock_text('stock.system.46b2ad7becfe', locale), True),
            ("yaa_upload", stock_text('stock.system.836ebb853f25', locale), True),
            ("yaa_error_configuration", stock_text('stock.system.d059f0751812', locale), True),
            ("yaa_error_authentication", stock_text('stock.system.b8afe499e750', locale), True),
            ("yaa_error_maintenance", stock_text('stock.system.5f83819c1047', locale), True),
            ("yaa_error_unavailable", stock_text('stock.system.690ebf2d67cc', locale), True),
            ("yaa_error_request", stock_text('stock.system.dc53245f3f7c', locale), True),
            ("yaa_error_cancel", stock_text('stock.system.252a1d159df5', locale), True),
            ("yaa_error_upload_limit", stock_text('stock.system.9f8308c04d48', locale), True),
            ("yaa_error_upload_missing", stock_text('stock.system.c59d692f2169', locale), True),
            ("yaa_error_upload_failed", stock_text('stock.system.efbadb2e2aae', locale), True),
            ("yaa_error_upload_empty", stock_text('stock.system.ce9b1f7ecfd6', locale), True),
            ("yaa_error_runtime_context", stock_text('stock.system.d4e9fafc72d5', locale), True),
            ("yaa_error_broadcast_contract", stock_text('stock.system.504d1011ae94', locale), True),
            ("yaa_error_customization_contract", stock_text('stock.system.98a7077838a4', locale), True),
            ("yaa_error_request_format", stock_text("stock.system.yaa_request_format", locale), True),
            ("yaa_error_transport", stock_text('stock.system.37a1c2dca6a9', locale), True),
            ("yaa_error_outcome_unknown", stock_text('stock.system.791ab731630e', locale), True),
            ("yaa_log_upload", stock_text('stock.system.e82b214b4de4', locale), True),
            ("extension_access_denied", "{{{message}}}", False),
        )
    )

    STOCK_PAGES += tuple({"page_key": key, "text": text, "buttons": []} for key, text in (
        ("yaa_core_disabled_notice", stock_text('stock.system.36e78294822f', locale)),
        ("yaa_core_enabled_notice", stock_text('stock.system.f6805541d0b7', locale)),
        ("yaa_new_chat_notice", stock_text('stock.system.1f1f0da5dec5', locale)),
        ("yaa_key_required_notice", stock_text('stock.system.eb6e0de80912', locale)),
        ("yaa_idle_notice", stock_text('stock.system.58560b32cabb', locale)),
        ("yaa_orphan_cleared_notice", stock_text('stock.system.e30eb6c5ef8c', locale)),
        ("yaa_lock_retained_notice", stock_text('stock.system.c7ed5e2c6c81', locale)),
        ("yaa_cancel_retry_notice", stock_text('stock.system.75fab2a7c8e3', locale)),
        ("yaa_cancel_sent_notice", stock_text('stock.system.2e280c8ab64f', locale)),
        ("yaa_updated_notice", stock_text('stock.system.10333fb67622', locale)),
        ("yaa_recovering_notice", stock_text('stock.system.6cce46b3f779', locale)),
        ("yaa_no_updates_notice", stock_text('stock.system.4e09a6f138e8', locale)),
        ("yaa_busy_notice", stock_text('stock.system.30efef9962ba', locale)),
    ))

    from .stock_pages_access import ADMIN, SETTINGS, apply_access_metadata, permission_groups

    # Notifications and error notices are public presentation, not an authority to
    # execute their controls. Resource pages retain domain access without admin gate.
    _PAGE_POLICIES = permission_groups((
        ({"permissions": "core.system.manage"}, "admin_bot_bundle_scheduled admin_bot_bundle_document admin_bot_bundle_error"),
        ({"permissions": ["core.system.manage", "core.extensions.manage"]}, "admin_bot_bundle_import_help admin_bot_bundle_import_review admin_bot_bundle_import_scheduled"),
        ({"permissions": "core.updates.manage"}, "admin_rollback_files_help"),
        (ADMIN, "admin_home admin_author admin_bot_templates admin_bot_template_review admin_bot_template_scheduled admin_bot_template_unavailable yaa_intro yaa_customization yaa_no_key yaa_build_status yaa_key_prompt yaa_command_prompt"),
        (SETTINGS, "admin_bot_settings"),
        ({"permissions": "core.customization.manage"}, "admin_custom_reset_report admin_custom_reset_confirm admin_custom_reset_phrase_invalid admin_custom_reset_progress admin_link_editor admin_link_url_prompt admin_link_name_prompt admin_page_texts message_editor_preview message_editor_help"),
        ({"permissions": "core.system.view"}, "admin_logs admin_log_full_document admin_log_errors_document"),
        ({"permissions": "core.system.manage"}, "admin_stop_confirm admin_stopping admin_logs_clear_confirm"),
        ({"permissions": "core.extensions.manage"}, "admin_extensions_diagnostics admin_extension_operation_review extension_operation_retry_allowed admin_extension_section admin_extension_confirm admin_extension_collection admin_extension_collection_search admin_extension_item admin_extension_form admin_extension_settings admin_extension_choice admin_extension_setting_edit"),
        ({"permissions": "core.resources.view"}, "admin_resources admin_resource"),
        ({"permissions": ["core.users.view", "core.resources.view"]}, "admin_user_resources"),
        ({"permissions": "core.resources.manage"}, "admin_resource_bind"),
        ({"permissions": "core.users.view"}, "admin_users admin_users_list admin_user admin_user_search"),
        ({"permissions": "core.roles.view"}, "admin_user_roles"),
        ({"permissions": "core.users.manage"}, "admin_user_ban_confirm"),
        ({"permissions": "core.updates.manage"}, "admin_update_status admin_update_rollback_points admin_update_rollback_confirm admin_update_rollback_starting admin_update_overwrite_confirm admin_update_emergency admin_update_emergency_error admin_update_emergency_started admin_update_policy_error admin_update_github_missing admin_update_checking admin_update_check_error admin_update_rollback_error admin_update_rollback_missing admin_update_rollback_failed admin_update_preparing admin_update_not_started admin_update_started admin_update_overwrite_cancelled admin_update_overwrite_preparing admin_update_overwrite_error admin_update_overwrite_started"),
        ({"permissions": ["core.admin.access", "core.customization.manage", "core.roles.assign_owner"]}, "yaa_core_warning"),
    ))
    _DYNAMIC_BUTTON_POLICIES = {
        (key, "back"): {"permissions": "core.customization.manage"}
        for key in ("admin_link_name_invalid", "admin_link_url_saved", "admin_link_name_saved", "message_editor_preview")
    }
    _DYNAMIC_BUTTON_POLICIES[("admin_link_url_invalid", "cancel")] = {"permissions": "core.customization.manage"}
    _DYNAMIC_BUTTON_POLICIES.update({
        (key, "back"): SETTINGS for key in (
            "admin_update_policy_error", "admin_update_github_missing", "admin_update_check_error",
            "admin_update_not_started", "admin_update_overwrite_cancelled", "admin_update_overwrite_error",
        )
    })
    _DYNAMIC_BUTTON_POLICIES.update({
        (key, "back"): {"permissions": "core.updates.manage"}
        for key in ("admin_update_rollback_error", "admin_update_rollback_missing", "admin_update_rollback_failed")
    })
    STOCK_PAGES = apply_access_metadata(STOCK_PAGES, _PAGE_POLICIES, button_policies={
        **_DYNAMIC_BUTTON_POLICIES,
        ("admin_page_texts", "pages"): {"permissions": "core.customization.manage"},
        ("admin_extension_section", "actions"): {"permissions": "core.extensions.manage"},
        ("admin_extension_confirm", "confirm"): {"permissions": "core.extensions.manage"},
    })

    return tuple(STOCK_PAGES)


STOCK_PAGES = build_pages("ru")
