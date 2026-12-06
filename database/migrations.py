"""Final fresh-install schema and stock seed for the platform runtime."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from . import connection
from .connection import get_db
from .stock_pages import STOCK_PAGES as _STOCK_PAGES
from .stock_pages import get_stock_pages
from .db_locale import get_installation_locale
from localization import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES, normalize_locale, text as stock_text
from .web_schema import WEB_SCHEMA_SQL
from .account_ownership import CORE_RETIRED_OWNER_SQL
from .identity_catalog import (
    BUILTIN_ROLES,
    BUILTIN_ROLE_PERMISSIONS,
    CORE_PERMISSIONS,
)


logger = logging.getLogger(__name__)

LATEST_VERSION = 19

DEFAULT_BROADCAST_STYLE_PROFILE = {
    "schema_version": 1,
    "tone": "friendly_professional",
    "address": "polite_you",
    "emoji_level": "medium",
    "length": "compact",
    "headline": "emoji_bold",
    "paragraphs": "short",
    "cta": "direct_calm",
    "use_lists": True,
    "custom_instructions": "",
}


_SCHEMA_SQL = """
CREATE TABLE schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    merged_into_user_id INTEGER REFERENCES users(id) ON DELETE RESTRICT,
    telegram_id INTEGER UNIQUE CHECK (telegram_id IS NULL OR telegram_id > 0),
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    locale TEXT,
    timezone TEXT,
    referral_code TEXT,
    referred_by_user_id INTEGER REFERENCES users(id) ON DELETE RESTRICT,
    referral_bound_at TIMESTAMP,
    is_banned INTEGER NOT NULL DEFAULT 0 CHECK (is_banned IN (0, 1)),
    is_bot_blocked INTEGER NOT NULL DEFAULT 0 CHECK (is_bot_blocked IN (0, 1)),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_users_username ON users(username);
CREATE INDEX idx_users_access ON users(is_banned, is_bot_blocked);

CREATE TRIGGER merged_account_terminal BEFORE UPDATE ON users
WHEN OLD.merged_into_user_id IS NOT NULL AND (
    NEW.merged_into_user_id IS NOT OLD.merged_into_user_id OR NEW.is_banned != 1 OR NEW.telegram_id IS NOT NULL)
BEGIN SELECT RAISE(ABORT, 'merged account identity is terminal'); END;

CREATE TABLE pages (
    page_key TEXT PRIMARY KEY,
    guard_names TEXT NOT NULL DEFAULT '[]',
    hook_names TEXT NOT NULL DEFAULT '[]',
    access_policy TEXT NOT NULL DEFAULT '{}',
    updated_at TIMESTAMP
);

CREATE TABLE page_routes (
    route_key TEXT PRIMARY KEY,
    page_key TEXT NOT NULL,
    guard_names TEXT NOT NULL DEFAULT '[]',
    hook_names TEXT NOT NULL DEFAULT '[]',
    is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (page_key) REFERENCES pages(page_key) ON DELETE CASCADE
);

CREATE TABLE support_threads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    initiator_type TEXT NOT NULL CHECK (initiator_type IN ('user', 'admin')),
    initiator_admin_id INTEGER,
    assigned_admin_id INTEGER,
    order_id INTEGER REFERENCES orders(id) ON DELETE RESTRICT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_message_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (initiator_admin_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (assigned_admin_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX idx_support_threads_user ON support_threads(user_id, status);

CREATE TABLE support_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL,
    sender_type TEXT NOT NULL CHECK (sender_type IN ('user', 'admin')),
    sender_user_id INTEGER NOT NULL,
    recipient_user_id INTEGER,
    text_html TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (thread_id) REFERENCES support_threads(id) ON DELETE CASCADE,
    FOREIGN KEY (sender_user_id) REFERENCES users(id),
    FOREIGN KEY (recipient_user_id) REFERENCES users(id)
);

CREATE TABLE support_admin_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id INTEGER NOT NULL,
    admin_user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    card_message_id INTEGER,
    copy_message_id INTEGER,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (thread_id) REFERENCES support_threads(id) ON DELETE CASCADE,
    FOREIGN KEY (admin_user_id) REFERENCES users(id)
);

CREATE INDEX idx_support_notifications_thread
    ON support_admin_notifications(thread_id, is_active);

CREATE TABLE application_operations (
    namespace TEXT NOT NULL,
    actor_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    operation_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (namespace, actor_id, operation_key)
);

CREATE TABLE extension_storage (
    extension_id TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (extension_id, key)
);

CREATE TABLE extension_account_owners (
    table_name TEXT PRIMARY KEY,
    extension_id TEXT NOT NULL,
    owner_field TEXT NOT NULL
);

CREATE TABLE extension_schema_versions (
    extension_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE roles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_key TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    is_system INTEGER NOT NULL DEFAULT 1 CHECK (is_system IN (0, 1)),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    permission_key TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    is_system INTEGER NOT NULL DEFAULT 1 CHECK (is_system IN (0, 1)),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE role_permissions (
    role_id INTEGER NOT NULL,
    permission_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (role_id, permission_id),
    FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE,
    FOREIGN KEY (permission_id) REFERENCES permissions(id) ON DELETE CASCADE
);

CREATE TABLE user_roles (
    user_id INTEGER NOT NULL,
    role_id INTEGER NOT NULL,
    assigned_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, role_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE,
    FOREIGN KEY (assigned_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE managed_telegram_resources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_key TEXT NOT NULL UNIQUE,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL DEFAULT 0 CHECK (thread_id >= 0),
    resource_type TEXT NOT NULL
        CHECK (resource_type IN ('group', 'supergroup', 'channel', 'topic')),
    title TEXT,
    username TEXT,
    locale TEXT,
    timezone TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived', 'unavailable')),
    owner_user_id INTEGER NOT NULL,
    bound_by_user_id INTEGER NOT NULL,
    last_verified_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (chat_id, thread_id),
    CHECK (
        (resource_type = 'topic' AND thread_id > 0)
        OR (resource_type != 'topic' AND thread_id = 0)
    ),
    FOREIGN KEY (owner_user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (bound_by_user_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE INDEX idx_managed_resources_status
    ON managed_telegram_resources(status, resource_type);

CREATE TABLE conversation_contexts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL DEFAULT 0 CHECK (thread_id >= 0),
    chat_type TEXT NOT NULL
        CHECK (chat_type IN ('private', 'group', 'supergroup', 'channel', 'unknown')),
    managed_resource_id INTEGER,
    locale TEXT,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    locale_source TEXT NOT NULL DEFAULT 'unknown',
    timezone_source TEXT NOT NULL DEFAULT 'unknown',
    last_message_id INTEGER,
    last_event_type TEXT NOT NULL DEFAULT 'message'
        CHECK (last_event_type IN ('message', 'callback', 'other')),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (actor_user_id, chat_id, thread_id),
    FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (managed_resource_id)
        REFERENCES managed_telegram_resources(id) ON DELETE SET NULL
);

CREATE INDEX idx_conversation_contexts_chat
    ON conversation_contexts(chat_id, thread_id, updated_at);

CREATE TABLE resource_permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    resource_id INTEGER NOT NULL,
    permission_id INTEGER NOT NULL,
    principal_user_id INTEGER,
    principal_role_id INTEGER,
    scope_key TEXT NOT NULL DEFAULT '',
    granted_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        (principal_user_id IS NOT NULL AND principal_role_id IS NULL)
        OR (principal_user_id IS NULL AND principal_role_id IS NOT NULL)
    ),
    FOREIGN KEY (resource_id)
        REFERENCES managed_telegram_resources(id) ON DELETE CASCADE,
    FOREIGN KEY (permission_id) REFERENCES permissions(id) ON DELETE CASCADE,
    FOREIGN KEY (principal_user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (principal_role_id) REFERENCES roles(id) ON DELETE CASCADE,
    FOREIGN KEY (granted_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX uq_resource_permission_user
    ON resource_permissions(resource_id, permission_id, principal_user_id, scope_key)
    WHERE principal_user_id IS NOT NULL;

CREATE UNIQUE INDEX uq_resource_permission_role
    ON resource_permissions(resource_id, permission_id, principal_role_id, scope_key)
    WHERE principal_role_id IS NOT NULL;

CREATE TRIGGER users_assign_default_role
AFTER INSERT ON users
BEGIN
    INSERT OR IGNORE INTO user_roles(user_id, role_id)
    SELECT NEW.id, id FROM roles WHERE role_key = 'user';
END;

CREATE TABLE page_variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_key TEXT NOT NULL,
    locale TEXT NOT NULL,
    variant_key TEXT NOT NULL DEFAULT 'default',
    text_default TEXT NOT NULL DEFAULT '',
    image_default TEXT,
    media_type_default TEXT,
    buttons_default TEXT NOT NULL DEFAULT '[]',
    text_custom TEXT,
    image_custom TEXT,
    media_type_custom TEXT,
    buttons_custom TEXT,
    is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (page_key, locale, variant_key),
    FOREIGN KEY (page_key) REFERENCES pages(page_key) ON DELETE CASCADE,
    CHECK (media_type_default IS NULL OR media_type_default IN (
        'photo', 'video', 'animation', 'document'
    )),
    CHECK (media_type_custom IS NULL OR media_type_custom IN (
        'photo', 'video', 'animation', 'document'
    ))
);

CREATE INDEX idx_page_variants_lookup
    ON page_variants(page_key, locale, variant_key, is_enabled);

CREATE TABLE interaction_sessions (
    session_id TEXT PRIMARY KEY,
    scope_type TEXT NOT NULL
        CHECK (scope_type IN ('user_in_chat_topic', 'chat_topic')),
    scope_key TEXT NOT NULL,
    actor_user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL DEFAULT 0 CHECK (thread_id >= 0),
    owner_type TEXT NOT NULL CHECK (owner_type IN ('core', 'extension')),
    owner_id TEXT NOT NULL,
    interaction_key TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
    step TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}',
    history_json TEXT NOT NULL DEFAULT '[]',
    expected_input_json TEXT,
    allowed_actions_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN (
            'active', 'waiting', 'queued', 'completed', 'canceled',
            'expired', 'error'
        )),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    current_message_id INTEGER,
    expires_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX idx_interaction_sessions_scope
    ON interaction_sessions(scope_key, status, updated_at DESC);
CREATE INDEX idx_interaction_sessions_expiry
    ON interaction_sessions(status, expires_at);
CREATE UNIQUE INDEX uq_interaction_input_owner
    ON interaction_sessions(scope_key)
    WHERE status IN ('active', 'waiting') AND expected_input_json IS NOT NULL;

CREATE TABLE interaction_action_refs (
    token TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    session_version INTEGER NOT NULL CHECK (session_version > 0),
    actor_user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL DEFAULT 0 CHECK (thread_id >= 0),
    message_id INTEGER,
    action_key TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'consumed', 'revoked', 'expired')),
    expires_at TIMESTAMP NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    consumed_at TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES interaction_sessions(session_id)
        ON DELETE CASCADE,
    FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX idx_interaction_action_refs_session
    ON interaction_action_refs(session_id, status, created_at DESC);
CREATE INDEX idx_interaction_action_refs_expiry
    ON interaction_action_refs(status, expires_at);

CREATE TABLE forms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    form_key TEXT NOT NULL UNIQUE,
    owner_type TEXT NOT NULL DEFAULT 'core'
        CHECK (owner_type IN ('core', 'extension')),
    owner_id TEXT NOT NULL DEFAULT 'core.forms',
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'archived')),
    active_revision_id INTEGER,
    created_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (active_revision_id, id) REFERENCES form_revisions(id, form_id),
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE form_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    form_id INTEGER NOT NULL,
    revision_number INTEGER NOT NULL CHECK (revision_number > 0),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'published', 'superseded')),
    audience TEXT NOT NULL DEFAULT 'user'
        CHECK (audience IN ('user', 'admin', 'both')),
    title_json TEXT NOT NULL,
    description_json TEXT NOT NULL DEFAULT '{}',
    completion_text_json TEXT NOT NULL DEFAULT '{}',
    completion_page_key TEXT,
    notify_admins INTEGER NOT NULL DEFAULT 0 CHECK (notify_admins IN (0, 1)),
    schema_fingerprint TEXT,
    created_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at TIMESTAMP,
    UNIQUE (form_id, revision_number),
    UNIQUE (id, form_id),
    FOREIGN KEY (form_id) REFERENCES forms(id),
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX uq_form_draft_revision
    ON form_revisions(form_id) WHERE status = 'draft';
CREATE INDEX idx_form_revisions_form_status
    ON form_revisions(form_id, status, revision_number DESC);

CREATE TABLE form_fields (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    form_revision_id INTEGER NOT NULL,
    field_key TEXT NOT NULL,
    field_type TEXT NOT NULL CHECK (field_type IN (
        'text', 'textarea', 'number', 'date', 'datetime',
        'single_choice', 'multi_choice', 'document', 'photo',
        'video', 'audio', 'contact', 'location', 'confirmation'
    )),
    position INTEGER NOT NULL CHECK (position >= 0),
    label_json TEXT NOT NULL,
    help_text_json TEXT NOT NULL DEFAULT '{}',
    error_text_json TEXT NOT NULL DEFAULT '{}',
    is_required INTEGER NOT NULL DEFAULT 0 CHECK (is_required IN (0, 1)),
    min_length INTEGER CHECK (min_length IS NULL OR min_length >= 0),
    max_length INTEGER CHECK (max_length IS NULL OR max_length >= 0),
    min_value TEXT,
    max_value TEXT,
    options_json TEXT NOT NULL DEFAULT '[]',
    allowed_media_types_json TEXT NOT NULL DEFAULT '[]',
    validation_pattern TEXT,
    allow_back INTEGER NOT NULL DEFAULT 1 CHECK (allow_back IN (0, 1)),
    allow_cancel INTEGER NOT NULL DEFAULT 1 CHECK (allow_cancel IN (0, 1)),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (form_revision_id, field_key),
    UNIQUE (form_revision_id, position),
    UNIQUE (id, form_revision_id),
    FOREIGN KEY (form_revision_id) REFERENCES form_revisions(id)
);

