"""The board catalog: listings recorded at finalize, role-family counts and boards offered across role families."""

from __future__ import annotations

import json
from contextlib import closing
from types import SimpleNamespace

import pytest
import yaml

from ultron import seeds
from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.core.models import AtsBoardSeed
from ultron.profiles import store as profiles
from ultron.profiles.families import distinctive_role_words, family_fingerprint, family_title_hits
from ultron.stages import board_catalog as catalog
from ultron.stages.board_catalog import (
    CatalogOffer,
    build_offer,
    count_missing_families,
    family_words,
    listing_row,
    load_catalog_offer,
)
from ultron.stages.discover import EXCLUDED_RANK, WIDE_SCOPE_RANK, _select_seeds, eligible_seed_count
from ultron.storage import board_catalog, ledger
from ultron.storage.board_catalog import BoardListing

FINANCE = "finance-test"
ENGINEER = "engineer-test"
FINANCE_TITLES = ["Senior Financial Controller", "Backend Engineer"]
ENGINEERING_TITLES = ["Backend Engineer", "Platform Engineer"]


def _row(profiles_: list[str] | None = None, scope: str = "EU") -> SimpleNamespace:
    return SimpleNamespace(profiles=profiles_ or [], country_scope=scope)


def _fits(_seed) -> bool:
    return True


def test_catalog_ranks_match_the_discover_ranks_they_stand_for():
    assert catalog.CATALOG_BROAD_RANK == WIDE_SCOPE_RANK
    assert catalog.CATALOG_EXCLUDED_RANK == EXCLUDED_RANK


def test_build_offer_splits_family_broad_and_misses():
    listings = {
        "greenhouse:fin": BoardListing("greenhouse:fin", "Fin", 5, ()),
        "greenhouse:big": BoardListing("greenhouse:big", "Big", catalog.BROAD_MIN_LISTED, ()),
        "greenhouse:small": BoardListing("greenhouse:small", "Small", 3, ()),
        "greenhouse:unrelated": BoardListing("greenhouse:unrelated", "Unrelated", 99, ()),
    }
    counts = {"greenhouse:fin": (1, 1), "greenhouse:big": (2, 0), "greenhouse:small": (0, 0),
              "greenhouse:unrelated": (0, 0)}
    # A board never listed is large from its verification; a listed one from its listing.
    sizes = {"greenhouse:verified": 40, "greenhouse:small": 500, "greenhouse:tiny": 2}
    offer = build_offer(listings, counts, sizes)
    assert offer.family == {"greenhouse:fin"}
    # Not offered as large: no title of the unrelated board even names a word of the profile's family.
    assert offer.broad == {"greenhouse:big", "greenhouse:verified"}
    assert offer.misses == {"greenhouse:big", "greenhouse:small", "greenhouse:unrelated"}
    assert offer.keys == {"greenhouse:fin", "greenhouse:big", "greenhouse:verified"}
    assert [offer.family_order(k) for k in ("greenhouse:fin", "greenhouse:new", "greenhouse:small")] == [0, 1, 2]


def test_offer_rank_leaves_linked_rows_and_offers_other_families_below_related():
    offer = CatalogOffer(family=frozenset({"k:fam"}), broad=frozenset({"k:big"}))
    base_pack = (1, "pack")
    assert offer.rank(_row(["me"]), "k:fam", (3, "other"), linked=True, fits=_fits) == (3, "other")
    assert offer.rank(_row(["eng"]), "k:fam", base_pack, linked=False, fits=_fits) == (2.5, "catalog")
    assert offer.rank(_row(["eng"]), "k:big", base_pack, linked=False, fits=_fits) == (5, "catalog")
    assert offer.rank(_row(["eng"]), "k:big", base_pack, linked=False, fits=_fits, broad=False) == (6, "excluded")
    # A pack board of another sector is offered only with family titles, never only for its size.
    assert offer.rank(_row(), "k:big", (6, "excluded"), linked=False, fits=_fits) == (6, "excluded")
    # An auto row of an unrelated profile is never ranked as a pack row by the fallthrough.
    assert offer.rank(_row(["eng"]), "k:none", base_pack, linked=False, fits=_fits) == (6, "excluded")
    # The region must fit.
    assert offer.rank(_row(["eng"]), "k:fam", base_pack, linked=False, fits=lambda s: False) == (6, "excluded")
    # A pack row keeps a better rank of its own, and a pack row of another sector is offered by the catalog.
    assert offer.rank(_row(), "k:fam", base_pack, linked=False, fits=_fits) == base_pack
    assert offer.rank(_row(), "k:fam", (6, "excluded"), linked=False, fits=_fits) == (2.5, "catalog")


