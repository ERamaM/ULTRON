"""A role noun only one profile term gives needs that term's qualifier when the profile has a shared noun."""

from __future__ import annotations

import pytest

from ultron.core.rules.role_matching import title_names_role_family

DATA_ANALYST = ["data analyst", "bi analyst", "business intelligence analyst", "analytics engineer",
                "product analyst", "analista de datos", "Senior Data Analyst"]
FPA = ["fp&a", "Senior FP&A Analyst", "Finance Business Partner", "FP&A Manager"]


# Live (campaign E10): "analytics engineer" in a data-analyst profile let any engineer title with SQL or Python in
# its body pass the family check: data, customer and security engineers reached the agent as heuristic keeps.
@pytest.mark.parametrize(("title", "expected"), [
    ("senior customer engineer", False),
    ("data engineer", False),
    ("analytics engineer", True),
    ("senior data analyst", True),
    ("analista de datos sr", True),
])
def test_a_minor_noun_needs_its_qualifier(title, expected):
    assert title_names_role_family(title, DATA_ANALYST) is expected


def test_without_a_shared_noun_every_noun_counts_alone():
    assert title_names_role_family("finance business partner (revenue)", FPA)
    assert title_names_role_family("product manager", FPA)  # unchanged: no noun is shared by two terms