CREATE INDEX idx_form_fields_revision_position
    ON form_fields(form_revision_id, position, id);

CREATE TABLE form_sessions (
    form_session_id TEXT PRIMARY KEY,
    form_id INTEGER NOT NULL,
    form_revision_id INTEGER NOT NULL,
    interaction_session_id TEXT UNIQUE,
    actor_user_id INTEGER NOT NULL,
    execution_json TEXT NOT NULL,
    chat_id INTEGER,
    thread_id INTEGER NOT NULL DEFAULT 0 CHECK (thread_id >= 0),
    started_by TEXT NOT NULL DEFAULT 'user'
        CHECK (started_by IN ('user', 'admin', 'workflow', 'event', 'extension')),
    order_id INTEGER REFERENCES orders(id) ON DELETE RESTRICT,
    order_item_id INTEGER REFERENCES order_items(id) ON DELETE RESTRICT,
    workflow_run_id TEXT,
    workflow_step_key TEXT,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'queued', 'completed', 'canceled', 'expired', 'error')),
    termination_reason TEXT CHECK (
        termination_reason IS NULL OR termination_reason IN (
            'configuration_changed', 'workflow_configuration_changed'
        )
    ),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    last_answer_interaction_version INTEGER
        CHECK (last_answer_interaction_version IS NULL OR last_answer_interaction_version > 0),
    completion_event_id TEXT UNIQUE,
    expires_at TIMESTAMP NOT NULL DEFAULT (datetime('now', '+7 days')),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    UNIQUE (form_session_id, form_revision_id),
    FOREIGN KEY (form_id) REFERENCES forms(id),
    FOREIGN KEY (form_revision_id, form_id)
        REFERENCES form_revisions(id, form_id),
    FOREIGN KEY (interaction_session_id)
        REFERENCES interaction_sessions(session_id),
    FOREIGN KEY (actor_user_id) REFERENCES users(id)
);

CREATE INDEX idx_form_sessions_actor_status
    ON form_sessions(actor_user_id, status, updated_at DESC);
CREATE INDEX idx_form_sessions_form_status
    ON form_sessions(form_id, status, updated_at DESC);
CREATE INDEX idx_form_sessions_expiry
    ON form_sessions(status, expires_at);

CREATE TABLE form_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    form_session_id TEXT NOT NULL,
    form_revision_id INTEGER NOT NULL,
    form_field_id INTEGER NOT NULL,
    field_key TEXT NOT NULL,
    answer_version INTEGER NOT NULL CHECK (answer_version > 0),
    answer_kind TEXT NOT NULL CHECK (answer_kind IN (
        'text', 'number', 'date', 'datetime', 'choice', 'choices',
        'media', 'contact', 'location', 'confirmation'
    )),
    value_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (form_session_id, field_key),
    FOREIGN KEY (form_session_id, form_revision_id)
        REFERENCES form_sessions(form_session_id, form_revision_id),
    FOREIGN KEY (form_field_id, form_revision_id)
        REFERENCES form_fields(id, form_revision_id)
);

CREATE INDEX idx_form_answers_session
    ON form_answers(form_session_id, form_field_id);

CREATE TABLE application_files (
    file_id TEXT PRIMARY KEY CHECK (length(file_id) = 32 AND file_id NOT GLOB '*[^a-f0-9]*'),
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    media_type TEXT NOT NULL CHECK (media_type IN ('photo', 'video', 'audio', 'document')),
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL CHECK (size_bytes BETWEEN 1 AND 20971520),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    unclaimed_since TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_application_files_unclaimed ON application_files(unclaimed_since);
CREATE TRIGGER application_file_immutable BEFORE UPDATE OF file_id, media_type, file_name, mime_type, size_bytes, sha256, created_at ON application_files
BEGIN
    SELECT RAISE(ABORT, 'file content and ownership are immutable');
END;

CREATE TABLE support_message_files (
    message_id INTEGER NOT NULL REFERENCES support_messages(id) ON DELETE RESTRICT,
    file_id TEXT NOT NULL REFERENCES application_files(file_id) ON DELETE RESTRICT,
    position INTEGER NOT NULL CHECK (position BETWEEN 0 AND 9),
    PRIMARY KEY (message_id, file_id),
    UNIQUE (message_id, position)
);
CREATE TRIGGER support_file_owner BEFORE INSERT ON support_message_files
WHEN NOT EXISTS (SELECT 1 FROM support_messages AS message JOIN application_files AS file
    ON file.user_id = message.sender_user_id WHERE message.id = NEW.message_id AND file.file_id = NEW.file_id)
BEGIN
    SELECT RAISE(ABORT, 'support attachment must belong to its sender');
END;

CREATE TABLE workflow_run_files (
    run_id TEXT NOT NULL,
    step_key TEXT NOT NULL,
    file_id TEXT NOT NULL REFERENCES application_files(file_id) ON DELETE RESTRICT,
    PRIMARY KEY (run_id, step_key),
    FOREIGN KEY (run_id, step_key) REFERENCES workflow_step_runs(workflow_run_id, step_key) ON DELETE RESTRICT
);
CREATE TRIGGER workflow_file_owner BEFORE INSERT ON workflow_run_files
WHEN NOT EXISTS (SELECT 1 FROM workflow_runs AS run JOIN application_files AS file
    ON file.user_id=run.actor_user_id WHERE run.run_id=NEW.run_id AND file.file_id=NEW.file_id)
BEGIN
    SELECT RAISE(ABORT, 'workflow file must belong to its account');
END;

CREATE TABLE extension_file_links (
    extension_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    record_id TEXT NOT NULL,
    owner_field TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    file_id TEXT NOT NULL REFERENCES application_files(file_id) ON DELETE RESTRICT,
    admin_permission TEXT,
    PRIMARY KEY (extension_id, table_name, record_id, file_id)
);
CREATE TRIGGER extension_file_owner BEFORE INSERT ON extension_file_links
WHEN NOT EXISTS (SELECT 1 FROM application_files WHERE file_id = NEW.file_id AND user_id = NEW.user_id)
BEGIN
    SELECT RAISE(ABORT, 'extension attachment must belong to its account');
END;

CREATE TABLE form_attachments (
    attachment_id TEXT PRIMARY KEY REFERENCES application_files(file_id) ON DELETE CASCADE,
    form_session_id TEXT NOT NULL REFERENCES form_sessions(form_session_id) ON DELETE RESTRICT,
    field_key TEXT NOT NULL,
    answer_version INTEGER NOT NULL CHECK (answer_version > 0),
    bound_answer_id INTEGER REFERENCES form_answers(id) ON DELETE RESTRICT,
    bound_at TIMESTAMP
);
CREATE UNIQUE INDEX idx_form_attachments_answer ON form_attachments(bound_answer_id) WHERE bound_answer_id IS NOT NULL;
CREATE TRIGGER form_attachment_owner BEFORE INSERT ON form_attachments
WHEN NOT EXISTS (SELECT 1 FROM form_sessions AS session JOIN form_fields AS field
    ON field.form_revision_id = session.form_revision_id AND field.field_key = NEW.field_key
    JOIN application_files AS file ON file.file_id = NEW.attachment_id
    WHERE session.form_session_id = NEW.form_session_id AND session.actor_user_id = file.user_id
      AND field.field_type IN ('photo', 'video', 'audio', 'document'))
BEGIN
    SELECT RAISE(ABORT, 'attachment must belong to a form field');
END;
CREATE TRIGGER form_attachment_answer BEFORE UPDATE OF bound_answer_id ON form_attachments
WHEN NEW.bound_answer_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM form_answers AS answer
    WHERE answer.id = NEW.bound_answer_id AND answer.form_session_id = NEW.form_session_id
      AND answer.field_key = NEW.field_key AND answer.answer_version = NEW.answer_version
      AND json_extract(answer.value_json, '$.reference.provider') = 'core'
      AND json_extract(answer.value_json, '$.reference.token') = NEW.attachment_id)
BEGIN
    SELECT RAISE(ABORT, 'attachment must match the saved answer version');
END;
CREATE TRIGGER form_attachment_identity BEFORE UPDATE OF attachment_id, form_session_id,
    field_key, answer_version ON form_attachments
BEGIN
    SELECT RAISE(ABORT, 'attachment content and ownership are immutable');
END;
CREATE TRIGGER form_attachment_bound_delete BEFORE DELETE ON form_attachments WHEN OLD.bound_answer_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'bound attachment is business history');
END;

CREATE TRIGGER form_revision_immutable_after_publish
BEFORE UPDATE ON form_revisions
WHEN OLD.status != 'draft' AND (
    NEW.form_id IS NOT OLD.form_id OR
    NEW.revision_number IS NOT OLD.revision_number OR
    NEW.audience IS NOT OLD.audience OR
    NEW.title_json IS NOT OLD.title_json OR
    NEW.description_json IS NOT OLD.description_json OR
    NEW.completion_text_json IS NOT OLD.completion_text_json OR
    NEW.completion_page_key IS NOT OLD.completion_page_key OR
    NEW.notify_admins IS NOT OLD.notify_admins OR
    NEW.schema_fingerprint IS NOT OLD.schema_fingerprint
)
BEGIN
    SELECT RAISE(ABORT, 'published form revision is immutable');
END;

CREATE TRIGGER form_revision_status_transition
BEFORE UPDATE OF status ON form_revisions
WHEN NOT (
    NEW.status = OLD.status OR
    (
        OLD.status = 'draft' AND NEW.status = 'published'
        AND NEW.schema_fingerprint IS NOT NULL
        AND NEW.published_at IS NOT NULL
    ) OR
    (OLD.status = 'published' AND NEW.status = 'superseded')
)
BEGIN
    SELECT RAISE(ABORT, 'invalid form revision status transition');
END;

CREATE TRIGGER form_revision_delete_draft_only
BEFORE DELETE ON form_revisions
WHEN OLD.status != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'published form revision is immutable');
END;

CREATE TRIGGER form_field_insert_draft_only
BEFORE INSERT ON form_fields
WHEN (SELECT status FROM form_revisions WHERE id = NEW.form_revision_id) != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'form fields require a draft revision');
END;

CREATE TRIGGER form_field_update_draft_only
BEFORE UPDATE ON form_fields
WHEN (SELECT status FROM form_revisions WHERE id = OLD.form_revision_id) != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'published form fields are immutable');
END;

CREATE TRIGGER form_field_delete_draft_only
BEFORE DELETE ON form_fields
WHEN (SELECT status FROM form_revisions WHERE id = OLD.form_revision_id) != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'published form fields are immutable');
END;

CREATE TABLE domain_event_outbox (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    contract_version INTEGER NOT NULL CHECK (contract_version > 0),
    occurred_at TIMESTAMP NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN (
        'telegram', 'domain', 'payment', 'form', 'workflow',
        'scheduler', 'job', 'webhook', 'extension', 'admin'
    )),
    actor_json TEXT NOT NULL DEFAULT '{}',
    chat_json TEXT NOT NULL DEFAULT '{}',
    subject_json TEXT NOT NULL DEFAULT '{}',
    correlation_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'processing', 'delivered',
        'retryable_failed', 'terminal_failed'
    )),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    claim_token TEXT,
    claimed_at TIMESTAMP,
    last_error_code TEXT,
    last_error_detail TEXT,
    delivered_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (event_type, idempotency_key)
);

CREATE INDEX idx_domain_event_outbox_ready
    ON domain_event_outbox(status, available_at, occurred_at);
CREATE INDEX idx_domain_event_outbox_correlation
    ON domain_event_outbox(correlation_id, occurred_at);

CREATE TABLE domain_event_inbox (
    inbox_id TEXT PRIMARY KEY,
    source_key TEXT NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    contract_version INTEGER NOT NULL CHECK (contract_version > 0),
    occurred_at TIMESTAMP NOT NULL,
    source_type TEXT NOT NULL CHECK (source_type IN (
        'telegram', 'domain', 'payment', 'form', 'workflow',
        'scheduler', 'job', 'webhook', 'extension', 'admin'
    )),
    actor_json TEXT NOT NULL DEFAULT '{}',
    chat_json TEXT NOT NULL DEFAULT '{}',
    subject_json TEXT NOT NULL DEFAULT '{}',
    correlation_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'processing', 'delivered',
        'retryable_failed', 'terminal_failed'
    )),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    claim_token TEXT,
    claimed_at TIMESTAMP,
    last_error_code TEXT,
    last_error_detail TEXT,
    delivered_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_key, event_id),
    UNIQUE (source_key, event_type, idempotency_key)
);

CREATE INDEX idx_domain_event_inbox_ready
    ON domain_event_inbox(status, available_at, occurred_at);
CREATE INDEX idx_domain_event_inbox_correlation
    ON domain_event_inbox(correlation_id, occurred_at);

CREATE TABLE domain_event_deliveries (
    delivery_id TEXT PRIMARY KEY,
    event_origin TEXT NOT NULL CHECK (event_origin IN ('outbox', 'inbox')),
    event_id TEXT NOT NULL,
    consumer_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'processing', 'delivered', 'skipped',
        'retryable_failed', 'terminal_failed'
    )),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    claim_token TEXT,
    claimed_at TIMESTAMP,
    last_error_code TEXT,
    last_error_detail TEXT,
    delivered_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (event_origin, event_id, consumer_key)
);

CREATE INDEX idx_domain_event_deliveries_ready
    ON domain_event_deliveries(status, available_at, event_origin, event_id);
CREATE INDEX idx_domain_event_deliveries_event
    ON domain_event_deliveries(event_origin, event_id, consumer_key);

