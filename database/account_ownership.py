"""Core account ownership and terminal-identity persistence guards."""
# Audit authors remain historical identities. Ownership columns are explicit;
# a new Core owner table must extend this list and its coverage test.
OWNED_COLUMNS = {
    'orders': ('user_id',),
    'payment_intents': ('user_id',),
    'promo_redemptions': ('user_id',),
    'promo_link_visits': ('user_id',),
    'balance_operations': ('user_id',),
    'access_grants': ('user_id',),
    'usage_quotas': ('user_id',),
    'quota_operations': ('user_id',),
    'coupon_deliveries': ('recipient_user_id',),
    'referral_stats': ('beneficiary_user_id', 'referred_user_id'),
    'application_operations': ('actor_id',),
    'cart_operations': ('user_id',),
    'support_threads': ('user_id', 'assigned_admin_id'),
    'support_messages': ('sender_user_id', 'recipient_user_id'),
    'support_admin_notifications': ('admin_user_id',),
    'form_sessions': ('actor_user_id',),
    'workflow_runs': ('actor_user_id',),
    'interaction_sessions': ('actor_user_id',),
    'interaction_action_refs': ('actor_user_id',),
    'application_files': ('user_id',),
    'extension_file_links': ('user_id',),
    'managed_telegram_resources': ('owner_user_id',),
    'conversation_contexts': ('actor_user_id',),
    'resource_permissions': ('principal_user_id',),
    'schedule_definitions': ('created_by_user_id',),
    'broadcast_drafts': ('created_by_user_id',),
}



def retired_owner_guards(table, columns):
    """Identifiers come only from Core declarations or validated own schemas."""
    statements = []
    for column in columns:
        predicate = f'EXISTS (SELECT 1 FROM users WHERE id=NEW."{column}" AND merged_into_user_id IS NOT NULL)'
        for event in ('INSERT', f'UPDATE OF "{column}"'):
            suffix = 'insert' if event == 'INSERT' else 'update'
            statements.append(f'CREATE TRIGGER "{table}_{column}_retired_{suffix}" BEFORE {event} ON "{table}" '
                f"WHEN {predicate} BEGIN SELECT RAISE(ABORT, 'account identity has changed'); END;")
    return statements


CORE_RETIRED_OWNER_SQL = '\n'.join(statement for table, columns in {
    **OWNED_COLUMNS, 'carts': ('user_id',), 'account_credentials': ('user_id',),
    'user_roles': ('user_id',),
}.items() for statement in retired_owner_guards(table, columns))