def _finance_profile() -> dict:
    return {"criteria": {"role_focus_terms": ["financial controller"], "role_signal_terms": ["ifrs"]}}


def test_family_title_hits_checks_only_titles_naming_a_distinctive_word():
    checked: list[str] = []

    def matches(title: str) -> bool:
        checked.append(title)
        return "Controller" in title

    titles = ["Backend Engineer", "Financial Analyst", "Financial Controller", "Controller"]
    words = distinctive_role_words(_finance_profile())
    assert family_title_hits(titles, words, matches) == (3, 1)
    assert checked == ["Financial Analyst", "Financial Controller"]  # stops at the first confirmed title
    assert family_title_hits(["Backend Engineer"], words, matches) == (0, 0)
    assert family_title_hits(titles, frozenset(), matches) == (0, 0)


def test_family_fingerprint_changes_with_role_terms_only():
    base = _finance_profile()
    same = {**base, "name": "renamed"}
    other = {"criteria": {**base["criteria"], "role_focus_terms": ["accountant"]}}
    assert family_fingerprint(base) == family_fingerprint(same) != family_fingerprint(other)


def test_count_missing_families_skips_counted_boards_and_respects_the_budget():
    listings = {
        f"greenhouse:b{i}": BoardListing(f"greenhouse:b{i}", "B", 10 - i, ("Financial Analyst",) * 3)
        for i in range(5)
    }
    listings["greenhouse:eng"] = BoardListing("greenhouse:eng", "Eng", 1, ("Backend Engineer",))
    calls: list[str] = []

    def never(title: str) -> bool:
        calls.append(title)
        return False

    words = distinctive_role_words(_finance_profile())
    out = count_missing_families(listings, {"greenhouse:b0": 1}, words, never, budget=4)
    assert "greenhouse:b0" not in out
    assert len(calls) == 4  # largest boards first, stopped at the budget
    # b2 got one check of the three it needs: its miss is not certain, so it is left for a later call.
    assert set(out) == {"greenhouse:b1"}
    # A board without a candidate title costs no check.
    assert count_missing_families({"greenhouse:eng": listings["greenhouse:eng"]}, {}, words, never,
                                  budget=1) == {"greenhouse:eng": (0, 0)}


def test_family_words_use_target_titles_when_focus_terms_are_empty():
    # A profile with target titles but no role focus terms still narrows titles (and counts a family board).
    profile = {"criteria": {"target_titles": ["Financial Controller"]}}
    assert distinctive_role_words(profile) == frozenset()
    matcher = RoleFamilyTitles.from_profile(profile)
    words = family_words(matcher)
    assert {"financial", "controller"} <= words
    assert family_title_hits(["Financial Controller", "Backend Engineer"], words, matcher.matches) == (1, 1)


def test_family_words_fall_back_to_the_vocabulary_pack_defaults():
    matcher = RoleFamilyTitles.from_profile({"criteria": {"vocabulary_packs": ["ai-ml"]}})
    assert matcher.role_terms == ()
    assert family_words(matcher)


def test_listing_row_counts_the_family_with_the_title_only_matcher():
    # The cached count never depends on the run's location filters: only the titles and the matcher decide it.
    profile = _finance_profile()
    matcher = RoleFamilyTitles.from_profile(profile)
    row = listing_row("greenhouse:fin", "Fin", ["Financial Controller", "Backend Engineer", "Financial Controller"],
                      profile, matcher)
    assert row["listed"] == 3
    assert row["titles"] == ["Financial Controller", "Backend Engineer"]
    assert (row["candidates"], row["matched"]) == (1, 1)
    assert row["fingerprint"] == family_fingerprint(profile)
    empty = listing_row("greenhouse:eng", "Eng", ["Backend Engineer"], profile, matcher)
    assert (empty["candidates"], empty["matched"]) == (0, 0)


# --- storage ----------------------------------------------------------------------------------------


