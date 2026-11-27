"""Tests unitaires du transport navigateur (sans réseau, sans Chrome)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from httptester.browserfetch import FetchResult  # noqa: E402
from httptester.relay import Upstream  # noqa: E402
from httptester.rotation import SessionRotator  # noqa: E402


def test_upstream_from_line():
    up = Upstream.from_line("residential.example.io:8888:user-sid-1:secret")
    assert up.host == "residential.example.io"
    assert up.port == 8888
    assert up.username == "user-sid-1"
    assert up.header.startswith(b"Proxy-Authorization: Basic ")


def test_upstream_rejects_bad_line():
    with pytest.raises(ValueError):
        Upstream.from_line("hote:port")


def test_verdict_reads_literal_booleans():
    assert FetchResult(url="u", body="true").verdict is True
    assert FetchResult(url="u", body=" FALSE \n").verdict is False
    assert FetchResult(url="u", body='{"response":"block"}').verdict is None
    assert FetchResult(url="u", error="TypeError").verdict is None


def test_rotator_template_from_reference():
    rot = SessionRotator.from_reference("pool-premium-cc-fr-sid-12345678-ttl-60", quota=5)
    assert rot.template == "pool-premium-cc-fr-sid-{sid}-ttl-60"
    first = rot.next_username()
    assert first.startswith("pool-premium-cc-fr-sid-")
    assert rot.next_username() == first  # même session tant que le quota n'est pas atteint
    for _ in range(5):
        rot.consume()
    assert rot.exhausted
    assert rot.next_username() != first  # nouvelle IP


def test_rotator_force():
    rot = SessionRotator(quota=10)
    name = rot.next_username()
    assert rot.next_username(force=True) != name
