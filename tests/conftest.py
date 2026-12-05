"""Tests never inherit the developer's runtime or operator configuration."""

import os

import pytest


@pytest.fixture(autouse=True)
def isolated_urlshort_environment(monkeypatch):
    for name in os.environ:
        if name.startswith("URLSHORT_"):
            monkeypatch.delenv(name)