def test_record_run_listings_replaces_a_board_listing_and_its_cached_counts_when_titles_change():
    rows = [{"seed_key": "greenhouse:acme", "company": "Acme", "listed": 3, "matched": 2,
             "fingerprint": "fp-run", "titles": ["A", "A", " B  c ", ""]},
            {"seed_key": "", "titles": ["ignored"]}]
    with closing(ledger.connect()) as conn:
        with conn:
            assert board_catalog.record_run_listings(conn, "run-1", "runner", rows) == 1
            board_catalog.store_family_count(conn, "greenhouse:acme", "other", "fp-other", candidates=2, matched=1)
        listing = board_catalog.read_listings(conn)["greenhouse:acme"]
        assert listing.listed == 3 and listing.titles == ("A", "B c")
        assert board_catalog.read_family_counts(conn, "runner", "fp-run") == {"greenhouse:acme": (2, 2)}
        with conn:  # the same titles again: other profiles' counts stay
            board_catalog.record_run_listings(conn, "run-2", "runner", rows[:1])
        assert board_catalog.read_family_counts(conn, "other", "fp-other") == {"greenhouse:acme": (2, 1)}
        with conn:  # new titles: counts made from the old ones are dropped
            board_catalog.record_run_listings(conn, "run-3", "runner", [{**rows[0], "titles": ["C"]}])
        assert board_catalog.read_family_counts(conn, "other", "fp-other") == {}


def test_title_sample_is_bounded():
    many = [f"Title {i}" for i in range(board_catalog.MAX_LISTING_TITLES + 50)]
    sample = board_catalog.title_sample(["x" * 500, *many])
    assert len(sample) == board_catalog.MAX_LISTING_TITLES
    assert len(sample[0]) == board_catalog.MAX_TITLE_CHARS