CREATE TABLE workflows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_key TEXT NOT NULL UNIQUE,
    owner_type TEXT NOT NULL DEFAULT 'core'
        CHECK (owner_type IN ('core', 'extension')),
    owner_id TEXT NOT NULL DEFAULT 'core.workflows',
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'active', 'archived')),
    active_revision_id INTEGER,
    created_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (active_revision_id, id)
        REFERENCES workflow_revisions(id, workflow_id),
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE workflow_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id INTEGER NOT NULL,
    revision_number INTEGER NOT NULL CHECK (revision_number > 0),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'published', 'superseded')),
    audience TEXT NOT NULL DEFAULT 'user'
        CHECK (audience IN ('user', 'admin', 'both')),
    title_json TEXT NOT NULL,
    description_json TEXT NOT NULL DEFAULT '{}',
    trigger_type TEXT NOT NULL DEFAULT 'manual' CHECK (trigger_type IN (
        'manual', 'telegram_action', 'form_completed', 'payment_confirmation',
        'event', 'schedule', 'background_job'
    )),
    trigger_config_json TEXT NOT NULL DEFAULT '{}',
    schema_fingerprint TEXT,
    created_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at TIMESTAMP,
    UNIQUE (workflow_id, revision_number),
    UNIQUE (id, workflow_id),
    FOREIGN KEY (workflow_id) REFERENCES workflows(id),
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX uq_workflow_draft_revision
    ON workflow_revisions(workflow_id) WHERE status = 'draft';
CREATE INDEX idx_workflow_revisions_status
    ON workflow_revisions(workflow_id, status, revision_number DESC);
CREATE INDEX idx_workflow_revisions_trigger
    ON workflow_revisions(trigger_type, status, workflow_id);

CREATE TABLE workflow_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_revision_id INTEGER NOT NULL,
    step_key TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    action_type TEXT NOT NULL CHECK (action_type IN (
        'show_page',
        'send_generated_file', 'start_form', 'notify_admin', 'await_admin',
        'await_user', 'emit_event', 'grant_access', 'revoke_access',
        'consume_quota', 'ensure_initial_quota', 'schedule_workflow', 'enqueue_job',
        'complete_subject', 'extension_action'
    )),
    action_config_json TEXT NOT NULL DEFAULT '{}',
    condition_json TEXT,
    next_step_key TEXT,
    false_step_key TEXT,
    failure_step_key TEXT,
    max_attempts INTEGER NOT NULL DEFAULT 3
        CHECK (max_attempts BETWEEN 1 AND 20),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (workflow_revision_id, step_key),
    UNIQUE (workflow_revision_id, position),
    UNIQUE (id, workflow_revision_id),
    FOREIGN KEY (workflow_revision_id) REFERENCES workflow_revisions(id)
);

CREATE INDEX idx_workflow_steps_revision_position
    ON workflow_steps(workflow_revision_id, position, id);

CREATE TABLE workflow_runs (
    run_id TEXT PRIMARY KEY,
    workflow_id INTEGER NOT NULL,
    workflow_revision_id INTEGER NOT NULL,
    trigger_type TEXT NOT NULL,
    trigger_event_id TEXT,
    actor_user_id INTEGER,
    actor_json TEXT NOT NULL DEFAULT '{}',
    chat_id INTEGER,
    thread_id INTEGER NOT NULL DEFAULT 0 CHECK (thread_id >= 0),
    chat_json TEXT NOT NULL DEFAULT '{}',
    subject_type TEXT NOT NULL DEFAULT 'none' CHECK (subject_type IN (
        'none', 'order', 'order_item', 'user', 'resource', 'form_session',
        'access_grant', 'job', 'extension', 'bounded'
    )),
    subject_key TEXT,
    subject_json TEXT NOT NULL DEFAULT '{}',
    context_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN (
        'queued', 'running', 'awaiting_user', 'awaiting_admin',
        'awaiting_external', 'completed', 'failed', 'canceled'
    )),
    current_step_key TEXT,
    interaction_session_id TEXT,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    correlation_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    available_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    claim_token TEXT,
    claim_expires_at TIMESTAMP,
    last_error_code TEXT,
    last_error_detail TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    UNIQUE (workflow_id, idempotency_key),
    UNIQUE (run_id, workflow_revision_id),
    FOREIGN KEY (workflow_id) REFERENCES workflows(id),
    FOREIGN KEY (workflow_revision_id, workflow_id)
        REFERENCES workflow_revisions(id, workflow_id),
    FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL,
    FOREIGN KEY (interaction_session_id)
        REFERENCES interaction_sessions(session_id) ON DELETE SET NULL
);

CREATE INDEX idx_workflow_runs_ready
    ON workflow_runs(status, available_at, created_at);
CREATE INDEX idx_workflow_runs_actor
    ON workflow_runs(actor_user_id, status, updated_at DESC);
CREATE INDEX idx_workflow_runs_correlation
    ON workflow_runs(correlation_id, created_at);

CREATE TABLE workflow_step_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_run_id TEXT NOT NULL,
    workflow_revision_id INTEGER NOT NULL,
    workflow_step_id INTEGER NOT NULL,
    step_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'running', 'awaiting_user', 'awaiting_admin',
        'awaiting_external', 'completed', 'retryable_failed',
        'terminal_failed', 'skipped', 'canceled'
    )),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    idempotency_key TEXT NOT NULL,
    next_step_key TEXT,
    result_json TEXT NOT NULL DEFAULT '{}',
    last_error_code TEXT,
    last_error_detail TEXT,
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (workflow_run_id, step_key),
    UNIQUE (idempotency_key),
    FOREIGN KEY (workflow_run_id, workflow_revision_id)
        REFERENCES workflow_runs(run_id, workflow_revision_id),
    FOREIGN KEY (workflow_step_id, workflow_revision_id)
        REFERENCES workflow_steps(id, workflow_revision_id)
);

CREATE INDEX idx_workflow_step_runs_run
    ON workflow_step_runs(workflow_run_id, status, id);
CREATE INDEX idx_workflow_step_runs_status
    ON workflow_step_runs(status, updated_at);

CREATE INDEX idx_form_sessions_workflow
    ON form_sessions(workflow_run_id, workflow_step_key, status);

CREATE TRIGGER workflow_revision_immutable_after_publish
BEFORE UPDATE ON workflow_revisions
WHEN OLD.status != 'draft' AND (
    NEW.workflow_id IS NOT OLD.workflow_id OR
    NEW.revision_number IS NOT OLD.revision_number OR
    NEW.audience IS NOT OLD.audience OR
    NEW.title_json IS NOT OLD.title_json OR
    NEW.description_json IS NOT OLD.description_json OR
    NEW.trigger_type IS NOT OLD.trigger_type OR
    NEW.trigger_config_json IS NOT OLD.trigger_config_json OR
    NEW.schema_fingerprint IS NOT OLD.schema_fingerprint
)
BEGIN
    SELECT RAISE(ABORT, 'published workflow revision is immutable');
END;

CREATE TRIGGER workflow_revision_status_transition
BEFORE UPDATE OF status ON workflow_revisions
WHEN NOT (
    NEW.status = OLD.status OR
    (
        OLD.status = 'draft' AND NEW.status = 'published'
        AND NEW.schema_fingerprint IS NOT NULL
        AND NEW.published_at IS NOT NULL
    ) OR
    (OLD.status = 'published' AND NEW.status = 'superseded')
)
BEGIN
    SELECT RAISE(ABORT, 'invalid workflow revision status transition');
END;

CREATE TRIGGER workflow_revision_delete_draft_only
BEFORE DELETE ON workflow_revisions
WHEN OLD.status != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'published workflow revision is immutable');
END;

CREATE TRIGGER workflow_step_insert_draft_only
BEFORE INSERT ON workflow_steps
WHEN (SELECT status FROM workflow_revisions WHERE id = NEW.workflow_revision_id) != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'workflow steps require a draft revision');
END;

CREATE TRIGGER workflow_step_update_draft_only
BEFORE UPDATE ON workflow_steps
WHEN (SELECT status FROM workflow_revisions WHERE id = OLD.workflow_revision_id) != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'published workflow steps are immutable');
END;

CREATE TRIGGER workflow_step_delete_draft_only
BEFORE DELETE ON workflow_steps
WHEN (SELECT status FROM workflow_revisions WHERE id = OLD.workflow_revision_id) != 'draft'
BEGIN
    SELECT RAISE(ABORT, 'published workflow steps are immutable');
END;

CREATE TRIGGER form_session_workflow_link_insert
BEFORE INSERT ON form_sessions
WHEN (
    (NEW.workflow_run_id IS NULL) != (NEW.workflow_step_key IS NULL)
) OR (
    NEW.workflow_run_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM workflow_step_runs
        WHERE workflow_run_id = NEW.workflow_run_id
          AND step_key = NEW.workflow_step_key
    )
)
BEGIN
    SELECT RAISE(ABORT, 'form workflow link is invalid');
END;

CREATE TRIGGER form_session_workflow_link_update
BEFORE UPDATE OF workflow_run_id, workflow_step_key ON form_sessions
WHEN (
    (NEW.workflow_run_id IS NULL) != (NEW.workflow_step_key IS NULL)
) OR (
    NEW.workflow_run_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM workflow_step_runs
        WHERE workflow_run_id = NEW.workflow_run_id
          AND step_key = NEW.workflow_step_key
    )
)
BEGIN
    SELECT RAISE(ABORT, 'form workflow link is invalid');
END;

CREATE TABLE schedule_definitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_key TEXT NOT NULL UNIQUE,
    owner_type TEXT NOT NULL DEFAULT 'core'
        CHECK (owner_type IN ('core', 'extension')),
    owner_id TEXT NOT NULL DEFAULT 'core.scheduler',
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0, 1)),
    is_ephemeral INTEGER NOT NULL DEFAULT 0 CHECK (is_ephemeral IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
        'active', 'paused', 'completed', 'archived', 'error'
    )),
    schedule_type TEXT NOT NULL CHECK (schedule_type IN (
        'once', 'delay', 'interval', 'cron'
    )),
    schedule_config_json TEXT NOT NULL DEFAULT '{}',
    timezone TEXT NOT NULL DEFAULT 'UTC',
    misfire_policy TEXT NOT NULL DEFAULT 'coalesce'
        CHECK (misfire_policy IN ('coalesce', 'catch_up')),
    target_type TEXT NOT NULL CHECK (target_type IN (
        'workflow', 'job', 'event'
    )),
    target_config_json TEXT NOT NULL DEFAULT '{}',
    generation INTEGER NOT NULL DEFAULT 1 CHECK (generation > 0),
    next_run_at TIMESTAMP,
    last_scheduled_at TIMESTAMP,
    last_error_code TEXT,
    last_error_detail TEXT,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_by_user_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX idx_schedule_definitions_due
    ON schedule_definitions(status, next_run_at, id);
CREATE INDEX idx_schedule_definitions_owner
    ON schedule_definitions(owner_type, owner_id, status, schedule_key);

CREATE TABLE scheduled_jobs (
    occurrence_id TEXT PRIMARY KEY,
    schedule_definition_id INTEGER NOT NULL,
    schedule_generation INTEGER NOT NULL CHECK (schedule_generation > 0),
    scheduled_for TIMESTAMP NOT NULL,
    is_catch_up INTEGER NOT NULL DEFAULT 0 CHECK (is_catch_up IN (0, 1)),
    target_type TEXT NOT NULL CHECK (target_type IN (
        'workflow', 'job', 'event'
    )),
    target_config_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'processing', 'dispatched',
        'retryable_failed', 'terminal_failed', 'canceled'
    )),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    claim_token TEXT,
    claim_expires_at TIMESTAMP,
    trigger_event_id TEXT,
    background_job_id TEXT,
    last_error_code TEXT,
    last_error_detail TEXT,
    dispatched_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (schedule_definition_id) REFERENCES schedule_definitions(id)
);

CREATE INDEX idx_scheduled_jobs_ready
    ON scheduled_jobs(status, available_at, scheduled_for);
CREATE INDEX idx_scheduled_jobs_definition
    ON scheduled_jobs(schedule_definition_id, status, scheduled_for DESC);

CREATE TABLE background_jobs (
    job_id TEXT PRIMARY KEY,
    owner_type TEXT NOT NULL DEFAULT 'core'
        CHECK (owner_type IN ('core', 'extension')),
    owner_id TEXT NOT NULL,
    job_type TEXT NOT NULL,
    payload_version INTEGER NOT NULL DEFAULT 1 CHECK (payload_version > 0),
    execution_json TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN (
        'queued', 'claimed', 'running', 'completed',
        'retryable_failed', 'terminal_failed', 'canceled'
    )),
    priority INTEGER NOT NULL DEFAULT 0 CHECK (priority BETWEEN -100 AND 100),
    idempotency_key TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 20),
    initial_max_attempts INTEGER NOT NULL CHECK (initial_max_attempts BETWEEN 1 AND 20),
    next_attempt_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    timeout_seconds INTEGER NOT NULL DEFAULT 300
        CHECK (timeout_seconds BETWEEN 1 AND 86400),
    owner_concurrency_limit INTEGER NOT NULL DEFAULT 1
        CHECK (owner_concurrency_limit BETWEEN 1 AND 32),
    heartbeat_at TIMESTAMP,
    progress_percent INTEGER NOT NULL DEFAULT 0
        CHECK (progress_percent BETWEEN 0 AND 100),
    progress_message TEXT,
    cancellation_requested INTEGER NOT NULL DEFAULT 0
        CHECK (cancellation_requested IN (0, 1)),
    correlation_id TEXT NOT NULL,
    workflow_run_id TEXT,
    workflow_step_key TEXT,
    schedule_occurrence_id TEXT,
    result_reference_json TEXT NOT NULL DEFAULT '{}',
    last_error_classification TEXT CHECK (last_error_classification IN (
        'retryable', 'terminal', 'canceled', 'timeout',
        'ambiguous_external_effect'
    )),
    last_error_code TEXT,
    last_error_detail TEXT,
    worker_id TEXT,
    claim_token TEXT,
    claim_expires_at TIMESTAMP,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    UNIQUE (owner_type, owner_id, job_type, idempotency_key),
    FOREIGN KEY (workflow_run_id, workflow_step_key)
        REFERENCES workflow_step_runs(workflow_run_id, step_key),
    FOREIGN KEY (schedule_occurrence_id)
        REFERENCES scheduled_jobs(occurrence_id),
    CHECK ((workflow_run_id IS NULL) = (workflow_step_key IS NULL))
);

