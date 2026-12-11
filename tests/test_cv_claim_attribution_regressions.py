"""Regression tests for claim attribution on Experience lines outside role bodies."""

from __future__ import annotations

from datetime import date

from ultron.cv.truth import check_claim_attribution

SOURCE = (
    "Experience\n"
    "Engineer at Beta\n"
    "Jan 2020 - Dec 2022\n"
    "- Reduced cloud costs by 30%\n"
    "Engineer at Acme\n"
    "Jan 2023 - Dec 2024\n"
    "- Built APIs\n"
)


def _check(draft: str) -> list[dict]:
    violations: list[dict] = []
    warnings: list[dict] = []
    check_claim_attribution(SOURCE, draft, [], date(2026, 12, 10), violations, warnings)
    return violations


def test_misattributed_metric_above_first_role_is_flagged() -> None:
    draft = SOURCE.replace("Experience\n", "Experience\nAt Acme, reduced cloud costs by 30%.\n")
    assert [v["type"] for v in _check(draft)] == ["unsupported_claim_attribution"]


def test_misattributed_metric_between_title_and_dates_is_flagged() -> None:
    draft = SOURCE.replace(
        "Engineer at Acme\nJan 2023", "Engineer at Acme\nReduced cloud costs by 30% at Acme\nJan 2023"
    )
    assert [v["type"] for v in _check(draft)] == ["unsupported_claim_attribution"]


def test_misattributed_bullet_between_title_and_dates_is_flagged() -> None:
    draft = SOURCE.replace(
        "Engineer at Acme\nJan 2023", "Engineer at Acme\n- Reduced cloud costs by 30%\n- Built APIs\nJan 2023"
    )
    assert [violation["type"] for violation in _check(draft)] == ["unsupported_claim_attribution"]


def test_original_employer_can_name_its_metric_before_the_dates() -> None:
    draft = SOURCE.replace(
        "Jan 2020 - Dec 2022\n- Reduced cloud costs by 30%", "- Reduced cloud costs by 30%\nJan 2020 - Dec 2022"
    )
    assert _check(draft) == []


def test_unchanged_draft_has_no_attribution_violation() -> None:
    assert _check(SOURCE) == []