def test_ledger_v10_creates_the_catalog_tables_on_an_existing_v9_ledger(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite3"
    with closing(ledger.connect(path)) as conn:
        conn.execute("DROP TABLE board_listings")
        conn.execute("DROP TABLE board_family_counts")
        conn.execute("DROP TABLE board_leads")
        conn.execute("ALTER TABLE watchlist DROP COLUMN board_identifier")
        conn.execute("PRAGMA user_version = 9")
        conn.commit()
    with closing(ledger.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == ledger.SCHEMA_VERSION
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")}
        assert {"board_listings", "board_family_counts", "board_leads"} <= tables
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM seed_yield_runs").fetchone()[0] == 0


# --- selection --------------------------------------------------------------------------------------


@pytest.fixture
def empty_packs(tmp_path, monkeypatch):
    path = tmp_path / "packs"
    path.mkdir()
    (path / "t.yaml").write_text(yaml.safe_dump({"pack": {"id": "t", "usage": "active"}, "seeds": []}),
                                 encoding="utf-8")
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: path)


def _save_profile(slug: str, label: str, role_terms: list[str], signals: list[str]) -> dict:
    data = profiles.load_profile(profiles.EXAMPLE_SLUG)
    data["slug"], data["name"] = slug, slug
    data["criteria"] = {**data["criteria"], "vocabulary_packs": [], "role_family_label": label,
                        "role_focus_terms": role_terms, "target_titles": role_terms, "role_signal_terms": signals,
                        "sectors": []}
    (profiles._user_dir() / f"{slug}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return data


def _seed(board: str, owner: str, scope: str = "EU") -> AtsBoardSeed:
    return AtsBoardSeed(seed_id=f"greenhouse:{board}", company=board.title(), ats="greenhouse",
                        board_identifier=board, source_type="agent_generated", profiles=[owner], country_scope=scope,
                        verification={"method": "explicit", "postings": 3})


def _catalog_home(listings: dict[str, list[str]]) -> dict:
    profiles.install_example()
    finance = _save_profile(FINANCE, "finance", ["financial controller"], ["ifrs"])
    _save_profile(ENGINEER, "backend", ["backend engineer"], ["python"])
    seeds.add_seeds([_seed(board, ENGINEER) for board in listings] + [_seed("latam", ENGINEER, "LATAM")],
                    profile_slug=ENGINEER)
    rows = [{"seed_key": f"greenhouse:{board}", "company": board, "listed": len(titles), "titles": titles}
            for board, titles in listings.items()]
    rows.append({"seed_key": "greenhouse:latam", "company": "latam", "listed": 2, "titles": FINANCE_TITLES})
    with closing(ledger.connect()) as conn, conn:
        board_catalog.record_run_listings(conn, "run-0", ENGINEER, rows)
    return finance


def _groups(selected) -> dict[str, str]:
    return {seed.board_identifier: group for seed, group in selected}


def test_other_family_boards_listing_the_family_are_offered_and_count_toward_a_cold_start(empty_packs):
    big = ["Financial Systems Engineer"] + [f"Backend Engineer {i}" for i in range(catalog.BROAD_MIN_LISTED)]
    unrelated = [f"Backend Engineer {i}" for i in range(catalog.BROAD_MIN_LISTED)]
    finance = _catalog_home({"finboard": FINANCE_TITLES, "engboard": ENGINEERING_TITLES, "bigboard": big,
                             "pureeng": unrelated})

    selected, groups, _stats = _select_seeds(FINANCE, [], 50, 50, profile=finance)
    assert _groups(selected) == {"finboard": "catalog", "bigboard": "catalog"}
    assert [seed.board_identifier for seed, _ in selected] == ["finboard", "bigboard"]  # family board first
    assert groups["catalog"]["capped"] == 0
    # The LATAM board lists the family but its region does not fit; the small engineering board, and the large one
    # whose titles never name a word of the family, are not offered.
    # Only the board with family titles counts toward a cold start, not the large one.
    assert eligible_seed_count(FINANCE, finance) == 1
    narrow = _select_seeds(FINANCE, [], 50, 50, profile=finance, wide_scope=False)[0]
    assert _groups(narrow) == {"finboard": "catalog"}

    offer = load_catalog_offer(FINANCE, finance)
    with closing(ledger.connect()) as conn:
        cached = board_catalog.read_family_counts(conn, FINANCE, family_fingerprint(finance))
    assert offer.family == {"greenhouse:finboard", "greenhouse:latam"}
    assert cached["greenhouse:finboard"][1] == 1 and cached["greenhouse:engboard"] == (0, 0)


def test_large_verified_boards_are_offered_before_any_listing_and_without_a_ledger(empty_packs):
    profiles.install_example()
    finance = _save_profile(FINANCE, "finance", ["financial controller"], ["ifrs"])
    _save_profile(ENGINEER, "backend", ["backend engineer"], ["python"])
    large = _seed("large", ENGINEER).model_copy(update={"verification": {"method": "explicit", "postings": 120}})
    seeds.add_seeds([large, _seed("small", ENGINEER)], profile_slug=ENGINEER)
    selected = _select_seeds(FINANCE, [], 50, 50, profile=finance)[0]
    assert _groups(selected) == {"large": "catalog"}
    assert eligible_seed_count(FINANCE, finance) == 0
    from ultron.infra import home

    assert not (home.ultron_home() / "ultron.sqlite3").exists()


def test_cached_counts_are_reused_without_matching_again(empty_packs, monkeypatch):
    finance = _catalog_home({"finboard": FINANCE_TITLES})
    load_catalog_offer(FINANCE, finance)

    def fail(*_args, **_kwargs):
        raise AssertionError("counts were cached")

    monkeypatch.setattr(catalog, "count_missing_families", lambda listings, counted, *a, **k: (
        {} if set(listings) <= set(counted) else fail()))
    assert load_catalog_offer(FINANCE, finance).family == {"greenhouse:finboard", "greenhouse:latam"}


def test_no_ledger_means_no_offer_and_no_ledger_created():
    assert load_catalog_offer(FINANCE, _finance_profile()) == CatalogOffer()
    assert load_catalog_offer(FINANCE, None) == CatalogOffer()
    from ultron.infra import home

    assert not (home.ultron_home() / "ultron.sqlite3").exists()


# --- boards linked only by a shared role word ---------------------------------------------------------------------
LAB = "lab-test"
RESEARCH = "research-test"
SIBLING_LAB = "lab-sibling-test"
LAB_TITLES = ["Senior Materials Scientist", "Office Manager"]
RESEARCH_TITLES = ["Research Scientist", "Applied Scientist"]


def test_offer_ranks_a_word_linked_row_by_its_family_evidence():
    offer = CatalogOffer(family=frozenset({"k:fam"}), misses=frozenset({"k:miss", "k:none"}),
                         unnamed=frozenset({"k:none"}))
    related = (2, "related")

    def rank(key: str, **kw) -> tuple:
        return offer.rank(_row(["other"]), key, related, linked=False, fits=_fits, word_linked=True, **kw)

    assert rank("k:fam") == related
    assert rank("k:miss", kept=True) == related  # a posting kept from it is evidence too
    assert rank("k:miss") == (WIDE_SCOPE_RANK, "catalog")  # leftover capacity only, like other families' boards
    assert rank("k:new") == (WIDE_SCOPE_RANK, "catalog")
    assert rank("k:none") == (EXCLUDED_RANK, "excluded")  # no title even names a word of the family
    assert rank("k:new", broad=False) == (EXCLUDED_RANK, "excluded")  # never counted toward the seed target
    assert offer.rank(_row(["other"]), "k:fam", (WIDE_SCOPE_RANK, "related"), linked=False, fits=_fits,
                      word_linked=True) == (WIDE_SCOPE_RANK, "related")
    assert build_offer({}, {"k:a": (0, 0), "k:b": (2, 0), "k:c": (1, 1)}).unnamed == {"k:a"}


def _word_linked_home() -> tuple[dict, list[str]]:
    """A lab profile and a research profile sharing only the role word "scientist", the latter with four boards."""
    profiles.install_example()
    lab = _save_profile(LAB, "laboratory materials", ["materials scientist"], ["polymer"])
    _save_profile(RESEARCH, "research computing", ["research scientist"], ["python"])
    listings = {"labboard": LAB_TITLES, "resboard1": RESEARCH_TITLES, "resboard2": RESEARCH_TITLES,
                "plainboard": ["Office Manager", "Accountant"]}
    seeds.add_seeds([_seed(board, RESEARCH) for board in [*listings, "newboard"]], profile_slug=RESEARCH)
    seeds.add_seeds([_seed("ownboard", LAB)], profile_slug=LAB)
    rows = [{"seed_key": f"greenhouse:{board}", "company": board, "listed": len(titles), "titles": titles}
            for board, titles in listings.items()]
    with closing(ledger.connect()) as conn, conn:
        board_catalog.record_run_listings(conn, "run-0", RESEARCH, rows)
    return lab, list(listings)


def test_boards_of_a_profile_related_only_by_a_role_word_need_family_evidence_to_fit(empty_packs):
    from ultron.seeds import rounds
    from ultron.storage import runs

    lab, _boards = _word_linked_home()
    # Campaign materials-product-dev: boards of AI profiles sharing only "scientist" counted as fitting, hid the
    # seed deficit and took most of the board budget. Only the board listing the profile's family counts now.
    narrow = _select_seeds(LAB, [], 50, 50, profile=lab, wide_scope=False)[0]
    assert _groups(narrow) == {"ownboard": "agent", "labboard": "related"}
    run = runs.load_run(runs.new_run(LAB, "balanced", {}))
    assert rounds.fitting_seeds(run)[0] == 2
    assert eligible_seed_count(LAB, lab) == 2
    # Discover still explores the others with leftover capacity, after the in-family boards, except the board whose
    # titles never name a word of the profile's family.
    selected = _select_seeds(LAB, [], 50, 50, profile=lab)[0]
    order = [seed.board_identifier for seed, _group in selected]
    assert order[:2] == ["ownboard", "labboard"]
    assert set(order[2:]) == {"resboard1", "resboard2", "newboard"}
    assert "plainboard" not in order
    assert {group for seed, group in selected if seed.board_identifier.startswith(("res", "new"))} == {"catalog"}


def test_boards_of_a_profile_of_the_same_declared_family_still_fit_without_evidence(empty_packs):
    from ultron.seeds import rounds
    from ultron.storage import runs

    profiles.install_example()
    lab = _save_profile(LAB, "laboratory materials", ["materials scientist"], ["polymer"])
    _save_profile(SIBLING_LAB, "laboratory materials", ["polymer chemist"], ["polymer"])
    seeds.add_seeds([_seed(f"sib{i}", SIBLING_LAB) for i in range(3)], profile_slug=SIBLING_LAB)
    # No ledger and no listing yet: the same family label is evidence enough.
    run = runs.load_run(runs.new_run(LAB, "balanced", {}))
    assert rounds.fitting_seeds(run)[0] == 3
    assert set(_groups(_select_seeds(LAB, [], 50, 50, profile=lab)[0]).values()) == {"related"}


def test_a_board_checked_when_the_budget_runs_out_is_not_saved_as_a_miss():
    listings = {
        "greenhouse:full": BoardListing("greenhouse:full", "Full", 10, ("Financial Analyst",) * 3),
        "greenhouse:target": BoardListing("greenhouse:target", "Target", 5,
                                          ("Financial Analyst", "Financial Controller")),
    }
    words = distinctive_role_words(_finance_profile())

    def controller(title: str) -> bool:
        return "Controller" in title

    out = count_missing_families(listings, {}, words, controller, budget=4)
    assert out == {"greenhouse:full": (3, 0)}
    assert count_missing_families(listings, out, words, controller, budget=4) == {"greenhouse:target": (2, 1)}


def test_the_sweep_digest_reads_the_catalog_offer_without_counting(empty_packs, monkeypatch):
    from ultron.stages import sweep
    from ultron.storage import runs

    finance = _catalog_home({"finboard": FINANCE_TITLES})
    run_id = runs.new_run(FINANCE, "balanced")
    run = runs.load_run(run_id)
    run["profile_snapshot"] = finance
    runs._write_run(run_id, run)

    def fail(*_args, **_kwargs):
        raise AssertionError("the digest counted catalog boards")

    monkeypatch.setattr(catalog, "count_missing_families", fail)
    offer = json.loads(sweep._inventory_input(run_id).splitlines()[0])
    assert offer == [[], [], [], []]
    with closing(ledger.connect()) as conn:
        assert board_catalog.read_family_counts(conn, FINANCE, family_fingerprint(finance)) == {}


def test_catalog_recounts_only_legacy_misses_that_may_have_been_truncated(empty_packs, monkeypatch):
    profile = _finance_profile()
    legacy_fingerprint = "5b768375f836ad3c"  # Calculated by the unversioned implementation for this profile.
    titles = {
        "target": ["Financial Analyst", "Senior Financial Controller"],
        "confirmed": ["Financial Controller"],
        "single": ["Financial Compliance Analyst"],
        "unnamed": ["Office Manager"],
        "complete_miss": ["Financial Planning Assistant", "Financial Analyst"],
    }
    legacy = {"target": (2, 0), "confirmed": (1, 1), "single": (1, 0), "unnamed": (0, 0), "complete_miss": (2, 0)}
    rows = [{"seed_key": f"greenhouse:{board}", "company": board, "listed": len(sample), "titles": sample}
            for board, sample in titles.items()]
    with closing(ledger.connect()) as conn, conn:
        board_catalog.record_run_listings(conn, "run-0", ENGINEER, rows)
        for board, (candidates, matched) in legacy.items():
            board_catalog.store_family_count(conn, f"greenhouse:{board}", FINANCE, legacy_fingerprint,
                                             candidates=candidates, matched=matched)

    snapshot = load_catalog_offer(FINANCE, profile, count_missing=False)
    assert snapshot.family == {"greenhouse:confirmed"}
    assert snapshot.misses == {"greenhouse:single", "greenhouse:unnamed"}
    with closing(ledger.connect()) as conn:
        assert len(board_catalog.read_family_counts(conn, FINANCE, legacy_fingerprint)) == 5

    checked: list[str] = []
    matches = RoleFamilyTitles.matches

    def track(matcher, title):
        checked.append(title)
        return matches(matcher, title)

    monkeypatch.setattr(RoleFamilyTitles, "matches", track)
    offer = load_catalog_offer(FINANCE, profile)
    assert offer.family == {"greenhouse:target", "greenhouse:confirmed"}
    assert offer.misses == {"greenhouse:single", "greenhouse:unnamed", "greenhouse:complete_miss"}
    assert sorted(checked) == sorted(titles["target"] + titles["complete_miss"])
    with closing(ledger.connect()) as conn:
        assert board_catalog.read_family_counts(conn, FINANCE, family_fingerprint(profile)) == {
            "greenhouse:target": (2, 1), "greenhouse:complete_miss": (2, 0),
        }
        assert len(board_catalog.read_listings(conn)) == 5

    checked.clear()
    assert load_catalog_offer(FINANCE, profile) == offer
    assert not checked

    # A pending run may still finalize listings captured with the old fingerprint.
    with closing(ledger.connect()) as conn, conn:
        old_row = {**rows[0], "fingerprint": legacy_fingerprint, "matched": 0, "candidates": 2}
        board_catalog.record_run_listings(conn, "run-old", FINANCE, [old_row])
    assert "greenhouse:target" not in load_catalog_offer(FINANCE, profile, count_missing=False).misses
    assert load_catalog_offer(FINANCE, profile) == offer
    assert checked == titles["target"]
