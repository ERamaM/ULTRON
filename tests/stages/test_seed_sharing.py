"""Boards verified for related profiles, and the discover host cap derived from the vendor budget."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from ultron import seeds
from ultron.cli import main
from ultron.core import presets
from ultron.core.models import AtsBoardSeed
from ultron.profiles import store as profiles
from ultron.seeds import rounds
from ultron.stages import discover as discover_stage
from ultron.stages import http_factory
from ultron.stages.discover import _rank, discover_ats, eligible_seed_count, related_profile_slugs
from ultron.stages.http_factory import discover_host_cap
from ultron.storage import runs

FIX = Path(__file__).resolve().parents[1] / "fixtures"
GH_BOARD = (FIX / "ats" / "greenhouse_board.json").read_bytes()
SIBLING = "ml-sibling"
STRANGER = "nurse-other"


@pytest.fixture
def pack_dir(tmp_path, monkeypatch):
    path = tmp_path / "packs"
    path.mkdir()
    (path / "t.yaml").write_text(yaml.safe_dump({"pack": {"id": "t", "usage": "active"}, "seeds": []}),
                                 encoding="utf-8")
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: path)
    return path


def _profile(slug: str, packs: list[str], label: str, role_terms: list[str] | None = None) -> None:
    data = profiles.load_profile(profiles.EXAMPLE_SLUG)
    data["slug"], data["name"] = slug, slug
    data["criteria"] = {**data["criteria"], "vocabulary_packs": packs, "role_family_label": label}
    if role_terms is not None:
        data["criteria"]["role_focus_terms"] = role_terms
    (profiles._user_dir() / f"{slug}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def _seed(board: str, owner: str, source_type: str = "agent_generated", scope: str = "EU") -> AtsBoardSeed:
    return AtsBoardSeed(seed_id=f"greenhouse:{board}", company=board.title(), ats="greenhouse",
                        board_identifier=board, priority=100, source_type=source_type, profiles=[owner],
                        country_scope=scope, verification={"method": "explicit"})


def _home(own: list[AtsBoardSeed], sibling: list[AtsBoardSeed], stranger: list[AtsBoardSeed]) -> None:
    profiles.install_example()
    _profile(SIBLING, ["ai-ml"], "machine learning")
    _profile(STRANGER, [], "nursing", ["registered nurse", "staff nurse"])
    for slug, rows in ((profiles.EXAMPLE_SLUG, own), (SIBLING, sibling), (STRANGER, stranger)):
        if rows:
            seeds.add_seeds(rows, profile_slug=slug)


def _mock(log: list) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            log.append(request.url.path.split("/")[3])
            return httpx.Response(200, content=GH_BOARD)
        return httpx.Response(404)

    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)


# --- discover_host_cap ------------------------------------------------------------------------------


@pytest.mark.parametrize(("settings", "expected"), [
    ({"max_requests_per_host": 30, "max_requests_per_vendor": 400}, 200),
    ({"max_requests_per_host": 60, "max_requests_per_vendor": 1200}, 600),
    ({"max_requests_per_host": 8, "max_requests_per_vendor": 10}, 8),  # the per-host value stays the floor
    ({"max_requests_per_host": 30}, 30),  # settings without a vendor cap keep the old per-host cap
    ({"max_requests_per_host": 0, "max_requests_per_vendor": 0}, 1),
])
def test_discover_host_cap(settings, expected):
    assert discover_host_cap(settings) == expected


def test_every_preset_lets_discover_query_more_boards_per_host_than_the_request_cap():
    for name in presets.PRESETS:
        settings = presets.resolve(name)
        assert discover_host_cap(settings) >= settings["max_requests_per_host"]
    # The seed ceiling may exceed one host's cap: it bounds the boards of every vendor together.
    assert discover_host_cap(presets.resolve("deep")) == 600


# --- related profiles -------------------------------------------------------------------------------


def test_related_profile_slugs_share_a_vocabulary_pack_or_label():
    _home([], [], [])
    example = profiles.load_profile(profiles.EXAMPLE_SLUG)
    assert related_profile_slugs(profiles.EXAMPLE_SLUG, example) == {SIBLING}
    assert related_profile_slugs(profiles.EXAMPLE_SLUG, None) == frozenset()
    assert related_profile_slugs(profiles.EXAMPLE_SLUG, {}) == frozenset()


def test_inventory_adds_confirmed_seeds_of_related_profiles_after_the_packs(pack_dir):
    _home([_seed("mine", profiles.EXAMPLE_SLUG)],
          [_seed("shared", SIBLING), _seed("guess", SIBLING, "guessed_unconfirmed"), _seed("mine", SIBLING)],
          [_seed("hospital", STRANGER)])
    plain = [s.board_identifier for s in seeds.load_inventory(profiles.EXAMPLE_SLUG)]
    shared = [s.board_identifier for s in seeds.load_inventory(profiles.EXAMPLE_SLUG, {SIBLING})]
    assert plain == ["mine"]
    # Unconfirmed boards of the sibling and boards of unrelated profiles stay out; ``mine`` keeps its own row.
    assert shared == ["mine", "shared"]
    assert seeds.load_inventory(profiles.EXAMPLE_SLUG, {SIBLING})[0].profiles[0] == profiles.EXAMPLE_SLUG
    # The profile itself in ``related`` adds nothing.
    assert [s.board_identifier for s in seeds.load_inventory(profiles.EXAMPLE_SLUG, {profiles.EXAMPLE_SLUG})] == plain


def test_rank_puts_related_seeds_after_packs_and_excludes_out_of_scope_ones():
    related = frozenset({SIBLING})
    assert _rank(_seed("shared", SIBLING), "me", set(), "eu", "", related) == (2, "related")
    assert _rank(_seed("latam", SIBLING, scope="LATAM"), "me", set(), "eu", "spain", related)[0] == \
        discover_stage.EXCLUDED_RANK
    assert _rank(_seed("own", "me"), "me", set(), "eu", "", related) == (0, "agent")
    assert _rank(_seed("own", "me", "guessed_unconfirmed"), "me", set(), "eu", "", related) == (3, "other")
    assert _rank(_seed("own", "me", "feed_company"), "me", set(), "eu", "", related) == (4, "feed")
    assert _rank(_seed("shared", SIBLING, "feed_company"), "me", set(), "eu", "", related) == (4, "feed")
    # Without related profiles a sibling's seed is not part of the inventory ranking at all.
    assert _rank(_seed("shared", SIBLING), "me", set(), "eu", "")[1] == "pack"


def test_related_feed_seeds_do_not_crowd_out_the_profiles_curated_seeds(pack_dir):
    own = [_seed(f"own{i:02d}", profiles.EXAMPLE_SLUG, "manual") for i in range(12)]
    sibling = [_seed(f"feed{i:02d}", SIBLING, "feed_company") for i in range(12)]
    _home(own, sibling, [])
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    picked, groups, _ = discover_stage._select_seeds(profiles.EXAMPLE_SLUG, [], 10, 100, profile=profile)
    boards = [seed.board_identifier for seed, _group in picked]
    # The non-feed reserve keeps half the slots for curated boards; sibling feed boards count as feed.
    assert sum(b.startswith("own") for b in boards) >= 5
    assert groups["related"]["queried"] == 0


def test_seed_rounds_exclude_boards_that_are_already_selected_from_related_profiles(pack_dir):
    _home([_seed("mine", profiles.EXAMPLE_SLUG)],
          [_seed("shared", SIBLING), _seed("unconfirmed", SIBLING, "guessed_unconfirmed")],
          [_seed("hospital", STRANGER)])
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "deep", {}))

    assert rounds.fitting_seeds(run)[0] == 2
    companies, boards, names = rounds.tried(run, [])

    assert companies == {"mine", "shared"}
    assert boards == {"greenhouse:mine", "greenhouse:shared"}
    assert sorted(names) == ["Mine", "Shared"]


def test_discover_queries_related_seeds_and_reports_their_group(pack_dir):
    _home([_seed("mine", profiles.EXAMPLE_SLUG)], [_seed("shared", SIBLING)], [_seed("hospital", STRANGER)])
    log: list = []
    _mock(log)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "deep", {})
    out = discover_ats(run_id)
    assert log == ["mine", "shared"]
    assert out["seed_groups"]["related"]["queried"] == 1
    assert out["seed_groups"]["agent"]["queried"] == 1
    assert eligible_seed_count(profiles.EXAMPLE_SLUG, profiles.load_profile(profiles.EXAMPLE_SLUG)) == 2


def test_discover_host_cap_lets_one_vendor_take_more_boards_than_the_request_cap(pack_dir):
    own = [_seed(f"board{i}", profiles.EXAMPLE_SLUG) for i in range(5)]
    _home(own, [], [])
    log: list = []
    _mock(log)
    # Before, ``max_requests_per_host=2`` capped greenhouse at 2 boards; the vendor share (20 * 0.5) now allows 10.
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced",
                          {"max_requests_per_host": 2, "max_requests_per_vendor": 20, "max_seeds_per_run": 10})
    out = discover_ats(run_id)
    assert sorted(log) == [f"board{i}" for i in range(5)]
    assert out["seeds_queried"] == 5 and out["seeds_skipped"] == 0
    assert out["seed_groups"]["agent"]["host_capped"] == 0


def test_fitting_seeds_reports_full_hosts_at_the_discover_cap(pack_dir):
    own = [_seed(f"board{i}", profiles.EXAMPLE_SLUG) for i in range(3)]
    _home(own, [], [])
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced",
                          {"max_requests_per_host": 1, "max_requests_per_vendor": 4, "max_seeds_per_run": 10})
    count, full = rounds.fitting_seeds(runs.load_run(run_id))
    assert count == 2  # the discover cap is 4 * 0.5 = 2 boards on the greenhouse API host
    assert full == ["boards.greenhouse.io"]


# --- seeds list -------------------------------------------------------------------------------------


def test_seeds_list_names_every_company_including_related_profiles(pack_dir, capsys):
    own = [_seed(f"own{i:02d}", profiles.EXAMPLE_SLUG) for i in range(35)]
    _home(own, [_seed("shared", SIBLING)], [_seed("hospital", STRANGER)])
    assert main(["seeds", "list", "--profile", profiles.EXAMPLE_SLUG]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["seeds"]) == 30  # the sample stays short
    assert out["count"] == 36
    assert len(out["companies"]) == 36 and "Shared" in out["companies"] and "Hospital" not in out["companies"]


def test_seeds_list_with_an_unknown_profile_still_lists(pack_dir, capsys):
    _home([], [], [])
    assert main(["seeds", "list", "--profile", "no-such-profile"]) == 0
    assert json.loads(capsys.readouterr().out)["companies"] == []


# Issue #172: free-text family labels never match, so a shared distinctive role word relates two profiles.
def test_profiles_sharing_a_distinctive_role_word_are_related(pack_dir):
    _home([], [], [])
    _profile("data-eng", [], "data engineering / analytics", ["data engineer", "analytics engineer"])
    _profile("fullstack-data", [], "full-stack & data engineering", ["full stack developer", "data engineer"])
    _profile("accountant", [], "accounting", ["accountant", "senior accountant"])
    related = related_profile_slugs("data-eng", profiles.load_profile("data-eng"))
    assert "fullstack-data" in related
    assert "accountant" not in related and STRANGER not in related


def test_profiles_sharing_only_generic_role_words_are_not_related(pack_dir):
    _home([], [], [])
    _profile("sales-eng", [], "sales", ["senior sales engineer"])
    _profile("chem-eng", [], "chemistry", ["senior chemical engineer"])
    assert "chem-eng" not in related_profile_slugs("sales-eng", profiles.load_profile("sales-eng"))


# Codex review of #181: a shared level suffix ("II") or number is not a role word.
def test_profiles_sharing_only_a_level_suffix_are_not_related(pack_dir):
    _home([], [], [])
    _profile("analyst-ii", [], "data analysis", ["data analyst ii", "analyst 2"])
    _profile("nurse-ii", [], "nursing", ["registered nurse ii", "nurse 2"])
    assert "nurse-ii" not in related_profile_slugs("analyst-ii", profiles.load_profile("analyst-ii"))


def test_related_board_of_another_region_ranks_last_only_for_a_remote_profile_of_its_sector():
    # Issue #172: a related profile's board keeps that profile's region; a fully remote profile of the same sector
    # may still query it with leftover capacity, an on-site one never.
    seed = _seed("latamco", SIBLING, scope="LATAM")
    related = frozenset({SIBLING})
    owners = {SIBLING: frozenset({"technology"})}
    args = ("me", {"technology"}, "eu", "", related, owners)
    assert _rank(seed, *args, wide_scope=True) == (discover_stage.WIDE_SCOPE_RANK, "related")
    assert _rank(seed, *args, wide_scope=False) == (discover_stage.EXCLUDED_RANK, "excluded")
    other_sector = ("me", {"pharma_health"}, "eu", "", related, owners)
    assert _rank(seed, *other_sector, wide_scope=True) == (discover_stage.EXCLUDED_RANK, "excluded")
    feed = _seed("latamfeed", SIBLING, source_type="feed_discovered", scope="LATAM")
    assert _rank(feed, *args, wide_scope=True) == (discover_stage.WIDE_SCOPE_RANK, "feed")


def test_states_remote_only_needs_an_explicit_remote_policy():
    from ultron.core.remote_requirement import states_remote_only

    assert states_remote_only({"remote_policy": {"required": "full_remote"}})
    assert not states_remote_only({"remote_policy": {"required": "any"}})
    assert not states_remote_only({}) and not states_remote_only(None)


def test_fitting_seeds_leave_out_boards_stored_for_another_region(pack_dir):
    # Codex review of #183: wide-scope boards are queried with leftover capacity but must not shrink the deficit.
    (pack_dir / "t.yaml").write_text(yaml.safe_dump({"pack": {"id": "t", "usage": "active"}, "seeds": [
        {"company": "Latamco", "ats": "greenhouse", "board_identifier": "latamco", "country_scope": "LATAM",
         "sectors": ["technology"]},
    ]}), encoding="utf-8")
    _home([_seed("own", profiles.EXAMPLE_SLUG)], [], [])
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {}))
    criteria = run["profile_snapshot"]["criteria"]
    assert criteria.get("remote_policy", {}).get("required") == "full_remote"
    assert "technology" in criteria.get("sectors", [])
    selected, _groups, _stats = discover_stage._select_seeds(
        profiles.EXAMPLE_SLUG, criteria.get("sectors"), 50, 50, geo="eu", profile=run["profile_snapshot"])
    assert {seed.board_identifier for seed, _group in selected} == {"own", "latamco"}
    assert rounds.fitting_seeds(run)[0] == 1


def test_rank_puts_a_feed_hint_board_with_the_agent_boards():
    # Campaign C21: a board listing a fitting feed posting ranks with the agent's boards, not after the feeds.
    hint = seeds.FEED_HINT_SOURCE_TYPE
    assert _rank(_seed("hint", "me", hint), "me", set(), "eu", "", frozenset()) == (0, "hint")
    assert _rank(_seed("feed", "me", "feed_company"), "me", set(), "eu", "", frozenset()) == (4, "feed")
    # A related profile's feed_hint board is a related board here.
    assert _rank(_seed("hint", SIBLING, hint), "me", set(), "eu", "", frozenset({SIBLING})) == (2, "related")


def test_a_related_verified_row_is_not_hidden_by_the_same_boards_pack_row_for_another_region(pack_dir):
    # Campaign C22: Canonical's pack row (Latin America) hid the row a related profile verified for Europe, so the
    # European junior profile never queried the board.
    (pack_dir / "latam.yaml").write_text(yaml.safe_dump({"pack": {"id": "latam", "usage": "active"}, "seeds": [
        {"company": "Shared", "ats": "greenhouse", "board_identifier": "shared", "priority": 10,
         "country_scope": "LATAM", "sectors": ["technology"]}]}), encoding="utf-8")
    _home([], [_seed("shared", SIBLING)], [])
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    picked, _groups, _ = discover_stage._select_seeds(profiles.EXAMPLE_SLUG, [], 10, 100, profile=profile,
                                                      wide_scope=False)
    assert [(seed.board_identifier, group) for seed, group in picked] == [("shared", "related")]
    assert eligible_seed_count(profiles.EXAMPLE_SLUG, profile) == 1
    # load_inventory still keeps the first row (the pack row) for its other callers.
    rows = [s for s in seeds.load_inventory(profiles.EXAMPLE_SLUG, {SIBLING}) if s.board_identifier == "shared"]
    assert [s.country_scope for s in rows] == ["LATAM"]