CREATE INDEX idx_background_jobs_ready
    ON background_jobs(state, next_attempt_at, priority DESC, created_at);
CREATE INDEX idx_background_jobs_owner_busy
    ON background_jobs(owner_type, owner_id, state, heartbeat_at);
CREATE INDEX idx_background_jobs_workflow
    ON background_jobs(workflow_run_id, workflow_step_key, state);
CREATE INDEX idx_background_jobs_correlation
    ON background_jobs(correlation_id, created_at);
CREATE INDEX idx_background_jobs_schedule
    ON background_jobs(schedule_occurrence_id, state);

CREATE TABLE background_job_attempts (
    attempt_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL CHECK (attempt_number > 0),
    worker_id TEXT NOT NULL,
    claim_token TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'claimed' CHECK (status IN (
        'claimed', 'running', 'completed', 'retryable_failed',
        'terminal_failed', 'canceled', 'timed_out', 'lost'
    )),
    started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    heartbeat_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    progress_percent INTEGER NOT NULL DEFAULT 0
        CHECK (progress_percent BETWEEN 0 AND 100),
    progress_message TEXT,
    error_classification TEXT CHECK (error_classification IN (
        'retryable', 'terminal', 'canceled', 'timeout',
        'ambiguous_external_effect'
    )),
    error_code TEXT,
    error_detail TEXT,
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    UNIQUE (job_id, attempt_number),
    FOREIGN KEY (job_id) REFERENCES background_jobs(job_id)
);

CREATE INDEX idx_background_job_attempts_job
    ON background_job_attempts(job_id, attempt_number DESC);
CREATE INDEX idx_background_job_attempts_status
    ON background_job_attempts(status, heartbeat_at);

CREATE TABLE extension_installation_state (
    extension_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    version TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('file', 'package')),
    entry_point TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'enabled' CHECK (status IN (
        'installed', 'enabled', 'disabled', 'pending', 'failed',
        'rollback_required', 'uninstalled'
    )),
    active_fingerprint TEXT NOT NULL DEFAULT '',
    candidate_fingerprint TEXT NOT NULL DEFAULT '',
    rollback_snapshot TEXT NOT NULL DEFAULT '',
    schema_version INTEGER NOT NULL DEFAULT 0 CHECK (schema_version >= 0),
    health_status TEXT NOT NULL DEFAULT 'unknown' CHECK (health_status IN (
        'unknown', 'healthy', 'degraded', 'failed'
    )),
    last_error_code TEXT,
    last_error_detail TEXT,
    restart_required INTEGER NOT NULL DEFAULT 0
        CHECK (restart_required IN (0, 1)),
    installed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    activated_at TIMESTAMP,
    last_loaded_at TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_extension_installation_status
    ON extension_installation_state(status, health_status, extension_id);

CREATE TABLE extension_core_operations (
    operation_id TEXT PRIMARY KEY,
    extension_id TEXT NOT NULL,
    capability TEXT NOT NULL,
    operation_type TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    resource_id INTEGER,
    message_id INTEGER CHECK (message_id IS NULL OR message_id > 0),
    correlation_id TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    request_json TEXT NOT NULL DEFAULT '{}',
    retry_policy TEXT NOT NULL DEFAULT 'manual' CHECK (retry_policy IN (
        'manual', 'duplicate_ok', 'idempotent', 'read_only'
    )),
    effect_started_at TIMESTAMP,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'succeeded', 'retryable_failed', 'terminal_failed', 'unknown'
    )),
    result_json TEXT NOT NULL DEFAULT '{}',
    error_classification TEXT,
    error_code TEXT,
    error_detail TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    claim_token TEXT,
    claim_expires_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    UNIQUE (extension_id, operation_type, idempotency_key),
    FOREIGN KEY (extension_id)
        REFERENCES extension_installation_state(extension_id) ON DELETE CASCADE,
    FOREIGN KEY (resource_id)
        REFERENCES managed_telegram_resources(id) ON DELETE SET NULL
);

CREATE INDEX idx_extension_core_operations_status
    ON extension_core_operations(status, updated_at);
CREATE INDEX idx_extension_core_operations_extension
    ON extension_core_operations(extension_id, created_at DESC);
CREATE INDEX idx_extension_core_operations_message
    ON extension_core_operations(extension_id, resource_id, message_id, status);

CREATE TABLE extension_secrets (
    extension_id TEXT NOT NULL,
    key TEXT NOT NULL,
    salt BLOB NOT NULL,
    nonce BLOB NOT NULL,
    ciphertext BLOB NOT NULL,
    authentication_tag BLOB NOT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (extension_id, key),
    FOREIGN KEY (extension_id)
        REFERENCES extension_installation_state(extension_id) ON DELETE CASCADE
);

CREATE TABLE product_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_key TEXT NOT NULL UNIQUE,
    name_json TEXT NOT NULL,
    description_json TEXT NOT NULL DEFAULT '{}',
    media_file_id TEXT,
    media_type TEXT CHECK (
        media_type IS NULL OR media_type IN ('photo', 'video', 'animation', 'document')
    ),
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_visible INTEGER NOT NULL DEFAULT 1 CHECK (is_visible IN (0, 1)),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    is_system INTEGER NOT NULL DEFAULT 0 CHECK (is_system IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        (media_file_id IS NULL AND media_type IS NULL)
        OR (media_file_id IS NOT NULL AND media_type IS NOT NULL)
    ),
    CHECK (is_archived = 0 OR (is_active = 0 AND is_visible = 0))
);

CREATE INDEX idx_product_groups_catalog
    ON product_groups(is_archived, is_active, is_visible, sort_order, id);

CREATE TABLE products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    product_key TEXT NOT NULL UNIQUE,
    name_json TEXT NOT NULL,
    short_description_json TEXT NOT NULL DEFAULT '{}',
    full_description_json TEXT NOT NULL DEFAULT '{}',
    media_file_id TEXT,
    media_type TEXT CHECK (
        media_type IS NULL OR media_type IN ('photo', 'video', 'animation', 'document')
    ),
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_visible INTEGER NOT NULL DEFAULT 1 CHECK (is_visible IN (0, 1)),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (group_id) REFERENCES product_groups(id) ON DELETE RESTRICT,
    CHECK (
        (media_file_id IS NULL AND media_type IS NULL)
        OR (media_file_id IS NOT NULL AND media_type IS NOT NULL)
    ),
    CHECK (is_archived = 0 OR (is_active = 0 AND is_visible = 0))
);

CREATE INDEX idx_products_group_catalog
    ON products(group_id, is_archived, is_active, is_visible, sort_order, id);

CREATE TABLE offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    offer_key TEXT NOT NULL UNIQUE,
    name_json TEXT NOT NULL,
    description_json TEXT NOT NULL DEFAULT '{}',
    price_minor INTEGER NOT NULL DEFAULT 0 CHECK (price_minor >= 0),
    currency TEXT NOT NULL DEFAULT 'RUB',
    purchase_limit INTEGER CHECK (purchase_limit IS NULL OR purchase_limit > 0),
    quantity_mode TEXT NOT NULL DEFAULT 'single'
        CHECK (quantity_mode IN ('single', 'workflow', 'access_duration', 'access_capacity')),
    pre_payment_form_revision_id INTEGER,
    fulfillment_workflow_revision_id INTEGER,
    access_config_json TEXT NOT NULL DEFAULT '{}',
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_visible INTEGER NOT NULL DEFAULT 1 CHECK (is_visible IN (0, 1)),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE RESTRICT,
    FOREIGN KEY (pre_payment_form_revision_id)
        REFERENCES form_revisions(id) ON DELETE RESTRICT,
    FOREIGN KEY (fulfillment_workflow_revision_id)
        REFERENCES workflow_revisions(id) ON DELETE RESTRICT,
    CHECK (length(currency) BETWEEN 3 AND 8),
    CHECK (currency = upper(currency)),
    CHECK (is_archived = 0 OR (is_active = 0 AND is_visible = 0))
);

CREATE INDEX idx_offers_product_catalog
    ON offers(product_id, is_archived, is_active, is_visible, sort_order, id);

CREATE TRIGGER product_groups_stable_identity
BEFORE UPDATE OF group_key, is_system ON product_groups
BEGIN
    SELECT RAISE(ABORT, 'product group identity is immutable');
END;

CREATE TRIGGER products_stable_identity
BEFORE UPDATE OF product_key ON products
BEGIN
    SELECT RAISE(ABORT, 'product identity is immutable');
END;

CREATE TRIGGER offers_stable_identity
BEFORE UPDATE OF offer_key ON offers
BEGIN
    SELECT RAISE(ABORT, 'offer identity is immutable');
END;

CREATE TRIGGER product_groups_no_delete
BEFORE DELETE ON product_groups
BEGIN
    SELECT RAISE(ABORT, 'product groups must be archived');
END;

CREATE TRIGGER products_no_delete
BEFORE DELETE ON products
BEGIN
    SELECT RAISE(ABORT, 'products must be archived');
END;

CREATE TRIGGER offers_no_delete
BEFORE DELETE ON offers
BEGIN
    SELECT RAISE(ABORT, 'offers must be archived');
END;

CREATE TRIGGER protected_product_group_no_archive
BEFORE UPDATE OF is_archived ON product_groups
WHEN OLD.is_system = 1 AND NEW.is_archived = 1
BEGIN
    SELECT RAISE(ABORT, 'protected product group cannot be archived');
END;

CREATE TABLE carts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX idx_current_cart ON carts(user_id) WHERE archived=0;

CREATE TABLE cart_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cart_id INTEGER NOT NULL REFERENCES carts(id) ON DELETE RESTRICT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE RESTRICT,
    quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity BETWEEN 1 AND 1000000),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    UNIQUE (cart_id, offer_id)
);

CREATE TABLE cart_operations (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL CHECK (length(request_fingerprint) = 64),
    result_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, idempotency_key)
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    public_order_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL CHECK (length(request_fingerprint) = 64),
    composition_fingerprint TEXT NOT NULL CHECK (length(composition_fingerprint) = 64),
    quote_version INTEGER NOT NULL DEFAULT 1 CHECK (quote_version > 0),
    cart_id INTEGER REFERENCES carts(id) ON DELETE RESTRICT,
    cart_version INTEGER,
    execution_json TEXT NOT NULL,
    original_amount_minor INTEGER NOT NULL CHECK (original_amount_minor >= 0),
    discount_percent INTEGER NOT NULL DEFAULT 0
        CHECK (discount_percent BETWEEN 0 AND 100),
    discount_amount_minor INTEGER NOT NULL DEFAULT 0
        CHECK (discount_amount_minor >= 0),
    payable_amount_minor INTEGER NOT NULL CHECK (payable_amount_minor >= 0),
    currency TEXT NOT NULL,
    promotion_source TEXT CHECK (
        promotion_source IS NULL OR promotion_source IN ('promo_code')
    ),
    promo_code_id INTEGER,
    auto_promo_unavailable INTEGER NOT NULL DEFAULT 0 CHECK (auto_promo_unavailable IN (0, 1)),
    stock_status TEXT NOT NULL DEFAULT 'not_required' CHECK (stock_status IN ('not_required', 'reserved', 'released', 'consumed', 'shortage')),
    stock_expires_at TIMESTAMP,
    checkout_status TEXT NOT NULL DEFAULT 'awaiting_confirmation'
        CHECK (checkout_status IN (
            'awaiting_form', 'awaiting_confirmation', 'completed',
            'canceled', 'expired'
        )),
    payment_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (payment_status IN (
            'not_required', 'pending', 'confirmed', 'canceled', 'failed'
        )),
    fulfillment_status TEXT NOT NULL DEFAULT 'not_started'
        CHECK (fulfillment_status IN (
            'not_started', 'queued', 'running', 'awaiting_user',
            'awaiting_admin', 'awaiting_external', 'completed', 'failed',
            'canceled'
        )),
    diagnostic_error_code TEXT,
    diagnostic_error_detail TEXT,
    correlation_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    expires_at TIMESTAMP,
    checkout_completed_at TIMESTAMP,
    payment_confirmed_at TIMESTAMP,
    fulfillment_started_at TIMESTAMP,
    fulfillment_completed_at TIMESTAMP,
    canceled_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, idempotency_key),
    UNIQUE (cart_id, cart_version),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (promo_code_id) REFERENCES promo_codes(id) ON DELETE RESTRICT,
    CHECK (length(currency) BETWEEN 3 AND 8),
    CHECK (currency = upper(currency)),
    CHECK (discount_amount_minor <= original_amount_minor),
    CHECK (payable_amount_minor = original_amount_minor - discount_amount_minor),
    CHECK ((cart_id IS NULL AND cart_version IS NULL) OR (cart_id IS NOT NULL AND cart_version >= 0))
);

CREATE INDEX idx_orders_user_created
    ON orders(user_id, created_at DESC, id DESC);
CREATE INDEX idx_orders_admin_status
    ON orders(payment_status, fulfillment_status, created_at DESC, id DESC);
