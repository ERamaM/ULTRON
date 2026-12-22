"""Freshness of the evidence that a Quick gather leaves for the next command."""

from __future__ import annotations

import pytest

from ultron.toolkit import evidence_cache


@pytest.mark.parametrize(("age", "fresh"), [
    (0.0, True),
    (-0.02, True),  # Windows with Python 3.12: a new file's time can be ahead of time.time()
    (evidence_cache.GATHER_EVIDENCE_SECONDS - 1, True),
    (evidence_cache.GATHER_EVIDENCE_SECONDS, False),
    (-60.0, False),
])
def test_evidence_is_fresh_despite_a_coarse_clock_but_not_from_the_future(age, fresh, monkeypatch):
    monkeypatch.setattr(evidence_cache.time, "time", lambda: 1_000_000.0)
    assert evidence_cache.is_fresh(1_000_000.0 - age) is fresh
