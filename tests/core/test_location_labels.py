"""Career-site field names and search captions are never read as a posting's location."""

from __future__ import annotations

import pytest

from ultron.core.extractors import base
from ultron.core.extractors.location_labels import is_location_label, reads_as_place_name, value_after_location_label
from ultron.core.models import JobRawPage

_SEARCH_FORM = "<div><p>Search by Keyword</p><p>Search by Location</p><p>Clear</p><p>Home</p></div>"


def _parse(body: str):
    url = "https://careers.example-sf.com/job/Some-City-Analyst/1234567"
    html = f"<html><head><title>Analyst Job Details</title></head><body>{_SEARCH_FORM}{body}</body></html>"
    return base.parse_generic(JobRawPage(url=url, final_url=url, status_code=200, html=html))


@pytest.mark.parametrize(("body", "expected"), [
    ("<h1>Analyst</h1><p>Date:</p><p>Nov 27, 2026</p><p>Location:</p><p>Laem Chabang, 20, TH</p>",
     "Laem Chabang, 20, TH"),
    ("<h1>Analyst</h1><p>City:</p><p>Kuala Lumpur</p><p>We are a global team.</p>", "Kuala Lumpur"),
    ("<h1>Analyst</h1><p>Relocation package adjusted to your current location.</p><p>Location: Glasgow, UK</p>",
     "Location: Glasgow, UK"),
    ("<h1>Analyst</h1><p>Relocation support depends on your current location.</p>", ""),
    ("<h1>Analyst</h1><p>Location</p><p>All</p><p>Location: Hershey, PA</p>", "Location: Hershey, PA"),
    (("<h1>Analyst</h1><p>Function</p><p>Location</p><p>Req ID:</p><p>99218</p><p>Location:</p>"
     "<p>London, LND, GB</p>"), "London, LND, GB"),
    ("<h1>Analyst</h1><p>Primary Location</p><p>Mexico-Distrito Federal-Mexico City-</p>",
     "Mexico-Distrito Federal-Mexico City-"),
])
def test_generic_parser_reads_the_value_after_the_label(body, expected):
    assert _parse(body).location == expected


def test_a_page_with_only_a_search_caption_has_no_location():
    location = _parse("<h1>Analyst</h1><p>Join us to build things.</p>").location
    assert not is_location_label(location)
    assert location == ""


_HYBRID_ADDRESS = (
    "<h1>Mechanical Design Engineer</h1><p>Vollzeit</p><p>Hybrid</p>"
    "<p>Example-Strasse 10, 79219 Staufen im Breisgau</p>"
)


@pytest.mark.parametrize(("structured_location", "expected"), [
    ("", "Staufen im Breisgau"),
    ("Hybrid", "Staufen im Breisgau"),
    ("Freiburg im Breisgau", "Freiburg im Breisgau"),
])
def test_generic_parser_keeps_hybrid_and_postal_location_separate(structured_location, expected):
    schema = (
        '<script type="application/ld+json">{"@type":"JobPosting",'
        f'"jobLocation":{{"name":"{structured_location}"}}}}</script>'
    )
    job = _parse(schema + _HYBRID_ADDRESS)
    assert job.location == expected
    assert job.remote_text == "Hybrid"


def test_generic_parser_does_not_read_a_nonadjacent_postal_address_as_the_location():
    job = _parse(_HYBRID_ADDRESS.replace("</p><p>Example-Strasse", "</p><p>Contact us</p><p>Example-Strasse"))
    assert job.location == "Hybrid"


@pytest.mark.parametrize("text", [
    "Search by Location", "Location", "Location:", "Primary Location", "City:", "Job Location", "Ubicación:",
    "filter by city", "Jobs by Location", "Locations", "Additional Locations", "  LOCATION :  ",
])
def test_labels_are_recognized(text):
    assert is_location_label(text)


@pytest.mark.parametrize("text", ["Location: Madrid", "Lyon, FR", "Mexico City", "Allocation"])
def test_places_are_not_labels(text):
    assert not is_location_label(text)


def test_no_value_after_a_caption_or_widget():
    assert value_after_location_label(["Search by Location", "Home"]) == ""
    assert value_after_location_label(["Location", "All", "City", "Select", "Location", "Radius"]) == ""
    assert value_after_location_label(["Location:"]) == ""
    assert value_after_location_label(["Careers", "Locations", "Make connections."]) == ""
    assert value_after_location_label(["Additional Locations", "Worker Type"]) == ""
    assert value_after_location_label(["Location:", "https://example.com/x"]) == ""


@pytest.mark.parametrize("lines", [
    ["City", "Select a city", "Dublin, Ireland"],
    ["Location", "Job Type", "Dublin, Ireland"],
    ["Location", "All locations", "Dublin, Ireland"],
])
def test_a_filter_placeholder_or_field_name_never_beats_a_place(lines):
    # Codex review (PR #269): "Select a city" passed the value check and won over the place line.
    assert value_after_location_label(lines) == ""
    assert base._extract_location_from_lines(lines) == "Dublin, Ireland"


def test_a_place_line_elsewhere_wins_over_a_value_that_does_not_read_as_a_place():
    assert base._extract_location_from_lines(["City", "full time role", "Dublin, Ireland"]) == "Dublin, Ireland"
    assert base._extract_location_from_lines(["City:", "Kuala Lumpur", "We are a global team."]) == "Kuala Lumpur"


@pytest.mark.parametrize(("value", "expected"), [
    ("Kuala Lumpur", True), ("Massy", True), ("Rio de Janeiro", True), ("full time role", False),
    ("Gérer les flux inter-dépôts.", False), ("", False),
])
def test_place_names(value, expected):
    assert reads_as_place_name(value) is expected


# A/B session ab-rn2: public-board pages read the contact caption "For questions about the job, contact:" as the
# location (a short line with a comma), while the field "Job locations" and its value were skipped.
def test_a_caption_ending_in_a_colon_is_never_the_location():
    from ultron.core.extractors.base import _extract_location_from_lines

    lines = ["Staff Nurse", "Job summary", "For questions about the job, contact:", "Matron"]
    assert _extract_location_from_lines(lines) != "For questions about the job, contact:"


def test_a_plural_job_locations_field_gives_the_next_line():
    from ultron.core.extractors.base import _extract_location_from_lines

    lines = ["Staff Nurse", "Job locations", "Charing Cross Hospital", "For questions about the job, contact:", "Matron"]
    assert _extract_location_from_lines(lines) == "Charing Cross Hospital"
    assert is_location_label("Job locations")
