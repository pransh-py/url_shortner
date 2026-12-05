"""Keep a frozen database socket from outliving the request that owns its work."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar

import psycopg
from psycopg.pq import TransactionStatus

DB_DEADLINE: ContextVar[float | None] = ContextVar("db_deadline", default=None)


class DatabaseDeadline(psycopg.OperationalError):
    """The connection's protocol outcome is uncertain; the pool must discard it."""


@asynccontextmanager
async def db_deadline(seconds):
    deadline = asyncio.get_running_loop().time() + seconds
    current = DB_DEADLINE.get()
    deadline = min(current, deadline) if current is not None else deadline
    token = DB_DEADLINE.set(deadline)
    try:
        async with asyncio.timeout_at(deadline):
            yield
    finally:
        DB_DEADLINE.reset(token)


class BoundedAsyncConnection(psycopg.AsyncConnection):
    default_wait_cap = 1.5
    bound_metrics = None

    async def wait(self, gen, interval=0.1, timeout=None):
        loop = asyncio.get_running_loop()
        deadline = DB_DEADLINE.get()
        effective = self.default_wait_cap if deadline is None else deadline - loop.time() - 0.05
        if timeout is not None:
            effective = min(effective, timeout)
        begin = loop.time()
        try:
            if effective <= 0:
                raise DatabaseDeadline("Database request deadline exceeded")
            return await super().wait(gen, interval=interval, timeout=effective)
        except BaseException as error:
            if isinstance(error, asyncio.CancelledError) and self.bound_metrics is not None:
                self.bound_metrics["db_cancel_path"] += 1
                self.bound_metrics["db_cancel_seconds"] += loop.time() - begin
            if not getattr(error, "sqlstate", None) or self.info.transaction_status in (
                TransactionStatus.ACTIVE,
                TransactionStatus.UNKNOWN,
            ):
                # wait() has unwound its selector registration before this close.
                # A COMMIT timeout can follow a successful commit; the saved
                # idempotency receipt remains authoritative when the client retries.
                await self.close()
                if self.bound_metrics is not None:
                    self.bound_metrics["db_discards"] += 1
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise DatabaseDeadline("Database request deadline exceeded") from None
            raise
