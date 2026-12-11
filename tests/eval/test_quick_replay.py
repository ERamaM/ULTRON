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
    hybrid = row(103)
    hybrid["posting"]["remote_hint"] = "Hybrid"
    snapshot = freeze([{"seed": SEED, "rows": [
        row(100), row(101, location="Office Based - London, UK"),
        row(102, location="Home based - EMEA | On-site London, UK"), hybrid,
    ]}])
    labels = {f"greenhouse:example:{job}": job in {100, 102} for job in range(100, 104)}
    result = replay(PROFILE, snapshot, labels)
    assert result == replay(PROFILE, snapshot, labels)
    assert set(result["ranked"]) == {"greenhouse:example:100", "greenhouse:example:102"}
    assert result["relevant_returned"] == 2
    assert result["sources"]["boards"]["prefiltered"] == 2
    with pytest.raises(ValueError, match="checksum"):
        replay(PROFILE, {**snapshot, "sha256": "wrong"}, labels)
    with pytest.raises(ValueError, match="frozen identities"):
        replay(PROFILE, snapshot, {"outside": True})
    with pytest.raises(ValueError, match="frozen identities"):
        replay(PROFILE, snapshot, {"greenhouse:example:100": 1})
    assert replay(PROFILE, snapshot, {"greenhouse:example:100": None})["unjudged_returned"] == 2


def test_replay_lists_a_metadata_only_posting_without_attempting_network():
    entry = row(100)
    del entry["posting"]["description"]
    snapshot = freeze([{"seed": SEED, "rows": [entry]}])
    result = replay(PROFILE, snapshot, {"greenhouse:example:100": True})
    assert result["ranked"] == ["greenhouse:example:100"]
    assert result["inspected"]["attempted"] == 1
    assert result["inspected"]["requests"] == 0


def test_ndcg_lower_bound_accounts_for_unjudged_rows_beyond_the_limit():
    rows = [row(100), row(101, location="Home based - EMEA | On-site London, UK")]
    snapshot = freeze([{"seed": SEED, "rows": rows}])
    result = replay(PROFILE, snapshot, {"greenhouse:example:100": True}, limit=1)
    assert result["ranked"] == ["greenhouse:example:100"]
    assert result["ndcg_at_10_lower_bound"] == pytest.approx(0.613147)
    assert result["unjudged_returned"] == 0


def test_main_reads_and_writes_utf8_whatever_the_locale(monkeypatch):
    import io
    import json
    import sys

    import quick_replay

    payload = {"boards": [{"seed": SEED, "rows": [row(100, location="Łódź, Polska")]}], "as_of": "2026-01-01"}
    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8")), encoding="cp1252")
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out, encoding="cp1252"))
    monkeypatch.setattr(sys, "argv", ["quick_replay.py", "freeze"])
    quick_replay.main()
    sys.stdout.flush()
    report = json.loads(out.getvalue().decode("utf-8"))
    assert report["boards"][0]["rows"][0]["posting"]["location"] == "Łódź, Polska"
