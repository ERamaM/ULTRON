"""A plausible company hint names a host-style board instead of its hostname (audit finding)."""

from __future__ import annotations

import pytest

from ultron.core.ats.registry import extract_seed_from_url


@pytest.mark.parametrize(("url", "hint"), [
    ("https://wd3.myworkdaysite.com/recruiting/acme/External/job/Berlin/SRE_R1", "Acme Corp"),
    ("https://wd3.myworkdaysite.com/recruiting/globex/Careers/job/Paris/Dev_R2", "Globex Industries"),
    ("https://xyz.wd3.myworkdayjobs.com/Acme_Careers/job/Dev_R3", "Acme Electronics"),
    ("https://example.taleo.net/careersection/2/jobdetail.ftl?job=1", "Example Corporation"),
    ("https://careers-example.icims.com/jobs/1/dev/job", "Example Group"),
])
def test_host_style_board_keeps_a_plausible_hint(url, hint):
    seed = extract_seed_from_url(url, hint)
    assert seed is not None and seed.company == hint


def test_slug_board_still_drops_an_unrelated_hint():
    seed = extract_seed_from_url("https://boards.greenhouse.io/acme/jobs/1", "Globex Industries")
    assert seed is not None and seed.company == "Acme"