CREATE TABLE order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    position INTEGER NOT NULL CHECK (position >= 0 AND position < 100),
    group_id INTEGER NOT NULL REFERENCES product_groups(id) ON DELETE RESTRICT,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE RESTRICT,
    quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity BETWEEN 1 AND 1000000),
    quantity_mode TEXT NOT NULL CHECK (quantity_mode IN ('single', 'workflow', 'access_duration', 'access_capacity')),
    stock_required INTEGER NOT NULL DEFAULT 0 CHECK (stock_required IN (0, 1)),
    catalog_snapshot_json TEXT NOT NULL,
    catalog_snapshot_fingerprint TEXT NOT NULL CHECK (length(catalog_snapshot_fingerprint) = 64),
    group_name_snapshot TEXT NOT NULL,
    product_name_snapshot TEXT NOT NULL,
    offer_name_snapshot TEXT NOT NULL,
    description_snapshot TEXT NOT NULL DEFAULT '',
    unit_amount_minor INTEGER NOT NULL CHECK (unit_amount_minor >= 0),
    original_amount_minor INTEGER NOT NULL CHECK (original_amount_minor = unit_amount_minor * quantity),
    promo_allowed INTEGER NOT NULL CHECK (promo_allowed IN (0, 1)),
    discount_amount_minor INTEGER NOT NULL DEFAULT 0 CHECK (discount_amount_minor >= 0),
    payable_amount_minor INTEGER NOT NULL CHECK (payable_amount_minor >= 0),
    pre_payment_form_revision_id INTEGER REFERENCES form_revisions(id) ON DELETE RESTRICT,
    form_session_id TEXT UNIQUE REFERENCES form_sessions(form_session_id) ON DELETE RESTRICT,
    fulfillment_workflow_revision_id INTEGER REFERENCES workflow_revisions(id) ON DELETE RESTRICT,
    fulfillment_selected_workflow_id INTEGER REFERENCES workflows(id) ON DELETE RESTRICT,
    workflow_run_id TEXT UNIQUE REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
    fulfillment_status TEXT NOT NULL DEFAULT 'not_started' CHECK (fulfillment_status IN (
        'not_started', 'queued', 'running', 'awaiting_user', 'awaiting_admin',
        'awaiting_external', 'completed', 'failed', 'canceled')),
    fulfillment_result_json TEXT NOT NULL DEFAULT '{}',
    diagnostic_error_code TEXT,
    diagnostic_error_detail TEXT,
    fulfillment_started_at TIMESTAMP,
    fulfillment_completed_at TIMESTAMP,
    source_cart_item_id INTEGER,
    source_cart_item_version INTEGER,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (order_id, position),
    CHECK (quantity_mode != 'single' OR quantity = 1),
    CHECK (discount_amount_minor <= original_amount_minor),
    CHECK (payable_amount_minor = original_amount_minor - discount_amount_minor),
    CHECK (promo_allowed = 1 OR discount_amount_minor = 0)
);

CREATE INDEX idx_order_items_catalog ON order_items(offer_id, product_id, group_id, order_id);

CREATE TRIGGER order_items_insert_open BEFORE INSERT ON order_items
WHEN (SELECT checkout_status FROM orders WHERE id = NEW.order_id) NOT IN ('awaiting_form', 'awaiting_confirmation')
BEGIN
    SELECT RAISE(ABORT, 'order composition is final');
END;

CREATE TRIGGER order_items_stable_identity
BEFORE UPDATE OF order_id, position, group_id, product_id, offer_id, quantity,
    quantity_mode, stock_required, catalog_snapshot_json, catalog_snapshot_fingerprint,
    group_name_snapshot, product_name_snapshot, offer_name_snapshot, description_snapshot,
    unit_amount_minor, original_amount_minor, promo_allowed, pre_payment_form_revision_id,
    fulfillment_workflow_revision_id, source_cart_item_id, source_cart_item_version, created_at
ON order_items
BEGIN
    SELECT RAISE(ABORT, 'order item terms are immutable');
END;

CREATE TRIGGER order_items_payable_final
BEFORE UPDATE OF discount_amount_minor, payable_amount_minor ON order_items
WHEN (SELECT checkout_status FROM orders WHERE id = OLD.order_id) IN ('completed', 'canceled', 'expired')
BEGIN
    SELECT RAISE(ABORT, 'order item payable snapshot is final');
END;

CREATE TRIGGER order_items_no_delete BEFORE DELETE ON order_items
BEGIN
    SELECT RAISE(ABORT, 'order items are business history');
END;

CREATE TRIGGER orders_validate_total BEFORE UPDATE OF checkout_status ON orders
WHEN NEW.checkout_status = 'completed' AND (
    NOT EXISTS (SELECT 1 FROM order_items WHERE order_id = NEW.id)
    OR NEW.original_amount_minor != (SELECT SUM(original_amount_minor) FROM order_items WHERE order_id = NEW.id)
    OR NEW.discount_amount_minor != (SELECT SUM(discount_amount_minor) FROM order_items WHERE order_id = NEW.id)
    OR NEW.payable_amount_minor != (SELECT SUM(payable_amount_minor) FROM order_items WHERE order_id = NEW.id))
BEGIN
    SELECT RAISE(ABORT, 'order totals do not match items');
END;

CREATE TABLE offer_stock (
    offer_id INTEGER PRIMARY KEY REFERENCES offers(id) ON DELETE RESTRICT,
    enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
    on_hand INTEGER NOT NULL DEFAULT 0 CHECK (typeof(on_hand) = 'integer' AND on_hand BETWEEN 0 AND 1000000000),
    reserved INTEGER NOT NULL DEFAULT 0 CHECK (typeof(reserved) = 'integer' AND reserved BETWEEN 0 AND on_hand),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (enabled = 1 OR reserved = 0)
);
CREATE TRIGGER stock_no_delete BEFORE DELETE ON offer_stock
BEGIN SELECT RAISE(ABORT, 'stock history is retained'); END;
CREATE TRIGGER stock_identity BEFORE UPDATE OF offer_id ON offer_stock
BEGIN SELECT RAISE(ABORT, 'stock identity is immutable'); END;

CREATE TABLE stock_reservations (
    reservation_id TEXT PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT,
    order_item_id INTEGER NOT NULL REFERENCES order_items(id) ON DELETE RESTRICT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE RESTRICT,
    quantity INTEGER NOT NULL CHECK (typeof(quantity) = 'integer' AND quantity BETWEEN 1 AND 1000000),
    phase TEXT NOT NULL CHECK (phase IN ('checkout', 'late_payment')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'consumed', 'released')),
    expires_at TIMESTAMP NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    settled_at TIMESTAMP,
    settlement_reason TEXT,
    UNIQUE (order_item_id, phase),
    CHECK ((status = 'active' AND settled_at IS NULL AND settlement_reason IS NULL)
        OR (status != 'active' AND settled_at IS NOT NULL AND settlement_reason IS NOT NULL))
);
CREATE UNIQUE INDEX idx_stock_reservation_active ON stock_reservations(order_item_id) WHERE status='active';
CREATE INDEX idx_stock_reservation_expiry ON stock_reservations(status, expires_at, order_id);
CREATE TRIGGER stock_reservation_owner BEFORE INSERT ON stock_reservations
WHEN NOT EXISTS (SELECT 1 FROM order_items WHERE id=NEW.order_item_id AND order_id=NEW.order_id
    AND offer_id=NEW.offer_id AND quantity=NEW.quantity AND stock_required=1)
BEGIN SELECT RAISE(ABORT, 'stock reservation composition mismatch'); END;
CREATE TRIGGER stock_reservation_identity BEFORE UPDATE OF reservation_id, order_id, order_item_id,
    offer_id, quantity, phase, expires_at, created_at ON stock_reservations
BEGIN SELECT RAISE(ABORT, 'stock reservation terms are immutable'); END;
CREATE TRIGGER stock_reservation_terminal BEFORE UPDATE ON stock_reservations
WHEN OLD.status != 'active' OR NEW.status NOT IN ('consumed', 'released')
BEGIN SELECT RAISE(ABORT, 'stock reservation is final'); END;
CREATE TRIGGER stock_reservation_no_delete BEFORE DELETE ON stock_reservations
BEGIN SELECT RAISE(ABORT, 'stock reservations are history'); END;

CREATE TABLE stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE RESTRICT,
    operation_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('adjustment', 'reserved', 'consumed', 'released')),
    delta_on_hand INTEGER NOT NULL CHECK (typeof(delta_on_hand) = 'integer'),
    delta_reserved INTEGER NOT NULL CHECK (typeof(delta_reserved) = 'integer'),
    actor_id INTEGER REFERENCES users(id) ON DELETE RESTRICT,
    reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 500),
    reservation_id TEXT REFERENCES stock_reservations(reservation_id) ON DELETE RESTRICT,
    request_fingerprint TEXT,
    result_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_stock_movements_offer ON stock_movements(offer_id, id);
CREATE TRIGGER stock_movement_no_update BEFORE UPDATE ON stock_movements
BEGIN SELECT RAISE(ABORT, 'stock movements are immutable'); END;
CREATE TRIGGER stock_movement_no_delete BEFORE DELETE ON stock_movements
BEGIN SELECT RAISE(ABORT, 'stock movements are history'); END;

CREATE TRIGGER form_order_item_owner_insert BEFORE INSERT ON form_sessions
WHEN (NEW.order_id IS NULL) != (NEW.order_item_id IS NULL) OR (NEW.order_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM order_items AS item JOIN orders ON orders.id = item.order_id
    JOIN form_revisions AS revision ON revision.id = item.pre_payment_form_revision_id
    WHERE item.id = NEW.order_item_id AND orders.id = NEW.order_id
      AND orders.user_id = NEW.actor_user_id AND revision.form_id = NEW.form_id))
BEGIN
    SELECT RAISE(ABORT, 'form order item ownership mismatch');
END;

CREATE TRIGGER form_order_item_identity BEFORE UPDATE OF order_id, order_item_id ON form_sessions
BEGIN
    SELECT RAISE(ABORT, 'form ownership is immutable');
END;

CREATE TABLE payment_intents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    intent_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    order_id INTEGER,
    purpose TEXT NOT NULL CHECK (purpose IN ('order_payment', 'balance_topup')),
    attempt_number INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number > 0),
    provider_id TEXT NOT NULL,
    provider_snapshot_json TEXT NOT NULL,
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    currency TEXT NOT NULL,
    charge_amount_minor INTEGER NOT NULL CHECK (charge_amount_minor > 0),
    charge_currency TEXT NOT NULL,
    rate_snapshot_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'created' CHECK (status IN (
        'created', 'pending', 'provider_confirmed', 'confirmed',
        'canceled', 'failed'
    )),
    provider_confirmed_at TIMESTAMP,
    finalized_at TIMESTAMP,
    canceled_at TIMESTAMP,
    last_error_code TEXT,
    last_error_detail TEXT,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, purpose, idempotency_key),
    UNIQUE (order_id, attempt_number),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    CHECK (
        (purpose = 'order_payment' AND order_id IS NOT NULL)
        OR (purpose = 'balance_topup' AND order_id IS NULL)
    ),
    CHECK (length(currency) BETWEEN 3 AND 8 AND currency = upper(currency)),
    CHECK (
        length(charge_currency) BETWEEN 3 AND 8
        AND charge_currency = upper(charge_currency)
    )
);

CREATE INDEX idx_payment_intents_order
    ON payment_intents(order_id, created_at DESC, id DESC);
CREATE INDEX idx_payment_intents_recovery
    ON payment_intents(status, updated_at, id);
CREATE UNIQUE INDEX idx_payment_intents_one_confirmed_order
    ON payment_intents(order_id) WHERE status = 'confirmed';

CREATE TABLE payment_provider_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider_order_id TEXT NOT NULL UNIQUE,
    payment_intent_id INTEGER NOT NULL UNIQUE,
    provider_id TEXT NOT NULL,
    provider_payment_id TEXT,
    payment_url TEXT,
    amount_minor INTEGER NOT NULL CHECK (amount_minor > 0),
    currency TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'creating' CHECK (status IN (
        'creating', 'pending', 'succeeded', 'canceled', 'failed', 'ambiguous'
    )),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    create_idempotency_key TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    last_checked_at TIMESTAMP,
    confirmed_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (payment_intent_id)
        REFERENCES payment_intents(id) ON DELETE RESTRICT,
    CHECK (length(currency) BETWEEN 3 AND 8 AND currency = upper(currency))
);

CREATE UNIQUE INDEX idx_payment_provider_orders_external
    ON payment_provider_orders(provider_id, provider_payment_id)
    WHERE provider_payment_id IS NOT NULL;
CREATE INDEX idx_payment_provider_orders_status
    ON payment_provider_orders(provider_id, status, updated_at);

CREATE TABLE payment_effects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    payment_intent_id INTEGER NOT NULL,
    effect_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'applied'
        CHECK (status IN ('applied', 'skipped', 'failed')),
    amount_minor INTEGER,
    currency TEXT,
    reference_type TEXT,
    reference_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (payment_intent_id, effect_key),
    FOREIGN KEY (payment_intent_id)
        REFERENCES payment_intents(id) ON DELETE RESTRICT,
    CHECK (amount_minor IS NULL OR amount_minor >= 0),
    CHECK (
        currency IS NULL
        OR (length(currency) BETWEEN 3 AND 8 AND currency = upper(currency))
    )
);

CREATE TABLE payment_auto_checks (
    payment_intent_id INTEGER PRIMARY KEY,
    provider_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN (
        'active', 'provider_succeeded', 'completed', 'canceled',
        'exhausted', 'completion_failed'
    )),
    check_attempts INTEGER NOT NULL DEFAULT 0 CHECK (check_attempts >= 0),
    completion_attempts INTEGER NOT NULL DEFAULT 0
        CHECK (completion_attempts >= 0),
    next_check_at TIMESTAMP,
    last_check_at TIMESTAMP,
    claim_token TEXT,
    claim_expires_at TIMESTAMP,
    last_error_code TEXT,
    last_error_detail TEXT,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (payment_intent_id)
        REFERENCES payment_intents(id) ON DELETE RESTRICT
);

CREATE INDEX idx_payment_auto_checks_due
    ON payment_auto_checks(state, next_check_at, payment_intent_id);

