"""The transition table and optimistic preconditions are independent of HTTP/SQL."""

from datetime import UTC, datetime

import pytest

from url_shortener.domain.errors import ValidationFailed
from url_shortener.domain.lifecycle import (
    MissingVersion,
    Patch,
    StaleVersion,
    TransitionNotAllowed,
    admin_target,
    check_version,
    delete_target,
    owner_target,
    parse_patch_body,
)


@pytest.mark.parametrize(
    ("state", "target", "expected"),
    [
        ("active", "disabled", "disabled"),
        ("disabled", "active", "active"),
        ("active", "active", "active"),
        ("disabled", "disabled", "disabled"),
    ],
)
def test_owner_transitions(state, target, expected):
    assert owner_target(state, Patch(state=target)) == expected


@pytest.mark.parametrize("state", ["blocked", "deleted"])
def test_owner_cannot_change_blocked_or_deleted_links(state):
    with pytest.raises(TransitionNotAllowed):
        owner_target(state, Patch(state="active"))


def test_admin_table_and_deletion():
    assert admin_target("active", "block") == "blocked"
    assert admin_target("blocked", "block") == "blocked"
    assert admin_target("blocked", "unblock") == "disabled"
    with pytest.raises(TransitionNotAllowed):
        admin_target("disabled", "unblock")
    assert delete_target("active") == delete_target("disabled") == "deleted"
    with pytest.raises(TransitionNotAllowed):
        admin_target("active", "unblock")
    with pytest.raises(TransitionNotAllowed):
        admin_target("deleted", "block")
    with pytest.raises(TransitionNotAllowed):
        delete_target("blocked")


@pytest.mark.parametrize("header", [None, "", "*", "  "])
def test_missing_version_requires_a_specific_condition(header):
    with pytest.raises(MissingVersion):
        check_version(header, 2)


@pytest.mark.parametrize("header", ['"1"', 'W/"2"', "garbage", '"2', '"2", garbage'])
def test_stale_weak_and_malformed_versions_do_not_match(header):
    with pytest.raises(StaleVersion):
        check_version(header, 2)


def test_strong_list_match_and_opaque_comma():
    check_version('W/"1", "2"', 2)
    check_version('"opaque,tag", "2"', 2)


@pytest.mark.parametrize(
    "body",
    [{}, {"state": "blocked"}, {"state": []}, {"extra": 1}, {"expires_at": "2000-01-01T00:00:00Z"}],
)
def test_patch_validation_rejects_unsupported_changes(body):
    with pytest.raises(ValidationFailed):
        parse_patch_body(body, now=datetime.now(UTC))


def test_patch_distinguishes_omitted_expiry_from_explicit_clear():
    omitted = parse_patch_body({"state": "disabled"}, now=datetime.now(UTC))
    cleared = parse_patch_body({"expires_at": None}, now=datetime.now(UTC))
    assert not omitted.changes_expiry
    assert cleared.changes_expiry and cleared.expires_at is None


@pytest.mark.parametrize("state", ["active", "disabled", "blocked", "deleted"])
@pytest.mark.parametrize("action", ["block", "unblock"])
def test_complete_admin_transition_table(state, action):
    allowed = {
        ("active", "block"): "blocked",
        ("disabled", "block"): "blocked",
        ("blocked", "block"): "blocked",
        ("blocked", "unblock"): "disabled",
    }
    if (state, action) in allowed:
        assert admin_target(state, action) == allowed[state, action]
    else:
        with pytest.raises(TransitionNotAllowed):
            admin_target(state, action)
