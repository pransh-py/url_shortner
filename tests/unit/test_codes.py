"""Test the public short-code format independently of its implementation."""

import pytest

from url_shortener.domain.codes import CODE_LENGTH, generate_code, is_valid_code


@pytest.mark.parametrize("code", ["abc12345", "00000000", "zzzzzzzz", "k7m2q9xa"])
def test_accepts_eight_lowercase_letters_or_digits(code):
    assert is_valid_code(code)


@pytest.mark.parametrize(
    "code",
    [
        "",
        "abc1234",  # too short
        "abc123456",  # too long
        "ABC12345",  # uppercase
        "abc-1234",  # punctuation
        "abc 1234",  # space
        "abc12345\n",  # valid-looking code followed by a newline
        "abcd123é",  # non-ASCII letter
        "abc1234٣",  # non-ASCII digit
    ],
)
def test_rejects_anything_else(code):
    assert not is_valid_code(code)


def test_generated_code_matches_the_public_format():
    code = generate_code()
    assert isinstance(code, str)
    assert len(code) == CODE_LENGTH == 8
    assert set(code) <= set("abcdefghijklmnopqrstuvwxyz0123456789")
