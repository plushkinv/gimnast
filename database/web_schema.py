"""Server-owned browser authentication tables in the clean installation schema."""

WEB_SCHEMA_SQL = """
CREATE TABLE account_link_requests (
    token_hash TEXT PRIMARY KEY,
    session_hash TEXT NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    bot_id INTEGER NOT NULL,
    telegram_id INTEGER,
    telegram_username TEXT,
    telegram_first_name TEXT,
    telegram_last_name TEXT,
    target_user_id INTEGER REFERENCES users(id) ON DELETE RESTRICT,
    target_credential_version INTEGER,
    telegram_confirmed_at INTEGER,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending', 'confirmed', 'completed', 'cancelled')),
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    completed_at INTEGER,
    result_user_id INTEGER REFERENCES users(id) ON DELETE RESTRICT
);
CREATE TABLE account_merges (
    source_user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE RESTRICT,
    target_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    link_token_hash TEXT NOT NULL UNIQUE REFERENCES account_link_requests(token_hash),
    created_at INTEGER NOT NULL,
    ancestry_json TEXT NOT NULL,
    CHECK(source_user_id != target_user_id)
);
CREATE TABLE web_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    telegram_id INTEGER CHECK (telegram_id > 0),
    auth_kind TEXT NOT NULL CHECK (auth_kind IN ('mini_app', 'oidc', 'password')),
    csrf_token TEXT NOT NULL,
    proof_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    credential_version INTEGER NOT NULL DEFAULT 0 CHECK (credential_version >= 0)
);
CREATE INDEX web_sessions_expiry ON web_sessions(expires_at);
CREATE TABLE web_login_attempts (
    state_hash TEXT PRIMARY KEY,
    browser_hash TEXT NOT NULL,
    nonce TEXT NOT NULL,
    verifier TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE web_auth_proofs (
    proof_hash TEXT PRIMARY KEY,
    expires_at INTEGER NOT NULL
);

CREATE TABLE account_credentials (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE RESTRICT,
    phone TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    phone_verified INTEGER NOT NULL CHECK (phone_verified IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    updated_at INTEGER NOT NULL
);
CREATE TABLE auth_rate_limits (
    bucket TEXT PRIMARY KEY,
    window_start INTEGER NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0)
);
CREATE TABLE auth_challenges (
    id TEXT PRIMARY KEY, phone TEXT NOT NULL, purpose TEXT NOT NULL
        CHECK(purpose IN ('register', 'reset', 'credentials')),
    session_hash TEXT, user_id INTEGER REFERENCES users(id) ON DELETE RESTRICT,
    method TEXT NOT NULL CHECK(method IN ('ucaller', 'smsaero_mobile', 'smsaero_sms')),
    code_hash TEXT, proof_hash TEXT UNIQUE, provider_request_id TEXT,
    provider_config_hash TEXT NOT NULL,
    provider_state TEXT NOT NULL DEFAULT 'waiting'
        CHECK(provider_state IN ('waiting', 'code_required', 'confirmed', 'failed')),
    next_provider_check_at INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK(state IN ('sending', 'sent', 'failed', 'unknown', 'verified', 'used')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 5),
    created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
    verified_at INTEGER, used_at INTEGER,
    CHECK((method = 'smsaero_mobile' AND code_hash IS NULL)
        OR (method != 'smsaero_mobile' AND code_hash IS NOT NULL)),
    CHECK((purpose = 'credentials' AND session_hash IS NOT NULL AND user_id IS NOT NULL)
        OR (purpose != 'credentials' AND session_hash IS NULL AND user_id IS NULL))
);
CREATE INDEX auth_challenges_expiry ON auth_challenges(expires_at);
CREATE UNIQUE INDEX auth_challenges_provider
    ON auth_challenges(method, provider_config_hash, provider_request_id);
"""