CREATE TABLE promo_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL COLLATE NOCASE UNIQUE,
    discount_percent INTEGER NOT NULL DEFAULT 0
        CHECK (discount_percent BETWEEN 0 AND 100),
    scope_type TEXT NOT NULL DEFAULT 'global'
        CHECK (scope_type IN ('global', 'group', 'product', 'offer')),
    scope_id INTEGER,
    starts_at TIMESTAMP,
    expires_at TIMESTAMP,
    global_limit INTEGER CHECK (global_limit IS NULL OR global_limit > 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0, 1)),
    created_by_user_id INTEGER,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
    CHECK (
        (scope_type = 'global' AND scope_id IS NULL)
        OR (scope_type != 'global' AND scope_id IS NOT NULL AND scope_id > 0)
    ),
    CHECK (is_archived = 0 OR is_active = 0)
);

CREATE INDEX idx_promo_codes_active
    ON promo_codes(is_archived, is_active, starts_at, expires_at);

CREATE TABLE promo_redemptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    promo_code_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    order_id INTEGER NOT NULL,
    code_snapshot TEXT NOT NULL,
    discount_percent INTEGER NOT NULL CHECK (discount_percent BETWEEN 0 AND 100),
    original_amount_minor INTEGER NOT NULL CHECK (original_amount_minor >= 0),
    discount_amount_minor INTEGER NOT NULL CHECK (discount_amount_minor >= 0),
    final_amount_minor INTEGER NOT NULL CHECK (final_amount_minor >= 0),
    currency TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'applied', 'released')),
    reserved_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    applied_at TIMESTAMP,
    released_at TIMESTAMP,
    release_reason TEXT,
    FOREIGN KEY (promo_code_id) REFERENCES promo_codes(id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    CHECK (discount_amount_minor <= original_amount_minor),
    CHECK (final_amount_minor = original_amount_minor - discount_amount_minor),
    CHECK (length(currency) BETWEEN 3 AND 8 AND currency = upper(currency))
);

CREATE UNIQUE INDEX idx_promo_redemptions_active_order
    ON promo_redemptions(order_id) WHERE status IN ('reserved', 'applied');
CREATE UNIQUE INDEX idx_promo_redemptions_active_user
    ON promo_redemptions(promo_code_id, user_id)
    WHERE status IN ('reserved', 'applied');
CREATE INDEX idx_promo_redemptions_code_status
    ON promo_redemptions(promo_code_id, status, reserved_at);

CREATE TABLE promo_link_visits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id TEXT NOT NULL UNIQUE,
    promo_code_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    source_reference TEXT NOT NULL DEFAULT '',
    converted_order_id INTEGER,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    converted_at TIMESTAMP,
    FOREIGN KEY (promo_code_id) REFERENCES promo_codes(id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (converted_order_id) REFERENCES orders(id) ON DELETE RESTRICT
);

CREATE INDEX idx_promo_link_visits_user
    ON promo_link_visits(user_id, converted_order_id, created_at DESC);

CREATE TABLE balance_operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    operation_type TEXT NOT NULL CHECK (operation_type IN (
        'order_debit', 'payment_topup', 'admin_credit', 'admin_debit',
        'referral_reward'
    )),
    currency TEXT NOT NULL,
    delta_minor INTEGER NOT NULL CHECK (delta_minor != 0),
    balance_after_minor INTEGER NOT NULL CHECK (balance_after_minor >= 0),
    reference_type TEXT NOT NULL,
    reference_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    performed_by_user_id INTEGER,
    note TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, currency, idempotency_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (performed_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
    CHECK (length(currency) BETWEEN 3 AND 8 AND currency = upper(currency))
);

CREATE INDEX idx_balance_operations_user_currency
    ON balance_operations(user_id, currency, created_at, id);
CREATE UNIQUE INDEX idx_balance_operations_payment_effect
    ON balance_operations(reference_type, reference_id, operation_type)
    WHERE reference_type = 'payment_intent';

CREATE TRIGGER orders_stable_identity
BEFORE UPDATE OF public_order_id, idempotency_key, request_fingerprint, composition_fingerprint, original_amount_minor, currency, cart_id, cart_version, correlation_id, created_at
ON orders
BEGIN
    SELECT RAISE(ABORT, 'order identity and catalog snapshot are immutable');
END;

CREATE TRIGGER orders_payable_snapshot_final
BEFORE UPDATE OF discount_percent, discount_amount_minor, payable_amount_minor,
    promotion_source, promo_code_id, quote_version
ON orders
WHEN OLD.checkout_status IN ('completed', 'canceled', 'expired')
BEGIN
    SELECT RAISE(ABORT, 'order payable snapshot is final');
END;

CREATE TRIGGER orders_payment_finality
BEFORE UPDATE OF payment_status ON orders
WHEN OLD.payment_status IN ('confirmed', 'not_required')
     AND NEW.payment_status != OLD.payment_status
BEGIN
    SELECT RAISE(ABORT, 'order payment finality is immutable');
END;

CREATE TRIGGER orders_no_delete
BEFORE DELETE ON orders
BEGIN
    SELECT RAISE(ABORT, 'orders are business history');
END;

CREATE TRIGGER payment_intents_immutable_snapshot
BEFORE UPDATE OF intent_id, order_id, purpose, attempt_number, provider_id, provider_snapshot_json, amount_minor, currency, charge_amount_minor, charge_currency, rate_snapshot_json, idempotency_key, created_at
ON payment_intents
BEGIN
    SELECT RAISE(ABORT, 'payment intent snapshot is immutable');
END;

CREATE TRIGGER payment_intents_finality
BEFORE UPDATE OF status ON payment_intents
WHEN OLD.status = 'confirmed' AND NEW.status != 'confirmed'
BEGIN
    SELECT RAISE(ABORT, 'confirmed payment intent is immutable');
END;

CREATE TRIGGER payment_intents_no_delete
BEFORE DELETE ON payment_intents
BEGIN
    SELECT RAISE(ABORT, 'payment intents are business history');
END;

CREATE TRIGGER payment_provider_orders_immutable_binding
BEFORE UPDATE OF provider_order_id, payment_intent_id, provider_id,
    amount_minor, currency, create_idempotency_key, created_at
ON payment_provider_orders
BEGIN
    SELECT RAISE(ABORT, 'provider order binding is immutable');
END;

CREATE TRIGGER payment_provider_order_external_id_once
BEFORE UPDATE OF provider_payment_id ON payment_provider_orders
WHEN OLD.provider_payment_id IS NOT NULL
     AND NEW.provider_payment_id != OLD.provider_payment_id
BEGIN
    SELECT RAISE(ABORT, 'provider payment id is immutable once set');
END;

CREATE TRIGGER payment_provider_orders_no_delete
BEFORE DELETE ON payment_provider_orders
BEGIN
    SELECT RAISE(ABORT, 'provider orders are business history');
END;

CREATE TRIGGER payment_effects_no_delete
BEFORE DELETE ON payment_effects
BEGIN
    SELECT RAISE(ABORT, 'payment effects are business history');
END;

CREATE TRIGGER payment_effects_no_update
BEFORE UPDATE ON payment_effects
BEGIN
    SELECT RAISE(ABORT, 'payment effects are immutable business history');
END;

CREATE TRIGGER promo_codes_stable_identity
BEFORE UPDATE OF code ON promo_codes
BEGIN
    SELECT RAISE(ABORT, 'promo code identity is immutable');
END;

CREATE TRIGGER promo_codes_no_delete
BEFORE DELETE ON promo_codes
BEGIN
    SELECT RAISE(ABORT, 'promo codes must be archived');
END;

CREATE TRIGGER promo_redemptions_immutable_snapshot
BEFORE UPDATE OF promo_code_id, order_id, code_snapshot, discount_percent, original_amount_minor, discount_amount_minor, final_amount_minor, currency, reserved_at
ON promo_redemptions
BEGIN
    SELECT RAISE(ABORT, 'promo redemption snapshot is immutable');
END;

CREATE TRIGGER promo_redemptions_no_delete
BEFORE DELETE ON promo_redemptions
BEGIN
    SELECT RAISE(ABORT, 'promo redemptions are business history');
END;

CREATE TRIGGER balance_operations_no_update
BEFORE UPDATE OF id, operation_id, operation_type, currency, delta_minor, balance_after_minor, reference_type, reference_id, idempotency_key, performed_by_user_id, note, metadata_json, created_at ON balance_operations
BEGIN
    SELECT RAISE(ABORT, 'balance operations are append-only');
END;

CREATE TRIGGER balance_operations_no_delete
BEFORE DELETE ON balance_operations
BEGIN
    SELECT RAISE(ABORT, 'balance operations are business history');
END;

CREATE TABLE access_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    scope_key TEXT NOT NULL,
    source_order_id INTEGER,
    source_order_item_id INTEGER REFERENCES order_items(id) ON DELETE RESTRICT,
    source_workflow_run_id TEXT,
    source_workflow_step_key TEXT,
    starts_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMP,
    remaining_uses INTEGER CHECK (
        remaining_uses IS NULL OR remaining_uses >= 0
    ),
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN (
        'scheduled', 'active', 'expired', 'revoked', 'exhausted'
    )),
    reference TEXT,
    configuration_json TEXT NOT NULL DEFAULT '{}',
    request_fingerprint TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    expiring_event_at TIMESTAMP,
    expired_event_at TIMESTAMP,
    revoked_at TIMESTAMP,
    revoke_idempotency_key TEXT,
    revoke_request_fingerprint TEXT,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, idempotency_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (source_order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    FOREIGN KEY (source_workflow_run_id, source_workflow_step_key)
        REFERENCES workflow_step_runs(workflow_run_id, step_key)
        ON DELETE RESTRICT,
    CHECK (
        (source_workflow_run_id IS NULL AND source_workflow_step_key IS NULL)
        OR (source_workflow_run_id IS NOT NULL
            AND source_workflow_step_key IS NOT NULL)
    ),
    CHECK (expires_at IS NULL OR expires_at > starts_at),
    CHECK (length(scope_key) BETWEEN 1 AND 128),
    CHECK (length(request_fingerprint) = 64)
);

CREATE INDEX idx_access_grants_user_scope
    ON access_grants(user_id, scope_key, state, expires_at, id);
CREATE INDEX idx_access_grants_lifecycle
    ON access_grants(state, starts_at, expires_at, expiring_event_at, id);
CREATE INDEX idx_access_grants_order
    ON access_grants(source_order_id, scope_key, id);
CREATE UNIQUE INDEX idx_access_grants_revoke_request
    ON access_grants(user_id, revoke_idempotency_key)
    WHERE revoke_idempotency_key IS NOT NULL;

CREATE TABLE usage_quotas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    quota_id TEXT NOT NULL UNIQUE,
    user_id INTEGER NOT NULL,
    resource_type TEXT NOT NULL DEFAULT 'user' CHECK (resource_type IN (
        'user', 'telegram_resource', 'bounded'
    )),
    resource_key TEXT NOT NULL DEFAULT '',
    feature_key TEXT NOT NULL,
    quota_limit INTEGER NOT NULL CHECK (quota_limit > 0),
    used INTEGER NOT NULL DEFAULT 0 CHECK (used >= 0),
    period TEXT NOT NULL DEFAULT 'lifetime' CHECK (period IN (
        'lifetime', 'day', 'month', 'term'
    )),
    period_anchor_at TIMESTAMP NOT NULL,
    reset_at TIMESTAMP,
    expires_at TIMESTAMP,
    source_access_grant_id INTEGER,
    source_order_id INTEGER,
    source_order_item_id INTEGER REFERENCES order_items(id) ON DELETE RESTRICT,
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN (
        'active', 'exhausted', 'expired', 'revoked'
    )),
    configuration_json TEXT NOT NULL DEFAULT '{}',
    request_fingerprint TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, idempotency_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (source_access_grant_id)
        REFERENCES access_grants(id) ON DELETE RESTRICT,
    FOREIGN KEY (source_order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    CHECK (used <= quota_limit),
    CHECK (length(feature_key) BETWEEN 1 AND 128),
    CHECK (length(resource_key) <= 256),
    CHECK (length(request_fingerprint) = 64),
    CHECK (
        (period IN ('day', 'month') AND reset_at IS NOT NULL)
        OR (period IN ('lifetime', 'term') AND reset_at IS NULL)
    )
);

CREATE INDEX idx_usage_quotas_effective
    ON usage_quotas(
        user_id, resource_type, resource_key, feature_key,
        state, quota_limit DESC, id DESC
    );
CREATE INDEX idx_usage_quotas_lifecycle
    ON usage_quotas(state, reset_at, expires_at, id);
CREATE INDEX idx_usage_quotas_access
    ON usage_quotas(source_access_grant_id, state, id);

CREATE TABLE quota_operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    quota_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    operation_type TEXT NOT NULL CHECK (operation_type IN (
        'consume', 'compensate', 'reset', 'admin_adjust'
    )),
    amount INTEGER NOT NULL CHECK (amount > 0),
    used_before INTEGER NOT NULL CHECK (used_before >= 0),
    used_after INTEGER NOT NULL CHECK (used_after >= 0),
    reference_operation_id INTEGER,
    idempotency_key TEXT NOT NULL,
    actor_user_id INTEGER REFERENCES users(id),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, idempotency_key),
    FOREIGN KEY (quota_id) REFERENCES usage_quotas(id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (reference_operation_id)
        REFERENCES quota_operations(id) ON DELETE RESTRICT
);

CREATE INDEX idx_quota_operations_quota
    ON quota_operations(quota_id, created_at, id);

CREATE TRIGGER access_grants_immutable_identity
BEFORE UPDATE OF grant_id, scope_key, source_order_id, source_order_item_id, source_workflow_run_id, source_workflow_step_key, starts_at, expires_at, reference, configuration_json, request_fingerprint, idempotency_key, created_at
ON access_grants
BEGIN
    SELECT RAISE(ABORT, 'access grant identity and source are immutable');
END;

CREATE TRIGGER access_grants_no_delete
BEFORE DELETE ON access_grants
BEGIN
    SELECT RAISE(ABORT, 'access grants are business history');
END;

