"""Date windows are bounded UTC calendar ranges, not arbitrary SQL inputs."""

from datetime import date

import pytest
from starlette.datastructures import QueryParams

from url_shortener.api.problems import Problem
from url_shortener.api.stats import stats_range


def test_default_is_seven_utc_days_including_today():
    assert stats_range(QueryParams(), today=date(2026, 12, 4)) == (
        date(2026, 11, 28),
        date(2026, 12, 5),
    )


@pytest.mark.parametrize(
    "query",
    [
        "from=2026-12-04&to=2026-12-04",
        "to=2026-12-06",
        "from=2025-01-01",
        "from=2026-01-01&to=2026-12-05",
        "from=2026-12-01&from=2026-12-02",
        "from=20261201",
        "other=value",
    ],
)
def test_invalid_windows_are_400(query):
    with pytest.raises(Problem) as error:
        stats_range(QueryParams(query), today=date(2026, 12, 4))
    assert error.value.status == 400
