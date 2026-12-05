"""Web finds outside the ATS allowlist go to the agent as rescued discards, and stay discarded without it."""

from __future__ import annotations

from ultron.core.models import ExtractedJob
from ultron.stages.filter import _web_find_rescue

PASSING = {"pipeline_characterization": {"outcome": "keep"}}


class _Evaluation:
    def model_copy(self, update):
        self.update = update
        return self

    def model_dump(self, mode):
        return self.update


def _job(domain: str) -> ExtractedJob:
    return ExtractedJob(apply_url=f"https://{domain}/jobs/1", domain=domain, title="Staff Nurse", company="HSE",
                        location="Galway, Ireland", body_text="Staff Nurse, Galway University Hospital.")


def _row(source_type: str = "web_search") -> dict:
    return {"candidate": {"source_type": source_type}, "identity_key": "id:1"}


def test_a_web_find_on_an_employer_site_is_rescued_with_a_discard_verdict():
    entry = _web_find_rescue(_row(), _job("about.hse.ie"), "outside_ats_allowlist",
                             characterize=lambda: {**PASSING, "_evaluation": _Evaluation()})
    assert entry is not None and entry["identity_key"] == "id:1"
    assert entry["heuristic"]["verdict"] == "discard" and entry["heuristic"]["keep"] is False
    assert entry["heuristic"]["discard_reason"] == "outside_ats_allowlist"


def test_aggregators_feeds_other_reasons_and_failing_pages_are_not_rescued():
    never = lambda: (_ for _ in ()).throw(AssertionError("not characterized"))
    assert _web_find_rescue(_row(), _job("remotive.com"), "outside_ats_allowlist", characterize=never) is None
    assert _web_find_rescue(_row("feed:remotive"), _job("about.hse.ie"), "outside_ats_allowlist",
                            characterize=never) is None
    assert _web_find_rescue(_row(), _job("about.hse.ie"), "expired_or_closed", characterize=never) is None
    failing = {"pipeline_characterization": {"outcome": "discard"}, "_evaluation": _Evaluation()}
    assert _web_find_rescue(_row(), _job("about.hse.ie"), "outside_ats_allowlist",
                            characterize=lambda: failing) is None