CREATE TRIGGER usage_quotas_immutable_identity
BEFORE UPDATE OF quota_id, resource_type, resource_key, feature_key, quota_limit, period, period_anchor_at, expires_at, source_access_grant_id, source_order_id, source_order_item_id, configuration_json, request_fingerprint, idempotency_key, created_at
ON usage_quotas
BEGIN
    SELECT RAISE(ABORT, 'quota identity and entitlement are immutable');
END;

CREATE TRIGGER usage_quotas_no_delete
BEFORE DELETE ON usage_quotas
BEGIN
    SELECT RAISE(ABORT, 'usage quotas are business history');
END;

CREATE TRIGGER quota_operations_no_update
BEFORE UPDATE OF id, operation_id, quota_id, operation_type, amount, used_before, used_after, reference_operation_id, idempotency_key, actor_user_id, metadata_json, created_at ON quota_operations
BEGIN
    SELECT RAISE(ABORT, 'quota operations are append-only');
END;

CREATE TRIGGER quota_operations_no_delete
BEFORE DELETE ON quota_operations
BEGIN
    SELECT RAISE(ABORT, 'quota operations are business history');
END;

CREATE UNIQUE INDEX idx_users_referral_code
    ON users(referral_code) WHERE referral_code IS NOT NULL;
CREATE INDEX idx_users_referrer
    ON users(referred_by_user_id, id);

CREATE INDEX idx_support_threads_order
    ON support_threads(order_id, status, id);

CREATE TRIGGER support_threads_order_owner_insert
BEFORE INSERT ON support_threads
WHEN NEW.order_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM orders
    WHERE id = NEW.order_id AND user_id = NEW.user_id
)
BEGIN
    SELECT RAISE(ABORT, 'support thread Order must belong to the user');
END;

CREATE TRIGGER support_threads_order_owner_update
BEFORE UPDATE OF order_id, user_id ON support_threads
WHEN NEW.order_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM orders
    WHERE id = NEW.order_id AND user_id = NEW.user_id
)
BEGIN
    SELECT RAISE(ABORT, 'support thread Order must belong to the user');
END;

CREATE TABLE coupon_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id TEXT NOT NULL UNIQUE,
    promo_code_id INTEGER NOT NULL UNIQUE,
    recipient_user_id INTEGER,
    source_type TEXT NOT NULL CHECK (source_type IN (
        'manual', 'batch', 'positive_payment', 'lapsed_access', 'referral'
    )),
    source_key TEXT NOT NULL,
    source_order_id INTEGER,
    source_access_grant_id INTEGER,
    campaign_key TEXT,
    discount_percent INTEGER NOT NULL CHECK (discount_percent BETWEEN 0 AND 100),
    scope_type TEXT NOT NULL DEFAULT 'global'
        CHECK (scope_type IN ('global', 'group', 'product', 'offer')),
    scope_id INTEGER,
    status TEXT NOT NULL DEFAULT 'issued' CHECK (status IN (
        'issued', 'reserved', 'redeemed', 'expired', 'canceled'
    )),
    reserved_order_id INTEGER,
    redeemed_order_id INTEGER,
    lifetime_seconds INTEGER CHECK (
        lifetime_seconds IS NULL OR lifetime_seconds BETWEEN 60 AND 315360000
    ),
    expires_at TIMESTAMP,
    issued_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reserved_at TIMESTAMP,
    redeemed_at TIMESTAMP,
    canceled_at TIMESTAMP,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_type, source_key),
    FOREIGN KEY (promo_code_id) REFERENCES promo_codes(id) ON DELETE RESTRICT,
    FOREIGN KEY (recipient_user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (source_order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    FOREIGN KEY (source_access_grant_id) REFERENCES access_grants(id) ON DELETE RESTRICT,
    FOREIGN KEY (reserved_order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    FOREIGN KEY (redeemed_order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    CHECK (
        (scope_type = 'global' AND scope_id IS NULL)
        OR (scope_type != 'global' AND scope_id IS NOT NULL AND scope_id > 0)
    ),
    CHECK (length(source_key) BETWEEN 1 AND 256),
    CHECK (length(delivery_id) BETWEEN 8 AND 96)
);

CREATE INDEX idx_coupon_deliveries_recipient
    ON coupon_deliveries(recipient_user_id, status, expires_at, id DESC);
CREATE INDEX idx_coupon_deliveries_source_order
    ON coupon_deliveries(source_order_id, source_type, id);
CREATE INDEX idx_coupon_deliveries_lapsed
    ON coupon_deliveries(source_access_grant_id, campaign_key, status);

CREATE TRIGGER coupon_deliveries_immutable_identity
BEFORE UPDATE OF delivery_id, promo_code_id, source_type, source_key, source_order_id, source_access_grant_id, campaign_key, discount_percent, scope_type, scope_id, lifetime_seconds, expires_at, issued_at, metadata_json, created_at
ON coupon_deliveries
BEGIN
    SELECT RAISE(ABORT, 'coupon delivery identity and terms are immutable');
END;

CREATE TRIGGER coupon_deliveries_no_delete
BEFORE DELETE ON coupon_deliveries
BEGIN
    SELECT RAISE(ABORT, 'coupon deliveries are business history');
END;

CREATE TABLE referral_levels (
    level INTEGER PRIMARY KEY CHECK (level BETWEEN 1 AND 3),
    is_enabled INTEGER NOT NULL DEFAULT 0 CHECK (is_enabled IN (0, 1)),
    reward_type TEXT NOT NULL DEFAULT 'balance_percent' CHECK (reward_type IN (
        'balance_percent', 'balance_fixed', 'coupon',
        'access_duration', 'access_uses', 'extension'
    )),
    coefficient_bps INTEGER NOT NULL DEFAULT 0 CHECK (
        coefficient_bps BETWEEN 0 AND 10000
    ),
    fixed_amount_minor INTEGER CHECK (
        fixed_amount_minor IS NULL OR fixed_amount_minor > 0
    ),
    coupon_discount_percent INTEGER CHECK (
        coupon_discount_percent IS NULL
        OR coupon_discount_percent BETWEEN 0 AND 100
    ),
    coupon_lifetime_seconds INTEGER CHECK (
        coupon_lifetime_seconds IS NULL OR coupon_lifetime_seconds > 0
    ),
    access_scope_key TEXT,
    access_duration_seconds INTEGER CHECK (
        access_duration_seconds IS NULL OR access_duration_seconds > 0
    ),
    access_uses INTEGER CHECK (access_uses IS NULL OR access_uses > 0),
    extension_policy_key TEXT,
    notify_recipient INTEGER NOT NULL DEFAULT 1
        CHECK (notify_recipient IN (0, 1)),
    configuration_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (access_scope_key IS NULL OR length(access_scope_key) BETWEEN 1 AND 128),
    CHECK (extension_policy_key IS NULL OR length(extension_policy_key) BETWEEN 1 AND 128)
);

CREATE TABLE referral_stats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_order_id INTEGER NOT NULL,
    source_payment_intent_id INTEGER NOT NULL,
    referred_user_id INTEGER NOT NULL,
    beneficiary_user_id INTEGER NOT NULL,
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 3),
    reward_type TEXT NOT NULL CHECK (reward_type IN (
        'balance_percent', 'balance_fixed', 'coupon',
        'access_duration', 'access_uses', 'extension'
    )),
    coefficient_bps INTEGER NOT NULL DEFAULT 0 CHECK (
        coefficient_bps BETWEEN 0 AND 10000
    ),
    source_amount_minor INTEGER NOT NULL CHECK (source_amount_minor > 0),
    reward_amount_minor INTEGER CHECK (
        reward_amount_minor IS NULL OR reward_amount_minor >= 0
    ),
    currency TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN (
        'pending', 'applied', 'skipped', 'failed'
    )),
    reference_type TEXT,
    reference_id TEXT,
    error_code TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    applied_at TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_order_id, beneficiary_user_id, level),
    FOREIGN KEY (source_order_id) REFERENCES orders(id) ON DELETE RESTRICT,
    FOREIGN KEY (source_payment_intent_id)
        REFERENCES payment_intents(id) ON DELETE RESTRICT,
    FOREIGN KEY (referred_user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (beneficiary_user_id) REFERENCES users(id) ON DELETE RESTRICT,
    FOREIGN KEY (level) REFERENCES referral_levels(level) ON DELETE RESTRICT,
    CHECK (length(currency) BETWEEN 3 AND 8 AND currency = upper(currency))
);

CREATE INDEX idx_referral_stats_beneficiary
    ON referral_stats(beneficiary_user_id, status, created_at DESC, id DESC);
CREATE INDEX idx_referral_stats_order
    ON referral_stats(source_order_id, level, id);

CREATE TRIGGER referral_stats_immutable_identity
BEFORE UPDATE OF source_order_id, source_payment_intent_id, level, reward_type, coefficient_bps, source_amount_minor, reward_amount_minor, currency, created_at
ON referral_stats
BEGIN
    SELECT RAISE(ABORT, 'referral reward identity and terms are immutable');
END;

CREATE TRIGGER referral_stats_no_delete
BEFORE DELETE ON referral_stats
BEGIN
    SELECT RAISE(ABORT, 'referral statistics are business history');
END;

CREATE TABLE broadcast_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id TEXT NOT NULL UNIQUE,
    created_by_user_id INTEGER,
    content_json TEXT NOT NULL DEFAULT '{}',
    style_json TEXT NOT NULL DEFAULT '{}',
    audience_json TEXT NOT NULL DEFAULT '{"contract_version":1,"filters":[{"type":"all_available"}]}',
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'ready', 'archived')),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE broadcast_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL UNIQUE,
    draft_id TEXT,
    launched_by_user_id INTEGER,
    config_revision INTEGER NOT NULL CHECK (config_revision >= 0),
    content_json TEXT NOT NULL,
    style_json TEXT NOT NULL DEFAULT '{}',
    audience_json TEXT NOT NULL,
    material_hash TEXT NOT NULL,
    audience_hash TEXT NOT NULL,
    recipient_ids_hash TEXT NOT NULL,
    recipient_count INTEGER NOT NULL CHECK (recipient_count > 0),
    sent_count INTEGER NOT NULL DEFAULT 0 CHECK (sent_count >= 0),
    failed_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
    blocked_count INTEGER NOT NULL DEFAULT 0 CHECK (blocked_count >= 0),
    status TEXT NOT NULL DEFAULT 'running' CHECK (status IN (
        'running', 'completed', 'stopped', 'failed'
    )),
    started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP,
    report_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (draft_id) REFERENCES broadcast_drafts(draft_id) ON DELETE RESTRICT,
    FOREIGN KEY (launched_by_user_id) REFERENCES users(id) ON DELETE SET NULL,
    CHECK (length(material_hash) = 64),
    CHECK (length(audience_hash) = 64),
    CHECK (length(recipient_ids_hash) = 64),
    CHECK (sent_count + failed_count + blocked_count <= recipient_count)
);

CREATE INDEX idx_broadcast_runs_status
    ON broadcast_runs(status, started_at DESC, id DESC);

CREATE TRIGGER broadcast_runs_immutable_snapshot
BEFORE UPDATE OF run_id, draft_id, launched_by_user_id, config_revision,
    content_json, style_json, audience_json, material_hash, audience_hash,
    recipient_ids_hash, recipient_count, started_at, created_at
ON broadcast_runs
BEGIN
    SELECT RAISE(ABORT, 'broadcast run snapshot is immutable');
END;

CREATE TRIGGER broadcast_runs_no_delete
BEFORE DELETE ON broadcast_runs
BEGIN
    SELECT RAISE(ABORT, 'broadcast runs are business history');
END;

