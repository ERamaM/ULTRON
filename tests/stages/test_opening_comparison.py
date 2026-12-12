"""Independent roles sharing a title can have the same title, text, or URL host."""

from __future__ import annotations

import pytest
from toolkit_helpers import offline

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.extractors.text import BODY_SCAN_LIMIT
from ultron.profiles import store as profiles
from ultron.toolkit.boards import board_dossiers
from ultron.toolkit.dossier import ProfileContext
from ultron.toolkit.opening_comparison import comparisons


def _pairs(urls, bodies):
    rows = [{"id": str(i), "url": url, "company": "Museum", "title": "Archivist", "status": "open"}
            for i, url in enumerate(urls)]
    cache = [{"identity_key": d["id"], "status": "open", "url": d["url"], "source_type": "web_search",
              "job": {"body_text": text}} for d, text in zip(rows, bodies, strict=True)]
    return list(comparisons(rows[:1], rows[1:], cache))


@pytest.mark.parametrize("tenant, count", [("museum", 1), ("gallery", 0), ("", 0)])
def test_comparison_respects_board_identity_on_web_reads(tenant, count):
    first = "https://jobs.lever.co/museum/19eb2b4a-0743-4eca-8218-e5aaeaac3ace"
    second = f"https://jobs.lever.co/{tenant}/721ab2ff-6621-40a1-a87a-d5fcfb07a093" if tenant else "https://jobs.lever.co/"
    assert len(_pairs([first, second], ["Work in the gallery.", "Oversee paintings."])) == count


def test_comparison_never_quotes_half_a_sentence_at_the_body_limit():
    a = "Review art purchases. " + "A" * (BODY_SCAN_LIMIT - 38) + "\nRemote anywhere except UK."
    b = "Review book purchases."
    (row, _), = _pairs(["https://museum.example/1", "https://museum.example/2"], [a, b])
    assert row["compare_with"]["excerpts_omitted"]
    assert all("Remote" not in line for line in row["compare_with"]["earlier"])


def test_quote_limit_favors_late_number_and_does_not_invent_lines():
    a = "Inspect the collection. " + "Tag item. " * 120
    b = " ".join(f"Area {c}." for c in "abcdefgh") + " Collect " + "paper " * 600 + "vacancy 19818."
    (row, _), = _pairs(["https://museum.example/1", "https://museum.example/2"], [a, b])
    contrast = row["compare_with"]
    assert len(contrast["current"]) == 4 and contrast["excerpts_omitted"]
    assert "19818" in contrast["current"][0]
    assert all(s in b and len(s) <= 260 for s in contrast["current"])


def test_missing_text_is_never_an_extra_opening():
    assert not _pairs(["https://museum.example/1", "https://museum.example/2"], ["See role.", None])


@pytest.mark.parametrize("unverified", [True, False])
def test_internal_board_key_never_establishes_a_second_job_at_an_unverified_company(tmp_path, monkeypatch, unverified):
    offline(tmp_path, monkeypatch)
    urls = [f"https://job-boards.greenhouse.io/museum/jobs/{i}" for i in (9876543, 1234567)]
    seed = extract_seed_from_url(urls[0], "Museum")
    body = "Review acquisitions and maintain records for the public collection. " * 8
    posts = [AtsPosting("Senior ML Engineer", url, "Spain", description=body,
                        provider_job_key=f"greenhouse:us:{n}") for n, url in enumerate(urls, 12)]
    rows, cache = board_dossiers(seed, posts, ProfileContext(profiles.load_profile(profiles.EXAMPLE_SLUG)),
                                 keep_all=True, unverified_employer=unverified)
    assert len(rows) == 2 and all(r["status"] == "open" for r in cache)
    assert all("provider_job_key" not in row for row in rows)
    matches = list(comparisons(rows[:1], rows[1:], cache))
    assert len(matches) == int(not unverified)


def test_an_unattributed_posting_cannot_back_a_comparison():
    assert not _pairs(["", ""], ["First posting", "Other posting"])


def test_differences_beyond_the_last_full_sentence_cannot_establish_a_comparison():
    body = "Common facts. " + "Long paragraph " * 5400
    a = body[:BODY_SCAN_LIMIT - 9] + "Madrid office."
    b = body[:BODY_SCAN_LIMIT - 9] + "Porto office."
    assert not _pairs(["https://museum.example/1", "https://museum.example/2"], [a, b])
