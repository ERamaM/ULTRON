"""The bundled tech company lists are skipped for a profile limited to other sectors."""

from __future__ import annotations

import pytest

from ultron.stages.feeds import takes_technology_companies


# Live (campaign E09): an Irish nursing profile (pharma_health) got 98 tech companies from the company lists, and
# discovery then queried 71 tech boards.
@pytest.mark.parametrize(("sectors", "expected"), [
    (None, True),
    ([], True),
    (["technology"], True),
    (["software", "fintech"], True),  # "software" is an alias of technology
    (["saas"], True),  # unknown free text: kept, as before
    (["pharma_health"], False),
    (["Pharma and health", "public_education"], False),
])
def test_company_lists_fit_only_technology_or_unknown_sectors(sectors, expected):
    criteria = {} if sectors is None else {"sectors": sectors}
    assert takes_technology_companies({"criteria": criteria}) is expected
