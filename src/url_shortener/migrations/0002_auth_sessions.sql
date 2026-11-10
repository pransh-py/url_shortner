ALTER TABLE identity.users ADD COLUMN provider_login text
    CHECK (provider_login ~ '^[A-Za-z0-9-]{1,39}$');

CREATE TABLE identity.oauth_attempts (
    state_hash bytea PRIMARY KEY CHECK (octet_length(state_hash) = 32),
    nonce_hash bytea NOT NULL CHECK (octet_length(nonce_hash) = 32),
    code_verifier text NOT NULL CHECK (code_verifier ~ '^[A-Za-z0-9_-]{43,128}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
        CHECK (expires_at > created_at AND expires_at <= created_at + interval '10 minutes')
);
CREATE INDEX oauth_attempts_expiry ON identity.oauth_attempts (expires_at);

CREATE TABLE identity.sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    user_id uuid NOT NULL REFERENCES identity.users (id),
    csrf_token text NOT NULL CHECK (csrf_token ~ '^[A-Za-z0-9_-]{43}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    absolute_expires_at timestamptz NOT NULL
        CHECK (absolute_expires_at > created_at
            AND absolute_expires_at <= created_at + interval '7 days'),
    revoked_at timestamptz
);
CREATE INDEX sessions_user_live ON identity.sessions (user_id) WHERE revoked_at IS NULL;
CREATE INDEX sessions_absolute_expiry ON identity.sessions (absolute_expires_at);
