import pytest
from quick_replay import freeze, replay

SEED = {"seed_id": "greenhouse:example", "company": "Example", "ats": "greenhouse",
        "board_identifier": "example"}
PROFILE = {"name": "Finance replay", "criteria": {"target_titles": ["Finance Manager"],
           "location_scope": {"preferred": ["Remote EMEA"]}, "remote_policy": {"required": "full_remote"}}}


def row(job_id, *, location="Home based - EMEA; Office Based - London, UK", extra="", source=True):
    return {**({"source_id": str(job_id)} if source else {}),
            "posting": {"title": "Finance Manager", "apply_url": f"https://careers.example.com/jobs?gh_jid={job_id}{extra}",
                        "location": location, "description": "Location: This role is home-based in EMEA."}}


def test_freeze_keeps_posting_query_ids_and_collapses_only_tracking():
    snapshot = freeze([{"seed": SEED, "rows": [row(100, source=False), row(101, source=False),
                                               row(101, extra="&utm_source=test", source=False)]}])
    assert snapshot["counts"]["greenhouse:example"] == {"received": 3, "retained": 2}
    assert [r["posting"]["apply_url"] for r in snapshot["boards"][0]["rows"]] == [
        "https://careers.example.com/jobs?gh_jid=100", "https://careers.example.com/jobs?gh_jid=101"]


def test_freeze_rejects_conflicting_source_identities():
    with pytest.raises(ValueError, match="distinct source IDs"):
        freeze([{"seed": SEED, "rows": [row(100), {**row(100), "source_id": "101"}]}])


def test_replay_preserves_remote_emea_alternative_and_office_control():
    snapshot = freeze([{"seed": SEED, "rows": [row(100), row(101, location="Office Based - London, UK")]}])
    labels = {"greenhouse:example:100": True, "greenhouse:example:101": False}
    result = replay(PROFILE, snapshot, labels)
    assert result == replay(PROFILE, snapshot, labels)
    assert result["ranked"] == ["greenhouse:example:100"]
    assert result["relevant_returned"] == 1
    assert result["sources"]["boards"]["prefiltered"] == 1
    with pytest.raises(ValueError, match="checksum"):
        replay(PROFILE, {**snapshot, "sha256": "wrong"}, labels)
    with pytest.raises(ValueError, match="frozen identities"):
        replay(PROFILE, snapshot, {"outside": True})
