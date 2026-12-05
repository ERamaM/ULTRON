"""Boards verified for a profile outside Europe are stored with that profile's region, not EU."""

from __future__ import annotations

import yaml

from ultron import seeds
from ultron.core.models import AtsBoardSeed
from ultron.seeds.inventory import UNCONFIRMED_SOURCE_TYPE
from ultron.stages.discover import profile_seed_scope, seed_scope_fits


def _profile(*preferred: str) -> dict:
    return {"criteria": {"location_scope": {"preferred": list(preferred)}}}


def test_profile_seed_scope_follows_the_profile_region():
    assert profile_seed_scope(_profile("Spain")) == "EU"
    assert profile_seed_scope(_profile("Colombia", "Remote LATAM")) == "LATAM"
    assert profile_seed_scope(_profile("Austin, TX")) == "US"
    assert profile_seed_scope(_profile("Japan")) == "GLOBAL"
    assert profile_seed_scope({}) == "GLOBAL"


# Live (campaign E10): boards verified for a Colombian profile were stored as country_scope EU, so a related LATAM
# profile excluded them and a European one was offered them.
def test_a_latam_board_fits_latam_profiles_only():
    scope = profile_seed_scope(_profile("Colombia"))
    assert seed_scope_fits(scope, _profile("Mexico"))
    assert not seed_scope_fits(scope, _profile("Spain"))
    assert not seed_scope_fits("EU", _profile("Mexico"))


def _seed(board: str, scope: str = "EU") -> AtsBoardSeed:
    return AtsBoardSeed(seed_id=f"api_greenhouse_{board}", company=board.title(), ats="greenhouse",
                        board_identifier=board, country_scope=scope)


def test_add_seeds_sets_the_scope_on_new_seeds_only():
    seeds.add_seeds([_seed("oldco")], profile_slug="eu-profile")
    seeds.add_seeds([_seed("oldco"), _seed("newco")], profile_slug="latam-profile", country_scope="LATAM")
    rows = yaml.safe_load(seeds.auto_seeds_path().read_text(encoding="utf-8"))["seeds"]
    scopes = {row["board_identifier"]: row["country_scope"] for row in rows}
    assert scopes == {"oldco": "EU", "newco": "LATAM"}


def test_a_promoted_seed_keeps_the_region_it_was_stored_with():
    # Codex review: an unconfirmed board stored for a LATAM profile, verified later, must not fall back to EU.
    guessed = _seed("guessco").model_copy(update={"source_type": UNCONFIRMED_SOURCE_TYPE})
    seeds.add_seeds([guessed], profile_slug="latam-profile", country_scope="LATAM")
    seeds.add_seeds([_seed("guessco")], profile_slug="latam-profile")
    rows = yaml.safe_load(seeds.auto_seeds_path().read_text(encoding="utf-8"))["seeds"]
    row = next(r for r in rows if r["board_identifier"] == "guessco")
    assert row["country_scope"] == "LATAM" and row["source_type"] != UNCONFIRMED_SOURCE_TYPE
