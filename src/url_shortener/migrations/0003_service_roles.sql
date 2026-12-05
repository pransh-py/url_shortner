-- Cluster-level roles are provisioned explicitly by ops.roles, not by migrations.
DO $roles$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'urlshort_management' AND NOT rolcanlogin)
       OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'urlshort_redirect' AND NOT rolcanlogin) THEN
        RAISE EXCEPTION 'Runtime groups missing: run python -m url_shortener.ops.roles first';
    END IF;
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO urlshort_management, urlshort_redirect', current_database());
END;
$roles$;

REVOKE ALL ON SCHEMA public, identity, links FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA identity, links FROM PUBLIC;
REVOKE ALL ON SCHEMA identity, links FROM urlshort_management, urlshort_redirect;
REVOKE ALL ON ALL TABLES IN SCHEMA identity, links FROM urlshort_management, urlshort_redirect;

GRANT USAGE ON SCHEMA identity, links TO urlshort_management;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    identity.users, identity.oauth_attempts, identity.sessions,
    links.links, links.creation_quotas, links.creation_requests
TO urlshort_management;

GRANT USAGE ON SCHEMA links TO urlshort_redirect;
GRANT SELECT ON links.resolvable TO urlshort_redirect;
