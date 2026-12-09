"""Every caller of the keyless role sources passes the profile's home country (country-limited sources)."""

from __future__ import annotations

from contextlib import nullcontext

from ultron.core.feeds.role_search import SOURCES
from ultron.stages import watch as watch_stage
from ultron.toolkit import search as search_mod

GERMANY = {"criteria": {"location_scope": {"preferred": ["Germany", "Berlin"]},
                        "role_family": {"primary_terms": ["site reliability engineer"]}}}


def _capture(seen):
    def fake(source, terms, client, timeout, *, country=""):
        seen.append(country)
        return {"ok": True}, []
    return fake


# Codex review (PR #170): `ultron search` and the watch called the role sources without a country, so the
# sources that filter by country (Himalayas) were never narrowed there.
def test_the_watch_passes_the_home_country(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(watch_stage, "keyless_sources", lambda: SOURCES[:1])
    monkeypatch.setattr(watch_stage, "local_feeds", list)
    monkeypatch.setattr(watch_stage, "role_source_rows", _capture(seen))
    watch_stage._role_candidates({"profile_snapshot": GERMANY}, None, 5)
    assert seen == ["germany"]


def test_search_passes_the_home_country(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(search_mod, "role_source_rows", _capture(seen))
    searcher = search_mod._Searcher.__new__(search_mod._Searcher)
    searcher.profile, searcher.terms, searcher.role_terms, searcher.timeout = GERMANY, ["SRE"], ["SRE"], 5
    monkeypatch.setattr(searcher, "_client", lambda: nullcontext(None), raising=False)
    searcher.role_source(SOURCES[0])
    assert seen == ["germany"]


# Found while fixing the review: the feeds stage already passed "spain", which is not an Adzuna code, so Adzuna
# never ran for a profile with a home country; the name now maps to its code, and the setting is the fallback.
def test_adzuna_takes_the_home_country_by_name_or_falls_back_to_the_setting(monkeypatch):
    from ultron.core.feeds.role_search import adzuna_country_code

    monkeypatch.setenv("ADZUNA_COUNTRY", "es")
    assert adzuna_country_code("germany") == "de"
    assert adzuna_country_code("de") == "de"
    assert adzuna_country_code("portugal") == "es"  # not an Adzuna country: the setting
    monkeypatch.delenv("ADZUNA_COUNTRY")
    assert adzuna_country_code("portugal") == ""
