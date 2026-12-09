"""Board ownership is decided per seed provenance and per board, not per inventory row."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import yaml

from ultron import seeds
from ultron.core.ats.clients import AtsPosting
from ultron.core.models import AtsBoardSeed
from ultron.profiles import store as profiles
from ultron.seeds.inventory import (
    OTHER_COMPANY_SOURCE_TYPE,
    UNCONFIRMED_SOURCE_TYPE,
    auto_seeds_path,
    confirmed_board_claims,
    inventory_rows,
    is_unconfirmed,
    is_unconfirmed_board,
    unconfirmed_board_ids,
)
from ultron.stages import http_factory
from ultron.stages.discover import discover_ats
from ultron.stages.scout_finds import _Batch
from ultron.storage import runs
from ultron.toolkit.boards import company_dossiers
from ultron.toolkit.dossier import ProfileContext
from ultron.toolkit.inspect import InspectionSession

FIX = Path(__file__).resolve().parents[1] / "fixtures"
GH_BOARD = (FIX / "ats" / "greenhouse_board.json").read_bytes()
URL = "https://boards.greenhouse.io/acme/jobs/123"


def _seed(source_type: str = "agent_generated", method: str = "", source_url: str = "", *,
          company: str = "Acme", board: str = "acme", ats: str = "greenhouse", **extra) -> AtsBoardSeed:
    verification = {"postings": 3, **({"method": method} if method else {})}
    return AtsBoardSeed(seed_id=f"{ats}:{board}", company=company, ats=ats, board_identifier=board,
                        source_type=source_type, source_url=source_url, verification=verification, **extra)


@pytest.mark.parametrize(("seed", "expected"), [
    # Verified with a recorded method.
    (_seed(method="explicit"), False),
    (_seed(method="company_page", source_url="https://acme.com/careers"), False),
    (_seed(method="unconfirmed"), True),
    (_seed("feed_hint", "unconfirmed", "https://himalayas.app/companies/acme/jobs/x"), True),
    # Bundled pack rows and user rows.
    (_seed("manual_yaml"), False),
    # Legacy agent rows: a link to this very board was the proposal, like an explicit one.
    (_seed(source_url="https://boards.greenhouse.io/acme"), False),
    (_seed(source_url="https://job-boards.greenhouse.io/ACME/jobs/123"), False),
    (_seed(source_url="https://jobs.lever.co/acme", ats="lever"), False),
    # Legacy agent rows the old verifier may have accepted from a slug or tenant-name guess.
    (_seed(), True),
    (_seed(source_url="https://acme.com/careers"), True),
    (_seed(source_url="https://boards.greenhouse.io/other"), True),
    (_seed(source_url="http://boards.greenhouse.io/acme"), True),
    # Legacy feed rows were always guessed from a company name, even with a vendor link.
    (_seed("feed_company", source_url="https://boards.greenhouse.io/acme"), True),
    (_seed("feed_hint"), True),
    # Guessed boards stay unconfirmed whatever URL they carry.
    (_seed(UNCONFIRMED_SOURCE_TYPE, source_url="https://boards.greenhouse.io/acme"), True),
    (_seed(OTHER_COMPANY_SOURCE_TYPE, "explicit", "https://boards.greenhouse.io/acme"), True),
])
def test_row_ownership_follows_seed_provenance(seed, expected):
    assert is_unconfirmed(seed) is expected


def test_a_confirmed_row_vouches_for_the_board_under_the_same_company():
    legacy, pack = _seed(), _seed("manual_yaml", company="ACME GmbH")
    claims = confirmed_board_claims([legacy, pack])
    assert not is_unconfirmed_board(legacy, claims)
    assert unconfirmed_board_ids([legacy, pack]) == frozenset()


def test_a_confirmed_row_of_another_company_does_not_vouch_for_a_guessed_row():
    guessed, other = _seed(UNCONFIRMED_SOURCE_TYPE), _seed("manual_yaml", company="Other Corp")
    claims = confirmed_board_claims([guessed, other])
    assert is_unconfirmed_board(guessed, claims)
    assert not is_unconfirmed_board(other, claims)
    assert unconfirmed_board_ids([guessed, other]) == {"greenhouse:acme"}


def test_a_board_without_any_confirmed_row_stays_unconfirmed():
    rows = [_seed(), _seed("feed_hint", "unconfirmed")]
    assert unconfirmed_board_ids(rows) == {"greenhouse:acme"}
    # A seed absent from the rows keeps its own row's verdict.
    assert is_unconfirmed_board(_seed(UNCONFIRMED_SOURCE_TYPE, board="ghost"), confirmed_board_claims(rows))


@pytest.fixture
def pack_dir(tmp_path, monkeypatch):
    path = tmp_path / "packs"
    path.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: path)
    return path


def _write_pack(path: Path, rows: list[AtsBoardSeed], scope: str = "LATAM") -> None:
    data = [{"company": s.company, "ats": s.ats, "board_identifier": s.board_identifier, "enabled": True,
             "country_scope": scope, "verification": {"postings": 3}} for s in rows]
    (path / "p.yaml").write_text(yaml.safe_dump({"pack": {"id": "p", "usage": "active"}, "seeds": data}),
                                 encoding="utf-8")


def _write_auto(rows: list[AtsBoardSeed]) -> None:
    auto_seeds_path().write_text(yaml.safe_dump({"seeds": [r.model_dump(mode="json") for r in rows]}),
                                 encoding="utf-8")


def test_a_bundled_pack_row_confirms_a_legacy_auto_row_of_the_same_board(pack_dir):
    _write_pack(pack_dir, [_seed()])
    _write_auto([_seed(profiles=["someone"]), _seed(UNCONFIRMED_SOURCE_TYPE, board="guess")])
    assert unconfirmed_board_ids(inventory_rows(None)) == {"greenhouse:guess"}


def _mock_greenhouse() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, content=GH_BOARD)
        return httpx.Response(404)

    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)


def _ats_flags(run_id: str) -> dict[str, set[bool]]:
    flags: dict[str, set[bool]] = {}
    for row in runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl"):
        if row.get("source_type") == "ats_api":
            flags.setdefault(row["source_key"], set()).add(row["unverified_employer"])
    return flags


@pytest.mark.parametrize(("pack_rows", "expected"), [
    # The profile's legacy row wins the ranking, but the out-of-region pack row confirms the board.
    ([_seed()], {False}),
    ([], {True}),
])
def test_discover_labels_the_board_not_the_ranked_row(pack_dir, pack_rows, expected):
    profiles.install_example()
    _write_pack(pack_dir, pack_rows)
    _write_auto([_seed(profiles=[profiles.EXAMPLE_SLUG], country_scope="EU")])
    _mock_greenhouse()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "deep", {})
    discover_ats(run_id)
    assert _ats_flags(run_id) == {"greenhouse:acme": expected}


def _posting() -> AtsPosting:
    return AtsPosting(title="Senior Machine Learning Engineer", apply_url=URL, location="Spain",
                      remote_hint="Remote - Spain", description="Build machine learning systems.")


@pytest.mark.parametrize(("pack_rows", "expected"), [([_seed()], False), ([], True)])
def test_quick_company_lookup_uses_the_board_verdict(pack_dir, monkeypatch, pack_rows, expected):
    profiles.install_example()
    _write_pack(pack_dir, pack_rows)
    _write_auto([_seed(profiles=["someone"])])
    monkeypatch.setattr("ultron.toolkit.boards.list_board", lambda *_args: [_posting()])
    monkeypatch.setattr("ultron.toolkit.boards.remember_board", lambda *_args: None)
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    dossiers, cache, _miss = company_dossiers("Acme", object(), 5, ProfileContext(profile, ""))
    assert dossiers and all((d.get("unverified_employer") is True) is expected for d in dossiers)
    assert cache and all((row.get("unverified_employer") is True) is expected for row in cache)


def test_reverifying_a_legacy_board_with_ats_and_board_removes_its_label(pack_dir):
    _write_auto([_seed(profiles=["someone"])])
    assert unconfirmed_board_ids(inventory_rows(None)) == {"greenhouse:acme"}
    seeds.add_seeds([_seed(method="explicit")], profile_slug="someone")
    [row] = inventory_rows(None)
    assert row.verification["method"] == "explicit"
    assert unconfirmed_board_ids(inventory_rows(None)) == frozenset()


def test_inspect_keeps_the_inventory_verdict_for_seeds_built_from_urls(pack_dir):
    _write_pack(pack_dir, [_seed(board="packed")])
    _write_auto([_seed(UNCONFIRMED_SOURCE_TYPE, board="guess"), _seed(board="packed")])
    profiles.install_example()
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced"))
    session = InspectionSession(run, False, {})
    assert session.unconfirmed_boards == {"greenhouse:guess"}
    # A seed built from a URL carries no provenance (``manual_yaml``): the inventory decides.
    assert session._unverified(_seed("manual_yaml", board="guess"))
    assert not session._unverified(_seed(board="packed"))
    assert session._unverified(_seed(UNCONFIRMED_SOURCE_TYPE, board="elsewhere"))
    assert not session._unverified(_seed("manual_yaml", board="elsewhere"))


def test_candidates_add_flags_only_the_profiles_unconfirmed_boards(pack_dir):
    profiles.install_example()
    _write_pack(pack_dir, [_seed(board="packed")])
    _write_auto([_seed(board="packed", profiles=[profiles.EXAMPLE_SLUG]),
                 _seed(UNCONFIRMED_SOURCE_TYPE, board="mine", profiles=[profiles.EXAMPLE_SLUG]),
                 _seed(UNCONFIRMED_SOURCE_TYPE, board="theirs", profiles=["someone"])])
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    assert _Batch(run_id, runs.load_run(run_id)).unconfirmed == {"greenhouse:mine"}
