"""Owner-authorized, zero-filled recorded-redirect statistics."""

import re
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from url_shortener.api.auth import authenticate
from url_shortener.api.lifecycle import resource_id
from url_shortener.api.openapi_security import (
    OWNED_READ_DESCRIPTION,
    OWNED_READ_RESPONSES,
    SESSION_READ,
)
from url_shortener.api.problems import Problem, not_found

router = APIRouter(prefix="/api/v1/links", tags=["links"])


def stats_range(query, *, today: date) -> tuple[date, date]:
    try:
        if any(key not in {"from", "to"} or len(query.getlist(key)) != 1 for key in query):
            raise ValueError
        values = {}
        for key, fallback in (
            ("from", today - timedelta(days=6)),
            ("to", today + timedelta(days=1)),
        ):
            text = query.get(key)
            if text is not None and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text) is None:
                raise ValueError
            values[key] = fallback if text is None else date.fromisoformat(text)
        start, end = values["from"], values["to"]
        if not (
            0 < (end - start).days <= 90
            and end <= today + timedelta(days=1)
            and start >= today - timedelta(days=365)
        ):
            raise ValueError
        return start, end
    except ValueError, OverflowError:
        raise Problem(
            400, "invalid_query", "Use a UTC date range of 1–90 days within retained history."
        ) from None


@router.get(
    "/{id}/stats",
    summary="Read your link statistics",
    description=OWNED_READ_DESCRIPTION,
    responses=OWNED_READ_RESPONSES,
    openapi_extra={"security": SESSION_READ},
)
async def get_stats(id: str, request: Request):
    actor = await authenticate(request)
    link_id = resource_id(id)
    start, end = stats_range(request.query_params, today=datetime.now(UTC).date())
    async with request.app.state.pool.connection() as connection:
        cursor = await connection.execute(
            "SELECT l.id, d.day, d.count, d.last_occurred_at FROM links.links l "
            "LEFT JOIN analytics.daily_link_clicks d ON d.link_id=l.id AND d.day >= %s "
            "AND d.day < %s WHERE l.id=%s AND l.owner_id=%s ORDER BY d.day",
            (start, end, link_id, actor.id),
        )
        rows = await cursor.fetchall()
    if not rows:
        raise not_found()
    counts = {row[1]: row[2] for row in rows if row[1] is not None}
    latest = max((row[3] for row in rows if row[3] is not None), default=None)
    return JSONResponse(
        {
            "daily": [
                {
                    "day": (start + timedelta(days=i)).isoformat(),
                    "count": counts.get(start + timedelta(days=i), 0),
                }
                for i in range((end - start).days)
            ],
            "referrers": [],
            "devices": [],
            "as_of": datetime.now(UTC).isoformat(),
            "updated_through": latest.isoformat() if latest else None,
            "may_be_incomplete": True,
        },
        headers={"Cache-Control": "no-store"},
    )
