-- Provision the cluster role separately; a migrator never creates login credentials.
DO $worker$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='urlshort_worker' AND NOT rolcanlogin) THEN
        RAISE EXCEPTION 'Worker group missing: run python -m url_shortener.ops.roles first';
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO urlshort_worker', current_database());
END;
$worker$;

CREATE SCHEMA analytics;
CREATE TABLE analytics.click_events (
    event_id uuid PRIMARY KEY,
    link_id uuid NOT NULL,
    occurred_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX click_events_retention ON analytics.click_events (occurred_at);
CREATE TABLE analytics.daily_link_clicks (
    link_id uuid NOT NULL,
    day date NOT NULL,
    count bigint NOT NULL CHECK (count > 0),
    last_occurred_at timestamptz NOT NULL,
    PRIMARY KEY (link_id, day)
);
CREATE INDEX daily_link_clicks_retention ON analytics.daily_link_clicks (day);

REVOKE ALL ON SCHEMA analytics FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA analytics FROM PUBLIC;
GRANT USAGE ON SCHEMA analytics TO urlshort_worker, urlshort_management;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA analytics TO urlshort_worker;
GRANT SELECT ON analytics.daily_link_clicks TO urlshort_management;
