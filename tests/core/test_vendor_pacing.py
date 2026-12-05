"""Workable's spacing and pause outlast its rate limit (campaign E13-E16)."""

from __future__ import annotations

from ultron.stages import http_factory


def test_workable_is_spaced_and_paused_past_its_rate_limit():
    assert http_factory.VENDOR_MIN_INTERVALS["workable"] >= 2.0
    assert http_factory.VENDOR_COOLDOWNS["workable"] > 120.0
