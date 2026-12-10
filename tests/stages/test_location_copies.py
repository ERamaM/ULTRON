"""One posting listed once per city takes one agent slot for a remote-only profile (session ab-bk1)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import yaml

from ultron.cli import main
from ultron.profiles import store as profiles
from ultron.stages import filter as filter_stage
from ultron.stages.posting_copies import location_copies
from ultron.storage import runs

PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "fixtures" / "profiles" / "backend-latam.yaml").read_text(encoding="utf-8")
)
CITIES = ("Curitiba, Brazil", "São Paulo, Brazil", "Guadalajara, Jalisco, Mexico")


def _body(city: str) -> str:
    return (f"Senior Backend Engineer - Remote, Latin America - {city}. We build PostgreSQL-backed APIs and "
            "distributed systems for payments. You will design services, review code, mentor engineers and own "
            "reliability end to end. Fully remote role across Latin America with flexible hours. " * 3)


def _row(n: int, city: str, *, board: str = "acme", body: str | None = None) -> dict:
    job = {
        "title": "Senior Backend Engineer - Remote, Latin America", "company": "Acme", "location": city,
        "remote_text": "Remote", "body_text": body if body is not None else _body(city),
        "apply_url": f"https://boards.greenhouse.io/{board}/jobs/{n}", "domain": "boards.greenhouse.io",
        "apply_available": True, "is_open_hint": True,
    }
    candidate = {"query_id": "", "query": "", "source_url": job["apply_url"], "normalized_url": job["apply_url"],
                 "domain": "boards.greenhouse.io", "source_type": "ats_api", "source_key": f"greenhouse:{board}"}
    return {"candidate": candidate, "job": job, "identity_key": f"greenhouse:{board}:{n}"}


def test_per_city_copies_map_to_one_representative():
    entries = [_row(n, city) for n, city in enumerate(CITIES)]
    entries.append(_row(7, "Lima, Peru", board="other"))
    entries.append(_row(8, "Quito, Ecuador", body=_body("Quito") + " A different team and stack."))
    entries.append(_row(9, "Bogota, Colombia", body="Short teaser."))
    entries.append(_row(10, "Santiago, Chile", body="Short teaser."))
    for entry in entries:
        entry["heuristic"] = {"verdict": "keep"}
    entries[2]["heuristic"] = {"verdict": "unsure"}
    copies = location_copies(entries, lambda job: (0,) if "Paulo" in job["location"] else (1,))
    assert copies == {0: 1, 2: 1}


def test_classify_postings_queues_one_copy_with_the_other_cities():
    rows = [_row(n, city) for n, city in enumerate(CITIES)]
    _kept, ambiguous, discarded, reasons = filter_stage.classify_postings(rows, PROFILE, 0)
    assert len(ambiguous) == 1
    assert sorted([ambiguous[0]["job"]["location"], *ambiguous[0]["location_copies"]]) == sorted(CITIES)
    assert [row["reason"] for row in discarded] == ["duplicate_role", "duplicate_role"]
    assert reasons["duplicate_role"] == 2


def test_a_profile_that_allows_on_site_work_keeps_every_city():
    profile = copy.deepcopy(PROFILE)
    profile["criteria"]["remote_policy"] = {"required": "any"}
    rows = [_row(n, city) for n, city in enumerate(CITIES)]
    _kept, ambiguous, discarded, _reasons = filter_stage.classify_postings(rows, profile, 0)
    assert len(ambiguous) + sum(1 for row in discarded if row["reason"] != "duplicate_role") == len(CITIES)
    assert all(row["reason"] != "duplicate_role" for row in discarded)


def test_the_shortlist_row_lists_every_city(capsys):
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = PROFILE
    runs._write_run(run_id, run)
    runs.write_jsonl(runs.run_dir(run_id) / "postings.jsonl", [_row(n, city) for n, city in enumerate(CITIES)])
    runs.mark_stage(run_id, "fetch")
    assert main(["filter", "--run", run_id]) == 0
    assert main(["finalize", "--run", run_id]) == 0
    capsys.readouterr()
    payload = json.loads((runs.run_dir(run_id) / "results.json").read_text(encoding="utf-8"))
    [row] = payload["rows"]
    assert all(city in row["location"] for city in CITIES)


def test_the_representative_is_chosen_across_a_large_group():
    # Codex review of #265: with more than 80 copies, the best one past the 80th must still represent the group.
    from ultron.stages.posting_copies import MAX_GROUP_POSTINGS

    count = MAX_GROUP_POSTINGS + 5
    entries = [_row(n, f"City {n}, Brazil", body=_body("Brazil")) for n in range(count)]
    for entry in entries:
        entry["heuristic"] = {"verdict": "unsure"}
    entries[-1]["heuristic"] = {"verdict": "keep"}
    copies = location_copies(entries, lambda job: (0,))
    assert set(copies.values()) == {count - 1}
    assert len(copies) == count - 1
