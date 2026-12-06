"""Atomic reset of the currently supported customization surfaces."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .migrations import (
    _DEFAULT_SETTINGS,
    _STOCK_PRODUCT_GROUPS,
    stock_product_groups,
    _STOCK_SCHEDULES,
    restore_stock_data,
)


_STOCK_ROUTE_KEYS = frozenset({"profile", "help", "support", "show_id"})


def reset_customization_database(
    database_path: str | Path,
    *,
    dry_run: bool = True,
) -> list[str]:
    """Preview or clear page-variant and extension-owned customization."""
    path = Path(database_path)
    if not path.is_file():
        raise FileNotFoundError(f"Database not found: {path}")
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        if not dry_run:
            connection.execute("BEGIN IMMEDIATE")
        custom_pages = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM pages "
                "WHERE page_key LIKE 'custom_%' AND page_key != 'custom_profile'"
            ).fetchone()["count"]
        )
        custom_page_values = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM page_variants WHERE "
                "text_custom IS NOT NULL OR image_custom IS NOT NULL "
                "OR media_type_custom IS NOT NULL OR buttons_custom IS NOT NULL"
            ).fetchone()["count"]
        )
        extension_rows = int(
            connection.execute("SELECT COUNT(*) AS count FROM extension_storage").fetchone()["count"]
        )
        extension_tables = [
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name LIKE 'ext\\_%' ESCAPE '\\'"
            ).fetchall()
        ]
        extension_installations = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM extension_installation_state"
            ).fetchone()["count"]
        )
        installed_extension_ids = [
            str(row["extension_id"])
            for row in connection.execute(
                "SELECT extension_id FROM extension_installation_state"
            ).fetchall()
        ]
        custom_forms = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM forms "
                "WHERE is_system = 0 AND status != 'archived'"
            ).fetchone()["count"]
        )
        custom_workflows = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM workflows "
                "WHERE is_system = 0 AND status != 'archived'"
            ).fetchone()["count"]
        )
        custom_schedules = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM schedule_definitions "
                "WHERE is_system = 0 AND is_ephemeral = 0 AND status != 'archived'"
            ).fetchone()["count"]
        )
        active_extension_jobs = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM background_jobs "
                "WHERE owner_type = 'extension' AND state IN ("
                "'queued', 'retryable_failed', 'claimed', 'running')"
            ).fetchone()["count"]
        )
        catalog_groups = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM product_groups "
                "WHERE is_system = 0 AND is_archived = 0"
            ).fetchone()["count"]
        )
        catalog_products = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM products WHERE is_archived = 0"
            ).fetchone()["count"]
        )
        catalog_offers = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM offers WHERE is_archived = 0"
            ).fetchone()["count"]
        )
        promo_coupon_exclusion = (
            " AND NOT EXISTS (SELECT 1 FROM coupon_deliveries AS delivery "
            "WHERE delivery.promo_code_id = promo_codes.id)"
        )
        active_promos = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM promo_codes "
                "WHERE (is_active = 1 OR is_archived = 0)"
                + promo_coupon_exclusion
            ).fetchone()["count"]
        )
        open_payment_runtime = int(
            connection.execute(
                """
                SELECT COUNT(*) AS count FROM payment_intents AS intent
                WHERE intent.status IN ('created', 'pending', 'provider_confirmed')
                   OR EXISTS (
                        SELECT 1 FROM payment_auto_checks AS check_row
                        WHERE check_row.payment_intent_id = intent.id
                         AND check_row.state IN (
                              'active', 'provider_succeeded', 'completion_failed'
                          )
                    )
                   OR EXISTS (
                        SELECT 1 FROM payment_provider_orders AS provider_order
                        WHERE provider_order.payment_intent_id = intent.id
                          AND (
                              provider_order.status IN ('creating', 'ambiguous')
                              OR (
                                  provider_order.status = 'pending'
                                  AND json_extract(
                                      intent.provider_snapshot_json, '$.source'
                                  ) = 'extension'
                              )
                          )
                   )
                """
            ).fetchone()["count"]
        )
        provider_settings = connection.execute(
            "SELECT key, value FROM settings WHERE key LIKE 'payment_provider.%'"
        ).fetchall()
        provider_overrides = sum(
            1
            for row in provider_settings
            if str(row["value"]) != str(_DEFAULT_SETTINGS.get(str(row["key"]), ""))
        )
        marketing_setting_keys = (
            "broadcast_audience_json",
            "auto_coupon_enabled",
            "auto_coupon_discount_percent",
            "auto_coupon_lifetime_seconds",
            "lapsed_access_campaign_json",
            "lapsed_access_batch_size",
            "referral_program_enabled",
        )
        marketing_current = {
            str(row["key"]): str(row["value"])
            for row in connection.execute(
                "SELECT key, value FROM settings WHERE key IN ("
                + ",".join("?" for _ in marketing_setting_keys)
                + ")",
                marketing_setting_keys,
            ).fetchall()
        }
        marketing_overrides = sum(
            1
            for key in marketing_setting_keys
            if marketing_current.get(key, "")
            != str(_DEFAULT_SETTINGS.get(key, ""))
        )
        open_broadcast_runs = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM broadcast_runs WHERE status='running'"
            ).fetchone()["count"]
        )
        actions = [
            f"page overrides to clear: {custom_page_values}",
            f"custom pages to delete: {custom_pages}",
            f"extension storage rows to delete: {extension_rows}",
            f"extension installations to delete: {extension_installations}",
            f"extension tables to drop: {len(extension_tables)}",
            f"custom forms to archive: {custom_forms}",
            f"custom workflows to archive: {custom_workflows}",
            f"custom schedules to archive: {custom_schedules}",
            f"active extension jobs to cancel: {active_extension_jobs}",
            f"custom catalog groups to archive: {catalog_groups}",
            f"catalog products to archive: {catalog_products}",
            f"catalog offers to archive: {catalog_offers}",
            f"reusable promo codes to archive: {active_promos}",
            f"marketing settings to restore: {marketing_overrides}",
            f"running broadcast records blocking reset: {open_broadcast_runs}",
            f"payment provider overrides/secrets to clear: {provider_overrides}",
            f"open payment runtimes blocking reset: {open_payment_runtime}",
        ]
        if dry_run:
            return actions
        if open_payment_runtime or open_broadcast_runs:
            raise RuntimeError(
                "customization reset is blocked while payment runtimes are open "
                "or broadcast runtimes are running"
            )

        connection.execute(
            """
            UPDATE page_variants SET
                text_custom = NULL,
                image_custom = NULL,
                media_type_custom = NULL,
                buttons_custom = NULL,
                updated_at = CURRENT_TIMESTAMP
            """
        )
        placeholders = ",".join("?" for _ in _STOCK_ROUTE_KEYS)
        connection.execute(
            f"DELETE FROM page_routes WHERE route_key NOT IN ({placeholders})",
            tuple(sorted(_STOCK_ROUTE_KEYS)),
        )
        connection.execute(
            "DELETE FROM pages WHERE page_key LIKE 'custom_%' AND page_key != 'custom_profile'"
        )
        connection.execute("DELETE FROM extension_storage")
        connection.execute("DELETE FROM extension_schema_versions")
        connection.execute('DELETE FROM extension_account_owners')
        connection.execute("DELETE FROM extension_core_operations")
        connection.execute("DELETE FROM extension_secrets")
        connection.execute("DELETE FROM extension_installation_state")
        for extension_id in installed_extension_ids:
            prefix = extension_id.replace("_", r"\_") + ".%"
            connection.execute(
                "DELETE FROM permissions WHERE is_system = 0 "
                "AND permission_key LIKE ? ESCAPE '\\'",
                (prefix,),
            )
        connection.execute(
            "UPDATE forms SET status = 'archived', updated_at = CURRENT_TIMESTAMP "
            "WHERE is_system = 0 AND status != 'archived'"
        )
        connection.execute(
            "UPDATE workflows SET status = 'archived', updated_at = CURRENT_TIMESTAMP "
            "WHERE is_system = 0 AND status != 'archived'"
        )
        custom_schedule_ids = [
            int(row["id"])
            for row in connection.execute(
                "SELECT id FROM schedule_definitions "
                "WHERE is_system = 0 AND is_ephemeral = 0"
            ).fetchall()
        ]
        if custom_schedule_ids:
            schedule_placeholders = ",".join("?" for _ in custom_schedule_ids)
            connection.execute(
                f"UPDATE schedule_definitions SET status = 'archived', "
                f"next_run_at = NULL, version = version + 1, "
                f"updated_at = CURRENT_TIMESTAMP "
                f"WHERE id IN ({schedule_placeholders})",
                custom_schedule_ids,
            )
            connection.execute(
                f"UPDATE scheduled_jobs SET status = 'canceled', "
                f"version = version + 1, claim_token = NULL, "
                f"claim_expires_at = NULL, last_error_code = 'customization_reset', "
                f"last_error_detail = 'The custom schedule was archived by reset.', "
                f"updated_at = CURRENT_TIMESTAMP "
                f"WHERE schedule_definition_id IN ({schedule_placeholders}) "
                f"AND status IN ('pending', 'processing', 'retryable_failed')",
                custom_schedule_ids,
            )
            connection.execute(
                f"UPDATE background_jobs SET cancellation_requested = 1, "
                f"state = CASE WHEN state IN ('queued', 'retryable_failed') "
                f"THEN 'canceled' ELSE state END, "
                f"completed_at = CASE WHEN state IN ('queued', 'retryable_failed') "
                f"THEN CURRENT_TIMESTAMP ELSE completed_at END, "
                f"last_error_classification = CASE "
                f"WHEN state IN ('queued', 'retryable_failed') THEN 'canceled' "
                f"ELSE last_error_classification END, "
                f"last_error_code = CASE "
                f"WHEN state IN ('queued', 'retryable_failed') "
                f"THEN 'customization_reset' ELSE last_error_code END, "
                f"version = version + 1, updated_at = CURRENT_TIMESTAMP "
                f"WHERE schedule_occurrence_id IN ("
                f"SELECT occurrence_id FROM scheduled_jobs "
                f"WHERE schedule_definition_id IN ({schedule_placeholders})) "
                f"AND state IN ('queued', 'retryable_failed', 'claimed', 'running')",
                custom_schedule_ids,
            )
        connection.execute(
            """
            UPDATE background_jobs
            SET cancellation_requested = 1,
                state = CASE
                    WHEN state IN ('queued', 'retryable_failed') THEN 'canceled'
                    ELSE state
                END,
                completed_at = CASE
                    WHEN state IN ('queued', 'retryable_failed')
                    THEN CURRENT_TIMESTAMP ELSE completed_at
                END,
                last_error_classification = CASE
                    WHEN state IN ('queued', 'retryable_failed')
                    THEN 'canceled' ELSE last_error_classification
                END,
                last_error_code = CASE
                    WHEN state IN ('queued', 'retryable_failed')
                    THEN 'customization_reset' ELSE last_error_code
                END,
                version = version + 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE owner_type = 'extension'
              AND state IN ('queued', 'retryable_failed', 'claimed', 'running')
            """
        )
        connection.execute(
            """
            UPDATE offers
            SET is_archived = 1, is_active = 0, is_visible = 0,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE is_archived = 0
            """
        )
        connection.execute(
            """
            UPDATE products
            SET is_archived = 1, is_active = 0, is_visible = 0,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE is_archived = 0
            """
        )
        connection.execute(
            """
            UPDATE product_groups
            SET is_archived = 1, is_active = 0, is_visible = 0,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE is_system = 0 AND is_archived = 0
            """
        )
        connection.execute(
            """
            UPDATE promo_codes
            SET is_active = 0, is_archived = 1,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE (is_active = 1 OR is_archived = 0)
            """ + promo_coupon_exclusion
        )
        connection.execute("DELETE FROM settings WHERE key LIKE 'payment_provider.%'")
        connection.execute("DELETE FROM settings WHERE key GLOB 'event_reaction.*'")
        for table_name in extension_tables:
            escaped = table_name.replace('"', '""')
            connection.execute(f'DROP TABLE "{escaped}"')
        restore_stock_data(connection)
        from .db_locale import get_installation_locale
        for stock_group in stock_product_groups(get_installation_locale(connection)):
            connection.execute(
                """
                UPDATE product_groups
                SET name_json = ?, description_json = ?, media_file_id = NULL,
                    media_type = NULL, sort_order = ?, is_visible = 1,
                    is_active = 1, is_archived = 0, version = version + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE group_key = ? AND is_system = 1
                """,
                (
                    stock_group["name_json"],
                    stock_group["description_json"],
                    int(stock_group["sort_order"]),
                    stock_group["group_key"],
                ),
            )
        for stock in _STOCK_SCHEDULES:
            stock_row = connection.execute(
                "SELECT id FROM schedule_definitions WHERE schedule_key = ?",
                (stock["schedule_key"],),
            ).fetchone()
            if stock_row is None:
                raise RuntimeError("stock schedule restoration failed")
            stock_id = int(stock_row["id"])
            connection.execute(
                """
                UPDATE scheduled_jobs
                SET status = 'canceled', version = version + 1,
                    claim_token = NULL, claim_expires_at = NULL,
                    last_error_code = 'customization_reset',
                    last_error_detail = 'The stock schedule was restored by reset.',
                    updated_at = CURRENT_TIMESTAMP
                WHERE schedule_definition_id = ?
                  AND status IN ('pending', 'processing', 'retryable_failed')
                """,
                (stock_id,),
            )
            connection.execute(
                """
                UPDATE background_jobs
                SET cancellation_requested = 1,
                    state = CASE WHEN state IN ('queued', 'retryable_failed')
                        THEN 'canceled' ELSE state END,
                    completed_at = CASE WHEN state IN ('queued', 'retryable_failed')
                        THEN CURRENT_TIMESTAMP ELSE completed_at END,
                    last_error_classification = CASE
                        WHEN state IN ('queued', 'retryable_failed')
                        THEN 'canceled' ELSE last_error_classification END,
                    last_error_code = CASE
                        WHEN state IN ('queued', 'retryable_failed')
                        THEN 'customization_reset' ELSE last_error_code END,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE schedule_occurrence_id IN (
                    SELECT occurrence_id FROM scheduled_jobs
                    WHERE schedule_definition_id = ?
                ) AND state IN (
                    'queued', 'retryable_failed', 'claimed', 'running'
                )
                """,
                (stock_id,),
            )
            connection.execute(
                """
                UPDATE schedule_definitions
                SET owner_type = ?, owner_id = ?, is_system = 1,
                    is_ephemeral = 0, status = 'active',
                    schedule_type = ?, schedule_config_json = ?,
                    timezone = ?, misfire_policy = ?, target_type = ?,
                    target_config_json = ?, generation = generation + 1,
                    next_run_at = CURRENT_TIMESTAMP,
                    last_error_code = NULL, last_error_detail = NULL,
                    version = version + 1, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    stock["owner_type"],
                    stock["owner_id"],
                    stock["schedule_type"],
                    json.dumps(
                        stock["schedule_config"],
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    stock["timezone"],
                    stock["misfire_policy"],
                    stock["target_type"],
                    json.dumps(
                        stock["target_config"],
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    stock_id,
                ),
            )
        connection.execute(
            """
            INSERT INTO settings (key, value) VALUES ('custom_extensions_enabled', '0')
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """
        )
        connection.executemany(
            """
            INSERT INTO settings(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (
                ("catalog_enabled", "1"),
                ("catalog_manual_fulfillment", "0"),
                ("commerce_price_calculator", "core"),
                ("catalog_first_run_completed", "0"),
                ("base_currency", "RUB"),
                *(
                    (key, str(_DEFAULT_SETTINGS[key]))
                    for key in marketing_setting_keys
                ),
            ),
        )
        connection.execute(
            """
            UPDATE referral_levels SET is_enabled=0,
                reward_type='balance_percent', coefficient_bps=0,
                fixed_amount_minor=NULL, coupon_discount_percent=NULL,
                coupon_lifetime_seconds=NULL, access_scope_key=NULL,
                access_duration_seconds=NULL, access_uses=NULL,
                extension_policy_key=NULL, notify_recipient=1,
                configuration_json='{}', version=version+1,
                updated_at=CURRENT_TIMESTAMP
            """
        )
        connection.execute(
            "UPDATE broadcast_drafts SET status='archived', updated_at=CURRENT_TIMESTAMP "
            "WHERE status!='archived'"
        )
        connection.commit()
        return actions
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


__all__ = ["reset_customization_database"]
