"""Cache-aside resolution with absolute freshness and bounded per-code single-flight."""

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from psycopg.rows import class_row

from url_shortener.api.problems import Problem, not_found, unavailable
from url_shortener.domain.codes import is_valid_code
from url_shortener.domain.resolution import ResolvedLink
from url_shortener.storage.db import db_deadline
from url_shortener.storage.link_cache import FRESH_SECONDS, CacheEntry, safe_target

MAX_FLIGHTS = 200
SOURCE_DEADLINE = 1.0


@dataclass
class Flight:
    task: asyncio.Task
    waiters: int = 0


class Resolver:
    def __init__(self, pool, settings, metrics, *, cache=None, clock=time.time):
        self.pool, self.settings, self.metrics = pool, settings, metrics
        self.cache, self.clock = cache, clock
        self.flights: dict[str, Flight] = {}

    async def _read_source(self, code: str) -> ResolvedLink | None:
        async with self.pool.connection() as connection:
            async with connection.cursor(row_factory=class_row(ResolvedLink)) as cursor:
                self.metrics["source_reads"] += 1
                await cursor.execute(
                    "SELECT link_id, code, target_url, state, expires_at, version "
                    "FROM links.resolvable WHERE code = %s",
                    (code,),
                )
                return await cursor.fetchone()

    def _decide(self, link: ResolvedLink | None, now: float) -> ResolvedLink:
        if link is None or link.state in {"blocked", "deleted"}:
            raise not_found()
        if link.state == "disabled" or (
            link.expires_at is not None and link.expires_at.timestamp() <= now
        ):
            raise Problem(410, "link_gone", "This link is disabled or expired.")
        if not safe_target(link.target_url):
            self.metrics["unsafe_stored_target"] += 1
            raise unavailable()
        return link

    async def _fill(self, code: str) -> CacheEntry | None:
        async with db_deadline(self.settings.request_deadline):
            for _ in range(2):
                anchor = self.clock()  # Before pool acquisition AND the primary statement snapshot.
                link = await self._read_source(code)
                if link is None:
                    return None
                deadline = anchor + FRESH_SECONDS
                # An already-expired record can be cached as a negative answer for 60 seconds.
                if link.expires_at is not None and link.expires_at.timestamp() > anchor:
                    deadline = min(deadline, link.expires_at.timestamp())
                entry = CacheEntry(link, datetime.fromtimestamp(deadline, UTC))
                if deadline <= self.clock():
                    self.metrics["source_overdue"] += 1
                    continue
                if self.cache is not None:
                    await self.cache.put(entry, clock=self.clock)
                if deadline > self.clock():
                    return entry
                self.metrics["source_overdue"] += 1
        raise unavailable()

    def _finished(self, code: str, flight: Flight) -> None:
        if self.flights.get(code) is flight:
            self.flights.pop(code)
        if not flight.task.cancelled():
            flight.task.exception()  # Observe failures even if every waiting request has left.

    async def _source(self, code: str) -> CacheEntry | None:
        flight = self.flights.get(code)
        if flight is None:
            if len(self.flights) >= self.settings.max_flights:
                self.metrics["flight_rejects"] += 1
                raise unavailable()
            flight = Flight(asyncio.create_task(self._fill(code)))
            self.flights[code] = flight
            flight.task.add_done_callback(lambda _: self._finished(code, flight))
        flight.waiters += 1
        try:
            return await asyncio.shield(flight.task)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            # A shared task stopped (e.g. shutdown); this request wasn't cancelled.
            raise unavailable() from None
        finally:
            flight.waiters -= 1
            if flight.waiters == 0 and not flight.task.done():
                # New arrivals must not join a task while its cancellation tears down SQL.
                if self.flights.get(code) is flight:
                    del self.flights[code]
                flight.task.cancel()
                await asyncio.gather(flight.task, return_exceptions=True)

    async def resolve(self, code: str) -> ResolvedLink:
        if not is_valid_code(code):
            raise not_found()
        if self.cache is not None:
            entry = await self.cache.get(code, now=self.clock())
            if entry is not None:
                now = self.clock()
                if entry.valid_until.timestamp() > now:
                    return self._decide(entry.link, now)
        entry = await self._source(code)
        now = self.clock()
        if entry is not None and entry.valid_until.timestamp() <= now:
            raise unavailable()
        return self._decide(None if entry is None else entry.link, now)

    async def close(self) -> None:
        tasks = [flight.task for flight in self.flights.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.flights.clear()
