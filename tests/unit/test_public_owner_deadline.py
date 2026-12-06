"""Owner setup must cancel a queued lease within the same HTTP request budget."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from url_shortener.api.public_links import anonymous_owner


def test_public_owner_lookup_has_a_deadline_even_while_waiting_for_a_connection():
    async def run():
        closed = []

        class BlockedPool:
            @asynccontextmanager
            async def connection(self):
                try:
                    await asyncio.Event().wait()
                    yield
                finally:
                    closed.append(True)

        with pytest.raises(TimeoutError):
            await anonymous_owner(BlockedPool(), deadline=asyncio.get_running_loop().time() + 0.01)
        assert closed == [True]

    asyncio.run(run())
