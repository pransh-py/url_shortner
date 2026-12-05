"""Validate runtime grants before a new connection can enter an application pool."""

from typing import Literal

Service = Literal["management", "redirect", "worker"]
MANAGEMENT_TABLES = (
    "identity.users",
    "identity.oauth_attempts",
    "identity.sessions",
    "links.links",
    "links.creation_quotas",
    "links.creation_requests",
)
TABLE_PRIVS = "SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN"
COLUMN_PRIVS = "SELECT, INSERT, UPDATE, REFERENCES"

# Catalog reads need no access to the protected table contents. Check inherited
# ownership too: a login can have owner powers without being the recorded owner.
ROLE_QUERY = """
WITH target AS (SELECT to_regrole(%s) AS group_id),
policy AS (SELECT %s::text AS table_privs, %s::text AS column_privs), relations AS (
    SELECT c.oid, c.relowner, n.nspname || '.' || c.relname AS name
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('identity', 'links', 'public', 'analytics')
      AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
), me AS (
    SELECT r.*, d.datdba FROM pg_roles r CROSS JOIN pg_database d
    WHERE r.rolname = current_user AND d.datname = current_database()
)
SELECT
    NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
    AND NOT pg_has_role(current_user, datdba, 'MEMBER')
    AND NOT has_database_privilege(current_user, current_database(), 'CREATE, TEMP')
    AND pg_has_role(current_user, group_id, 'USAGE')
    AND NOT EXISTS (
        SELECT 1 FROM pg_roles other
        WHERE other.oid <> me.oid AND other.oid <> group_id
          AND pg_has_role(current_user, other.oid, 'MEMBER')
    )
    AND EXISTS (
        SELECT 1 FROM pg_auth_members WHERE member = me.oid AND roleid = group_id
    )
    AND NOT EXISTS (
        SELECT 1 FROM pg_auth_members WHERE member = me.oid AND roleid = group_id
        AND (admin_option OR set_option OR NOT inherit_option)
    )
    AND (SELECT count(*) = 4 AND bool_and(NOT has_schema_privilege(current_user, oid, 'CREATE'))
         FROM pg_namespace WHERE nspname IN ('identity', 'links', 'public', 'analytics'))
    AND NOT EXISTS (
        SELECT 1 FROM relations WHERE pg_has_role(current_user, relowner, 'MEMBER')
    )
    AND NOT EXISTS (
        SELECT 1 FROM relations WHERE name LIKE 'public.%%'
        AND (has_table_privilege(current_user, oid, table_privs)
             OR has_any_column_privilege(current_user, oid, column_privs))
    )
    AND CASE WHEN %s = 'management' THEN (
        SELECT count(*) = 6 AND bool_and(
            has_table_privilege(current_user, oid, 'SELECT')
            AND has_table_privilege(current_user, oid, 'INSERT')
            AND has_table_privilege(current_user, oid, 'UPDATE')
            AND has_table_privilege(current_user, oid, 'DELETE')
            AND NOT has_table_privilege(
                current_user, oid, 'TRUNCATE, REFERENCES, TRIGGER, MAINTAIN'
            )
            AND NOT has_any_column_privilege(current_user, oid, 'REFERENCES')
            AND NOT has_table_privilege(
                current_user, oid,
                'SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION, '
                'UPDATE WITH GRANT OPTION, DELETE WITH GRANT OPTION'
            )
            AND NOT has_any_column_privilege(
                current_user, oid,
                'SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION, UPDATE WITH GRANT OPTION'
            )
        ) FROM relations WHERE name = ANY(%s)
    ) AND NOT EXISTS (
        SELECT 1 FROM relations WHERE
        has_table_privilege(current_user, oid, 'TRUNCATE, REFERENCES, TRIGGER, MAINTAIN')
        OR has_any_column_privilege(current_user, oid, 'REFERENCES')
    ) AND (
        SELECT count(*) = 1 AND bool_and(
            has_table_privilege(current_user, oid, 'SELECT')
            AND NOT has_table_privilege(current_user, oid, 'SELECT WITH GRANT OPTION')
            AND NOT has_any_column_privilege(current_user, oid, 'SELECT WITH GRANT OPTION')
        ) FROM relations WHERE name = 'analytics.daily_link_clicks'
    ) AND NOT EXISTS (
        SELECT 1 FROM relations WHERE name LIKE 'analytics.%%' AND (
            (name <> 'analytics.daily_link_clicks' AND (
                has_table_privilege(current_user, oid, table_privs)
                OR has_any_column_privilege(current_user, oid, column_privs)))
            OR has_table_privilege(current_user, oid, 'INSERT, UPDATE, DELETE')
            OR has_any_column_privilege(current_user, oid, 'INSERT, UPDATE')
        )
    ) ELSE (
        (SELECT count(*) = 1 AND bool_and(
            has_table_privilege(current_user, oid, 'SELECT')
            AND NOT has_table_privilege(current_user, oid, 'SELECT WITH GRANT OPTION')
            AND NOT has_any_column_privilege(current_user, oid, 'SELECT WITH GRANT OPTION')
         )
         FROM relations WHERE name = 'links.resolvable')
        AND NOT EXISTS (
            SELECT 1 FROM relations WHERE name <> 'links.resolvable'
            AND (has_table_privilege(current_user, oid, table_privs)
                 OR has_any_column_privilege(current_user, oid, column_privs))
        )
        AND NOT EXISTS (
            SELECT 1 FROM relations WHERE name = 'links.resolvable'
            AND (has_table_privilege(
                current_user, oid,
                'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN'
            ) OR has_any_column_privilege(current_user, oid, 'INSERT, UPDATE, REFERENCES'))
        )
    ) END
FROM me CROSS JOIN target CROSS JOIN policy
"""