CREATE TRIGGER orders_user_id_merge_only BEFORE UPDATE OF user_id ON orders
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER payment_intents_user_id_merge_only BEFORE UPDATE OF user_id ON payment_intents
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER promo_redemptions_user_id_merge_only BEFORE UPDATE OF user_id ON promo_redemptions
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER access_grants_user_id_merge_only BEFORE UPDATE OF user_id ON access_grants
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER usage_quotas_user_id_merge_only BEFORE UPDATE OF user_id ON usage_quotas
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER coupon_deliveries_recipient_user_id_merge_only BEFORE UPDATE OF recipient_user_id ON coupon_deliveries
WHEN NEW.recipient_user_id IS NOT OLD.recipient_user_id AND NOT gimnast_account_merge(OLD.recipient_user_id, NEW.recipient_user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER application_files_user_id_merge_only BEFORE UPDATE OF user_id ON application_files
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER form_sessions_actor_user_id_merge_only BEFORE UPDATE OF actor_user_id ON form_sessions
WHEN NEW.actor_user_id IS NOT OLD.actor_user_id AND NOT gimnast_account_merge(OLD.actor_user_id, NEW.actor_user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER balance_operations_user_id_merge_only BEFORE UPDATE OF user_id ON balance_operations
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER quota_operations_user_id_merge_only BEFORE UPDATE OF user_id ON quota_operations
WHEN NEW.user_id IS NOT OLD.user_id AND NOT gimnast_account_merge(OLD.user_id, NEW.user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER referral_stats_beneficiary_user_id_merge_only BEFORE UPDATE OF beneficiary_user_id ON referral_stats
WHEN NEW.beneficiary_user_id IS NOT OLD.beneficiary_user_id AND NOT gimnast_account_merge(OLD.beneficiary_user_id, NEW.beneficiary_user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

CREATE TRIGGER referral_stats_referred_user_id_merge_only BEFORE UPDATE OF referred_user_id ON referral_stats
WHEN NEW.referred_user_id IS NOT OLD.referred_user_id AND NOT gimnast_account_merge(OLD.referred_user_id, NEW.referred_user_id)
BEGIN SELECT RAISE(ABORT, 'account ownership is immutable outside verified linking'); END;

"""


_STOCK_ROUTES = (
    ("profile", "custom_profile", ["not_banned"], ["widget_profile"]),
    ("help", "help", [], []),
    ("support", "support_start", ["not_banned"], ["widget_support"]),
    ("show_id", "show_id", ["not_banned"], []),
)

_DEFAULT_SETTINGS = {
    "admin_landing_pages": "[]",
    "base_currency": "RUB",
    "broadcast_config_revision": "0",
    "broadcast_audience_json": json.dumps(
        {"contract_version": 1, "filters": [{"type": "all_available"}]},
        sort_keys=True,
        separators=(",", ":"),
    ),
    "broadcast_in_progress": "0",
    "broadcast_stop_requested": "0",
    "broadcast_style_profile": json.dumps(
        DEFAULT_BROADCAST_STYLE_PROFILE,
        ensure_ascii=False,
        separators=(",", ":"),
    ),
    "custom_extensions_enabled": "0",
    "auto_coupon_enabled": "0",
    "auto_coupon_discount_percent": "10",
    "auto_coupon_lifetime_seconds": "2592000",
    "catalog_enabled": "1",
    "catalog_manual_fulfillment": "0",
    "commerce_price_calculator": "core",
    "stock_reservation_seconds": "1800",
    "catalog_first_run_completed": "0",
    "default_locale": "ru",
    "default_timezone": "UTC",
    "access_expiry_reminder_seconds": "86400",
    "access_lifecycle_batch_size": "100",
    "lapsed_access_campaign_json": json.dumps(
        {
            "contract_version": 1,
            "enabled": False,
            "campaign_key": "default",
            "scope_key": "*",
            "group_id": None,
            "delay_seconds": 86400,
            "discount_percent": 10,
            "coupon_lifetime_seconds": 604800,
        },
        sort_keys=True,
        separators=(",", ":"),
    ),
    "lapsed_access_batch_size": "100",
    "referral_program_enabled": "0",
    "support_claim_cleanup_mode": "neutralize",
    "payment_auto_check_batch_size": "10",
    "payment_provider.balance.enabled": "1",
    "payment_provider.cardlink.enabled": "0",
    "payment_provider.crypto_pay.enabled": "0",
    "payment_provider.demo.enabled": "0",
    "payment_provider.platega.enabled": "0",
    "payment_provider.telegram_payments.enabled": "0",
    "payment_provider.telegram_stars.enabled": "0",
    "payment_provider.wata.enabled": "0",
    "payment_provider.yookassa.enabled": "0",
    "payments_enabled": "1",
    "scheduler_batch_size": "100",
    "telegram_link_domain": "t.me",
    "tmp_retention_days": "7",
    "update_blocked": "0",
    "update_notifications_enabled": "1",
    "worker_claim_lease_seconds": "120",
    "worker_concurrency": "4",
    "worker_event_batch_size": "100",
    "worker_heartbeat_seconds": "10",
    "worker_poll_interval_seconds": "1",
    "scheduler_catch_up_limit": "20",
    "worker_shutdown_grace_seconds": "30",
    "worker_workflow_batch_size": "100",
    "yadreno_admin_core_changes_enabled": "0",
}

_STOCK_PRODUCT_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "group_key": "default",
        "name_json": json.dumps(
            {"ru": stock_text('catalog.default_group', 'ru')},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        "description_json": "{}",
        "sort_order": 0,
    },
)

_STOCK_SCHEDULES: tuple[dict[str, Any], ...] = (
    {
        "schedule_key": "core.tmp_cleanup",
        "owner_type": "core",
        "owner_id": "core.scheduler",
        "schedule_type": "cron",
        "schedule_config": {"expression": "15 4 * * *"},
        "timezone": "UTC",
        "misfire_policy": "coalesce",
        "target_type": "job",
        "target_config": {
            "job_type": "core.temp_cleanup",
            "execution": {
                "actor_id": None,
                "source": "worker",
                "request_id": "stock:core.tmp_cleanup",
                "correlation_id": "stock:core.tmp_cleanup",
                "locale": "ru",
                "timezone": "UTC",
                "resource_id": None,
                "source_metadata": {},
            },
            "payload": {},
            "priority": -50,
            "timeout_seconds": 600,
            "max_attempts": 3,
        },
    },
)


def _schema_state(conn: sqlite3.Connection) -> int:
    """Accept only an empty schema or one final-baseline version record."""
    objects = conn.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    if not objects:
        return 0
    if not any(row["type"] == "table" and row["name"] == "schema_version" for row in objects):
        raise RuntimeError(
            "Refusing to initialize the clean baseline over an unversioned database"
        )
    rows = conn.execute("SELECT version FROM schema_version").fetchall()
    if len(rows) != 1 or type(rows[0]["version"]) is not int:
        raise RuntimeError("Unsupported gimnast schema metadata: expected one integer version")
    version = rows[0]["version"]
    if version != LATEST_VERSION:
        raise RuntimeError(
            f"Unsupported gimnast schema version {version}; expected {LATEST_VERSION}"
        )
    return version


def _preflight_existing_database() -> int:
    """Reject unsupported files before connection pragmas can change them."""
    path = Path(connection.DB_PATH)
    if not path.exists():
        return 0
    conn = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro", uri=True,
        timeout=connection.get_sqlite_busy_timeout_ms() / 1000,
    )
    conn.row_factory = sqlite3.Row
    try:
        return _schema_state(conn)
    finally:
        conn.close()


def get_current_version() -> int:
    """Read the supported baseline version without modifying the database."""
    return _preflight_existing_database()


def set_version(conn: sqlite3.Connection, version: int) -> None:
    """Persist one schema version row inside the caller transaction."""
    conn.execute("DELETE FROM schema_version")
    conn.execute("INSERT INTO schema_version(version) VALUES (?)", (int(version),))


def _seed_stock_data(
    conn: sqlite3.Connection, *, reset_page_flow: bool = False
) -> None:
    """Refresh installed language defaults without synthesizing missing translations."""
    language = get_installation_locale(conn)
    catalogs = {code: {page['page_key']: page for page in get_stock_pages(code)}
                for code in dict.fromkeys((*SUPPORTED_LANGUAGES, language))}
    for page in get_stock_pages(language):
        conn.execute(
            """INSERT INTO pages(page_key, guard_names, hook_names, access_policy)
            VALUES (?, ?, ?, ?) ON CONFLICT(page_key) DO UPDATE SET
                guard_names = excluded.guard_names, hook_names = excluded.hook_names,
                access_policy = excluded.access_policy, updated_at = CURRENT_TIMESTAMP
            WHERE ?""",
            (page['page_key'], json.dumps(page.get('guards', [])),
             json.dumps(page.get('hooks', [])), json.dumps(page.get('access_policy', {})), reset_page_flow),
        )
        installed = conn.execute(
            "SELECT locale FROM page_variants WHERE page_key = ? AND variant_key = 'default' ORDER BY id",
            (page['page_key'],),
        ).fetchall()
        locales = [row[0] for row in installed if row[0] in SUPPORTED_LANGUAGES]
        if reset_page_flow or not conn.execute(
            "SELECT 1 FROM page_variants WHERE page_key = ?", (page['page_key'],),
        ).fetchone():
            locales = list(dict.fromkeys((*locales, language)))
        for code in locales:
            _seed_page_variant(conn, catalogs[code][page['page_key']], code, reset_page_flow)
    for route_key, page_key, guards, hooks in _STOCK_ROUTES:
        conn.execute(
            """
            INSERT INTO page_routes (
                route_key, page_key, guard_names, hook_names, is_enabled
            ) VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(route_key) DO UPDATE SET
                page_key = excluded.page_key,
                guard_names = excluded.guard_names,
                hook_names = excluded.hook_names,
                is_enabled = 1,
                updated_at = CURRENT_TIMESTAMP
            WHERE ?
            """,
            (
                route_key, page_key, json.dumps(guards), json.dumps(hooks),
                reset_page_flow,
            ),
        )
    _seed_nonpage_data(conn)


def _seed_page_variant(conn, page, locale, reset_page_flow):
    conn.execute(
            """
            INSERT INTO page_variants (
                page_key, locale, variant_key, text_default,
                image_default, media_type_default, buttons_default
            ) VALUES (?, ?, 'default', ?, NULL, NULL, ?)
            ON CONFLICT(page_key, locale, variant_key) DO UPDATE SET
                text_default = excluded.text_default,
                image_default = excluded.image_default,
                media_type_default = excluded.media_type_default,
                buttons_default = excluded.buttons_default,
                is_enabled = CASE WHEN ? THEN 1 ELSE page_variants.is_enabled END,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                page["page_key"], locale, page["text"],
                json.dumps(page["buttons"], ensure_ascii=False),
                reset_page_flow,
            ),
        )


def _seed_nonpage_data(conn):
    conn.executemany(
        "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
        _DEFAULT_SETTINGS.items(),
    )
    conn.executemany(
        """
        INSERT OR IGNORE INTO schedule_definitions (
            schedule_key, owner_type, owner_id, is_system, status,
            schedule_type, schedule_config_json, timezone,
            misfire_policy, target_type, target_config_json, next_run_at
        ) VALUES (?, ?, ?, 1, 'active', ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """,
        (
            (
                item["schedule_key"], item["owner_type"], item["owner_id"],
                item["schedule_type"],
                json.dumps(item["schedule_config"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                item["timezone"], item["misfire_policy"], item["target_type"],
                json.dumps(item["target_config"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            )
            for item in _STOCK_SCHEDULES
        ),
    )
    conn.executemany(
        """
        INSERT OR IGNORE INTO product_groups(
            group_key, name_json, description_json, sort_order,
            is_visible, is_active, is_archived, is_system
        ) VALUES (?, ?, ?, ?, 1, 1, 0, 1)
        """,
        (
            (item["group_key"], item["name_json"], item["description_json"], int(item["sort_order"]))
            for item in stock_product_groups(get_installation_locale(conn))
        ),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO referral_levels(level) VALUES (?)",
        ((level,) for level in (1, 2, 3)),
    )


def stock_product_groups(language):
    return tuple({**item, 'name_json': json.dumps({language: stock_text('catalog.default_group', language)},
                                                ensure_ascii=False, sort_keys=True, separators=(',', ':'))}
                 for item in _STOCK_PRODUCT_GROUPS)


def _seed_identity_catalog(conn: sqlite3.Connection) -> None:
    """Seed localized identity labels and refresh exact code-owned core grants."""
    language = get_installation_locale(conn)
    conn.executemany(
        """
        INSERT INTO permissions (permission_key, description, is_system)
        VALUES (?, ?, 1)
        ON CONFLICT(permission_key) DO UPDATE SET
            is_system = 1,
            updated_at = CURRENT_TIMESTAMP
        """,
        ((item.key, stock_text('identity.permission.' + item.key, language)) for item in CORE_PERMISSIONS),
    )
    conn.executemany(
        """
        INSERT INTO roles (role_key, display_name, description, is_system)
        VALUES (?, ?, ?, 1)
        ON CONFLICT(role_key) DO UPDATE SET
            is_system = 1,
            updated_at = CURRENT_TIMESTAMP
        """,
        ((item.key, stock_text('identity.role.' + item.key + '.name', language),
          stock_text('identity.role.' + item.key + '.description', language)) for item in BUILTIN_ROLES),
    )

    for role_key, permission_keys in BUILTIN_ROLE_PERMISSIONS.items():
        conn.execute(
            """
            DELETE FROM role_permissions
            WHERE role_id = (SELECT id FROM roles WHERE role_key = ?)
              AND permission_id IN (
                  SELECT id FROM permissions WHERE permission_key LIKE 'core.%'
              )
            """,
            (role_key,),
        )
        conn.executemany(
            """
            INSERT OR IGNORE INTO role_permissions(role_id, permission_id)
            SELECT roles.id, permissions.id
            FROM roles, permissions
            WHERE roles.role_key = ? AND permissions.permission_key = ?
            """,
            ((role_key, permission_key) for permission_key in sorted(permission_keys)),
        )

    conn.execute(
        """
        INSERT OR IGNORE INTO user_roles(user_id, role_id)
        SELECT users.id, roles.id
        FROM users
        JOIN roles ON roles.role_key = 'user'
        WHERE users.merged_into_user_id IS NULL
        """
    )


def restore_stock_data(conn: sqlite3.Connection) -> None:
    """Restore current stock pages, routes, variant defaults, and missing settings."""
    _seed_stock_data(conn, reset_page_flow=True)
    _seed_identity_catalog(conn)


def _create_initial_schema(conn: sqlite3.Connection) -> None:
    """Execute the final DDL inside the caller's immediate transaction."""
    # executescript would commit the lock and schema check performed by the
    # caller. SQLite's own completeness check also keeps trigger bodies intact.
    statement = ""
    for line in (_SCHEMA_SQL + WEB_SCHEMA_SQL + '\n' + CORE_RETIRED_OWNER_SQL).splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("Incomplete initial schema statement")


def run_migrations(*, initial_locale: str | None = None) -> int:
    """Initialize or refresh the final baseline; development versions are rejected."""
    _preflight_existing_database()
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Repeat under the write lock: another startup may have initialized the
        # file after the read-only preflight.
        version = _schema_state(conn)
        if version == 0:
            language = normalize_locale(initial_locale if initial_locale is not None else
                                        getattr(connection.config, 'INSTALLATION_LANGUAGE', DEFAULT_LANGUAGE))
            if language not in SUPPORTED_LANGUAGES:
                raise ValueError('INSTALLATION_LANGUAGE must be ru or en')
            _create_initial_schema(conn)
            conn.execute("INSERT INTO settings(key, value) VALUES ('default_locale', ?)", (language,))
        _seed_stock_data(conn)
        _seed_identity_catalog(conn)
        if version == 0:
            set_version(conn, LATEST_VERSION)
    logger.info("Database schema is ready at version %s", LATEST_VERSION)
    return LATEST_VERSION


__all__ = [
    "DEFAULT_BROADCAST_STYLE_PROFILE",
    "LATEST_VERSION",
    "_STOCK_PRODUCT_GROUPS",
    "get_current_version",
    "run_migrations",
    "restore_stock_data",
    "set_version",
]
