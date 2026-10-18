CREATE SCHEMA identity;
CREATE SCHEMA links;

CREATE TABLE identity.users (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    provider text NOT NULL CHECK (provider ~ '^[a-z][a-z0-9-]{0,31}$'),
    provider_user_id bigint NOT NULL CHECK (provider_user_id > 0),
    role text NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, provider_user_id)
);

CREATE TABLE links.links (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code text COLLATE "C" NOT NULL UNIQUE CHECK (code ~ '^[a-z0-9]{8}$'),
    owner_id uuid NOT NULL REFERENCES identity.users (id),
    target_url text CHECK (char_length(target_url) <= 2048 AND target_url ~* '^https?://'),
    state text NOT NULL DEFAULT 'active'
        CHECK (state IN ('active', 'disabled', 'blocked', 'deleted')),
    expires_at timestamptz,
    version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    -- A deleted code remains reserved, but its destination is removed.
    CONSTRAINT links_target_iff_not_deleted CHECK ((state = 'deleted') = (target_url IS NULL))
);

CREATE INDEX links_owner_page ON links.links (owner_id, created_at DESC, id DESC);

CREATE TABLE links.creation_quotas (
    owner_id uuid NOT NULL REFERENCES identity.users (id),
    utc_day date NOT NULL,
    created_count integer NOT NULL CHECK (created_count >= 0),
    PRIMARY KEY (owner_id, utc_day)
);

CREATE TABLE links.creation_requests (
    owner_id uuid NOT NULL REFERENCES identity.users (id),
    idempotency_key uuid NOT NULL,
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    response_status smallint NOT NULL CHECK (response_status IN (201, 422)),
    response_body jsonb NOT NULL CHECK (jsonb_typeof(response_body) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    -- The API will set this using the same retention rule as receipt cleanup.
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    PRIMARY KEY (owner_id, idempotency_key)
);

CREATE INDEX creation_requests_expiry ON links.creation_requests (expires_at);

-- Keep states visible so resolution can distinguish Not Found from Gone.
CREATE VIEW links.resolvable AS
SELECT id AS link_id, code, target_url, state, expires_at, version
FROM links.links;