# Reuse the same role/schema/ownership checks, with a strict worker relation allowlist.
WORKER_QUERY = (
    ROLE_QUERY[: ROLE_QUERY.index("    AND CASE WHEN")]
    + """
    AND (SELECT count(*)=2 AND bool_and(
        has_table_privilege(current_user, oid, 'SELECT')
        AND has_table_privilege(current_user, oid, 'INSERT')
        AND has_table_privilege(current_user, oid, 'UPDATE')
        AND has_table_privilege(current_user, oid, 'DELETE')
    ) FROM relations WHERE name = ANY(%s))
    AND NOT EXISTS (
        SELECT 1 FROM relations WHERE
        (NOT name = ANY(%s) AND (
            has_table_privilege(current_user, oid, table_privs)
            OR has_any_column_privilege(current_user, oid, column_privs)))
        OR has_table_privilege(current_user, oid,
            'TRUNCATE, REFERENCES, TRIGGER, MAINTAIN, SELECT WITH GRANT OPTION, '
            'INSERT WITH GRANT OPTION, UPDATE WITH GRANT OPTION, DELETE WITH GRANT OPTION')
        OR has_any_column_privilege(current_user, oid,
            'REFERENCES, SELECT WITH GRANT OPTION, INSERT WITH GRANT OPTION, '
            'UPDATE WITH GRANT OPTION')
    )
FROM me CROSS JOIN target CROSS JOIN policy
"""
)
ANALYTICS_TABLES = ["analytics.click_events", "analytics.daily_link_clicks"]


# Management accepts additive row grants on new application tables so old tasks
# can keep connecting during expand-compatible migrations. Redirect grants are
# an explicit allowlist: deploy a validator accepting new grants before adding them.


class RuntimeRoleError(Exception):
    """The database login has missing or excessive runtime privileges."""


def validate_runtime_role_sync(connection, *, service: Service) -> None:
    if service != "worker":
        raise ValueError("The synchronous runtime is worker-only")
    row = connection.execute(
        WORKER_QUERY,
        ("urlshort_worker", TABLE_PRIVS, COLUMN_PRIVS, ANALYTICS_TABLES, ANALYTICS_TABLES),
    ).fetchone()
    if row is None or row[0] is not True:
        raise RuntimeRoleError("Runtime database permissions rejected")


async def validate_runtime_role(connection, *, service: Service) -> None:
    if service not in ("management", "redirect", "worker"):
        raise ValueError("Unknown runtime service")
    cursor = await connection.execute(
        WORKER_QUERY if service == "worker" else ROLE_QUERY,
        (f"urlshort_{service}", TABLE_PRIVS, COLUMN_PRIVS, ANALYTICS_TABLES, ANALYTICS_TABLES)
        if service == "worker"
        else (f"urlshort_{service}", TABLE_PRIVS, COLUMN_PRIVS, service, list(MANAGEMENT_TABLES)),
    )
    row = await cursor.fetchone()
    if row is None or row[0] is not True:
        raise RuntimeRoleError("Runtime database permissions rejected")
