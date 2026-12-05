"""Deduplication and the daily increment commit together, before queue acknowledgment."""

from url_shortener.contracts.events import ResolutionEvent


class RejectedEvent(ValueError):
    """An event is outside retention/clock bounds or reuses an ID inconsistently."""


def record_event(connection, event: ResolutionEvent, settings) -> bool:
    with connection.transaction():
        connection.execute(
            "SELECT set_config('statement_timeout', %s, true)",
            (str(settings.worker_statement_timeout_ms),),
        )
        connection.execute("SET LOCAL lock_timeout = '1s'")
        acceptable = connection.execute(
            "SELECT %s::timestamptz >= now() - make_interval(days => %s) "
            "AND %s::timestamptz <= now() + make_interval(secs => %s)",
            (
                event.occurred_at,
                settings.raw_retention_days,
                event.occurred_at,
                settings.event_future_allowance_seconds,
            ),
        ).fetchone()[0]
        # Both acceptance and cleanup use the database clock and occurred_at. After
        # dedup retention elapses, an old replay cannot become a new counted event.
        # The small future allowance tolerates bounded producer clock skew.
        if not acceptable:
            raise RejectedEvent("event_time_rejected")
        inserted = connection.execute(
            "INSERT INTO analytics.click_events (event_id, link_id, occurred_at) "
            "VALUES (%s, %s, %s) ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
            (event.event_id, event.link_id, event.occurred_at),
        ).fetchone()
        if inserted is None:
            current = connection.execute(
                "SELECT link_id, occurred_at FROM analytics.click_events WHERE event_id=%s",
                (event.event_id,),
            ).fetchone()
            if current != (event.link_id, event.occurred_at):
                raise RejectedEvent("event_id_conflict")
            return False
        connection.execute(
            "INSERT INTO analytics.daily_link_clicks (link_id, day, count, last_occurred_at) "
            "VALUES (%s, (%s::timestamptz AT TIME ZONE 'UTC')::date, 1, %s) "
            "ON CONFLICT (link_id, day) DO UPDATE SET "
            "count=analytics.daily_link_clicks.count + 1, "
            "last_occurred_at=GREATEST(analytics.daily_link_clicks.last_occurred_at, "
            "excluded.last_occurred_at)",
            (event.link_id, event.occurred_at, event.occurred_at),
        )
        return True


def cleanup_batch(connection, settings, *, limit=1000) -> dict[str, int]:
    if not 1 <= limit <= 1000:
        raise ValueError("Cleanup batch must contain 1..1000 rows")
    result = {}
    with connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '5s'")
        connection.execute("SET LOCAL lock_timeout = '500ms'")
        for table, predicate, days in (
            (
                "click_events",
                "occurred_at < now() - make_interval(days => %s)",
                settings.raw_retention_days + 1,
            ),
            (
                "daily_link_clicks",
                "day < (now() AT TIME ZONE 'UTC')::date - %s",
                settings.aggregate_retention_days,
            ),
        ):
            # Table/predicate come from this fixed allowlist, never a request.
            cursor = connection.execute(
                f"WITH expired AS (SELECT ctid FROM analytics.{table} WHERE {predicate} "
                f"LIMIT %s FOR UPDATE SKIP LOCKED) DELETE FROM analytics.{table} t "
                "USING expired WHERE t.ctid=expired.ctid",
                (days, limit),
            )
            result[table] = cursor.rowcount
    return result
