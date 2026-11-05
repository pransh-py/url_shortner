from datetime import datetime

import pytest

from url_shortener.storage.creation_quota import seconds_until_next_utc_day


@pytest.mark.parametrize(
    ("timestamp", "expected"),
    [
        ("2030-01-01T23:59:30+00:00", 30),
        ("2030-01-01T00:00:00+00:00", 86400),
        ("2030-01-01T23:59:59.500000+00:00", 1),
        ("2030-01-02T01:00:00+02:00", 3600),
    ],
)
def test_seconds_until_next_utc_day(timestamp, expected):
    assert seconds_until_next_utc_day(datetime.fromisoformat(timestamp)) == expected
