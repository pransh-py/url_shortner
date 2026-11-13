"""The owner list traverses real PostgreSQL rows under the Stage 3 session boundary."""

from base64 import urlsafe_b64encode
from datetime import timedelta

import pytest

pytestmark = pytest.mark.integration
LIST = "/api/v1/links"


def test_list_authentication_foreign_cursor_filters_and_tombstones(session_lab):
    lab = session_lab

    async def scenario(app, client):
        assert (await client.get(LIST)).status_code == 401
        owner = await lab.signin(client, user_id=202)
        async with lab.client(app) as other:
            foreign = await lab.signin(other, user_id=101)
            for user, created_at, rows in (
                (owner, "2025-01-01T00:00:00Z", [("owner001", "active"), ("owner002", "blocked")]),
                (
                    foreign,
                    "2024-01-01T00:00:00Z",
                    [
                        ("other001", "disabled"),
                        ("other002", "deleted"),
                        ("other003", "active"),
                    ],
                ),
            ):
                with lab.observer.cursor() as cursor:
                    cursor.executemany(
                        "INSERT INTO links.links (owner_id, code, state, target_url, created_at) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        [
                            (
                                user["user"]["id"],
                                code,
                                state,
                                None if state == "deleted" else "https://example.com/docs",
                                created_at,
                            )
                            for code, state in rows
                        ],
                    )

            first = await client.get(LIST, params={"limit": 1})
            assert first.status_code == 200
            assert first.headers["cache-control"] == "no-store"
            page = first.json()
            assert page["next_cursor"]
            second = await client.get(LIST, params={"limit": 1, "cursor": page["next_cursor"]})
            assert second.json()["next_cursor"] is None
            assert {row["code"] for row in page["items"] + second.json()["items"]} == {
                "owner001",
                "owner002",
            }
            blocked = await client.get(LIST, params={"state": "blocked"})
            assert [row["code"] for row in blocked.json()["items"]] == ["owner002"]

            foreign_page = await other.get(LIST, params={"cursor": page["next_cursor"]})
            assert foreign_page.status_code == 200
            assert {row["code"] for row in foreign_page.json()["items"]} == {"other001", "other003"}
            exact_page = await other.get(LIST, params={"limit": 1, "state": "disabled"})
            assert [row["code"] for row in exact_page.json()["items"]] == ["other001"]
            assert exact_page.json()["next_cursor"] is None
            assert [
                row["code"]
                for row in (await other.get(LIST, params={"state": "active"})).json()["items"]
            ] == ["other003"]

    lab.run(scenario)


def test_list_rejects_invalid_query_and_cursor_encodings(session_lab):
    async def scenario(app, client):
        await session_lab.signin(client)
        valid_bytes = b"\x01" + bytes(24)
        canonical = urlsafe_b64encode(valid_bytes).decode().rstrip("=")
        invalid_cursors = (
            "!" + canonical[1:],
            canonical + "=",
            canonical[:-1] + "B",
            urlsafe_b64encode(valid_bytes[:-1]).decode().rstrip("="),
            urlsafe_b64encode(valid_bytes + b"\x00").decode().rstrip("="),
            urlsafe_b64encode(b"\x02" + bytes(24)).decode().rstrip("="),
            urlsafe_b64encode(b"\x01\x7f" + b"\xff" * 7 + bytes(16)).decode().rstrip("="),
        )
        for invalid in invalid_cursors:
            result = await client.get(LIST, params={"cursor": invalid})
            assert (result.status_code, result.json()["code"]) == (400, "invalid_cursor")
        for query in (
            "limit=0",
            "limit=101",
            "limit=1.5",
            "limit=1&limit=2",
            "state=deleted",
            "state=active&state=active",
            "cursor=x&cursor=y",
            "owner_id=somebody-else",
        ):
            result = await client.get(f"{LIST}?{query}")
            assert (result.status_code, result.json()["code"]) == (400, "invalid_query")

    session_lab.run(scenario)


def test_keyset_walk_keeps_seeded_rows_once_with_ties_and_concurrent_inserts(session_lab):
    lab = session_lab

    async def scenario(app, client):
        user = await lab.signin(client)
        owner_id = user["user"]["id"]
        lab.observer.execute(
            "INSERT INTO links.links (owner_id, code, target_url, created_at) "
            "SELECT %s, 's' || lpad(n::text, 7, '0'), 'https://example.com/docs', "
            "'2025-01-01T00:00:00Z'::timestamptz + (n / 4) * interval '1 microsecond' "
            "FROM generate_series(1, 1050) AS n",
            (owner_id,),
        )
        seeded_rows = lab.observer.execute(
            "SELECT id, created_at FROM links.links WHERE owner_id = %s "
            "ORDER BY created_at DESC, id DESC",
            (owner_id,),
        ).fetchall()
        expected = [str(link_id) for link_id, _ in seeded_rows]

        first = await client.get(LIST, params={"limit": 100})
        assert first.status_code == 200
        pages = [first.json()]
        assert pages[0]["next_cursor"] is not None

        # These commit between requests through the observer's separate connection.
        inserted = {}
        for code, timestamp in (
            ("newhead1", seeded_rows[0][1] + timedelta(seconds=1)),
            ("newseen1", seeded_rows[7][1]),
            ("newseen2", seeded_rows[42][1]),
            ("newnext1", seeded_rows[113][1]),
            ("newnext2", seeded_rows[205][1]),
        ):
            inserted[code] = str(
                lab.observer.execute(
                    "INSERT INTO links.links (owner_id, code, target_url, created_at) "
                    "VALUES (%s, %s, 'https://example.com/new', %s) RETURNING id",
                    (owner_id, code, timestamp),
                ).fetchone()[0]
            )

        while pages[-1]["next_cursor"]:
            assert len(pages) < 20
            response = await client.get(
                LIST, params={"limit": 100, "cursor": pages[-1]["next_cursor"]}
            )
            assert response.status_code == 200
            pages.append(response.json())

        ids = [row["id"] for page in pages for row in page["items"]]
        assert len(ids) == len(set(ids))
        seeded = set(expected)
        assert [item for item in ids if item in seeded] == expected
        assert set(ids) - seeded == {inserted["newnext1"], inserted["newnext2"]}

    lab.run(scenario)
