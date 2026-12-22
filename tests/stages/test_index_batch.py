"""``ultron index``: judged batches of the employer-board index, with their text and without opening pages."""

import json

import pytest
from test_open_index import ONSITE, _row, snapshot  # noqa: F401 - the fixture builds the local index

from ultron.cli import main
from ultron.core.feeds.open_index import family_rows, index_query
from ultron.infra.remote_parquet import RemoteParquetError
from ultron.stages import open_index
from ultron.toolkit import index_batch as module
from ultron.toolkit.inspect import cached_postings

SLUG = "planner"


@pytest.fixture(autouse=True)
def _profile(monkeypatch):
    monkeypatch.setattr(open_index, "index_query", index_query)
    monkeypatch.setattr(module, "run_context", lambda _slug, _preset: {"profile_snapshot": ONSITE})


def test_a_batch_carries_the_text_of_its_postings_best_fit_first(snapshot):  # noqa: F811
    snapshot([_row("Planner of Demand Programs", company="Loose"), _row(description="Forecast demand. MXN 40,000 monthly."),
              _row("Demand Planner Intern", company="Excluded"), _row(company="Expired", application_deadline="2020-01-01")])
    out = module.index_batch(SLUG)
    assert (out["status"], out["total"], out["next_offset"]) == ("ok", 2, None)
    assert [d["company"] for d in out["dossiers"]] == ["Acme", "Loose"]
    first = out["dossiers"][0]
    assert first["status"] == "listed" and "Forecast demand" in first["role_excerpt"]
    # The agent can save a posting by its id alone.
    job = cached_postings(SLUG)[first["id"]]["job"]
    assert job["title"] == "Demand Planner"
    assert job["posting_date"] == "2026-12-20" and job["salary"] == first["salary"]


def test_batches_follow_each_other_without_repeats(snapshot):  # noqa: F811
    snapshot([_row(company=f"Company {i}") for i in range(5)])
    first = module.index_batch(SLUG, limit=3)
    second = module.index_batch(SLUG, limit=3, offset=first["next_offset"])
    ids = [d["id"] for d in first["dossiers"] + second["dossiers"]]
    assert len(set(ids)) == 5 and second["next_offset"] is None and second["status"] == "cached"


def test_the_rest_of_the_country_comes_after_the_profile_cities(snapshot):  # noqa: F811
    snapshot([_row(company="Far", location="Tijuana, Mexico"), _row(company="Near"),
              _row(company="Home office", location="Tijuana, Mexico", is_remote=True)])
    companies = [d["company"] for d in module.index_batch(SLUG)["dossiers"]]
    assert companies[-1] == "Far" and set(companies) == {"Far", "Near", "Home office"}


def test_seen_postings_do_not_use_up_the_ranking_limit(snapshot, monkeypatch):  # noqa: F811
    snapshot([_row(company="Seen"), _row(company="Fresh")])
    monkeypatch.setattr(module, "MAX_RANKED", 1)

    def flag(_slug, dossiers):
        for dossier in dossiers:
            dossier["memory"] = "seen" if dossier["company"] == "Seen" else "new"
    monkeypatch.setattr(module, "flag_memory", flag)
    assert [d["company"] for d in module.index_batch(SLUG, new_only=True)["dossiers"]] == ["Fresh"]


def test_postings_without_a_readable_text_are_still_returned(snapshot, monkeypatch):  # noqa: F811
    def broken(_rows):
        raise RemoteParquetError("timeout")
    snapshot([_row()])
    monkeypatch.setattr(module, "read_texts", broken)
    out = module.index_batch(SLUG)
    assert out["text_error"] == "timeout" and "role_excerpt" not in out["dossiers"][0]


def test_a_text_is_dropped_when_the_snapshot_moved_the_posting(snapshot):  # noqa: F811
    snapshot([_row()])
    [row] = open_index.open_index_rows(ONSITE, broad=True)[1]
    snapshot([_row("Nurse", description="Another job entirely.")])
    assert open_index.read_texts([row])[0]["description"] == ""


def test_only_a_broad_search_adds_titles_outside_the_role_family():
    titles = [{"row": 1, "title": "Demand Planner"}, {"row": 2, "title": "Planner, demand side"},
              {"row": 3, "title": "Demand Planner Intern"}]
    strict = family_rows(ONSITE, titles)
    assert 1 in strict and 3 not in strict
    assert set(family_rows(ONSITE, titles, broad=True)) == {1, 2}


def test_the_profiles_template_exclusions_apply_to_titles():
    profile = {**ONSITE, "query_templates": {"exclusion_terms": ["remote"]}}
    titles = [{"row": 1, "title": "Demand Planner"}, {"row": 2, "title": "Demand Planner Remote Tools"}]
    assert family_rows(profile, titles, broad=True) == [1]


def test_the_command_prints_a_batch_and_checks_its_range(snapshot, monkeypatch, capsys):  # noqa: F811
    from ultron.commands import toolkit

    snapshot([_row()])
    monkeypatch.setattr(toolkit, "_check", lambda *_: None)
    assert main(["index", "--profile", SLUG]) == 0
    assert json.loads(capsys.readouterr().out)["returned"] == 1
    assert main(["index", "--profile", SLUG, "--limit", "0"]) == 2
