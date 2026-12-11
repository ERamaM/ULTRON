"""A card without its own location element never takes another card's location (audit finding)."""

from __future__ import annotations

from ultron.core.ats.clients.base import parse_card_listings

_LIST = """
<ul class="jobs">
  <li class="card"><a class="job-title" href="/1">Nurse</a><span class="job-location">Dublin, Ireland</span></li>
  <li class="card"><a class="job-title" href="/2">Remote Engineer</a></li>
</ul>
"""


def test_card_without_location_has_none():
    listings = parse_card_listings(_LIST, "job-title", location_class="job-location")
    assert [(item["title"], item["location"]) for item in listings] == [
        ("Nurse", "Dublin, Ireland"), ("Remote Engineer", "")]


def test_location_in_a_nested_card_is_still_found():
    html = ('<div class="card"><div class="head"><h3 class="job-title"><a href="/1">Dev</a></h3></div>'
            '<div class="meta"><span class="job-location">Madrid</span></div></div>')
    assert parse_card_listings(html, "job-title", location_class="job-location")[0]["location"] == "Madrid"
