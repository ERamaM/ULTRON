"""The Workday detail API URL for a posting on a shared host names the tenant from the path."""

from __future__ import annotations

import pytest

from ultron.stages.fetch import _workday_cxs_detail_url


# Live (campaign E09): every Bon Secours posting on wd5.myworkdaysite.com came back with an empty body, because
# the detail request used the host label "wd5" as tenant and the API answered 422.
@pytest.mark.parametrize(("url", "expected"), [
    ("https://wd5.myworkdaysite.com/en-US/recruiting/easyservice/bon_secours_careers/job/Galway/Staff-Nurse_R293875",
     "https://wd5.myworkdaysite.com/wday/cxs/easyservice/bon_secours_careers/job/Galway/Staff-Nurse_R293875"),
    ("https://wd1.myworkdaysite.com/recruiting/acme/External/job/Berlin/SRE_R1",
     "https://wd1.myworkdaysite.com/wday/cxs/acme/External/job/Berlin/SRE_R1"),
    ("https://acme.wd3.myworkdayjobs.com/en-US/External/job/Berlin/SRE_R1",
     "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/External/job/Berlin/SRE_R1"),
    # A site literally named "recruiting" is still the site, not a tenant marker.
    ("https://acme.wd3.myworkdayjobs.com/recruiting/job/Berlin/SRE_R1",
     "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/recruiting/job/Berlin/SRE_R1"),
])
def test_detail_url_tenant(url, expected):
    assert _workday_cxs_detail_url(url) == expected
