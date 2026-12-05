"""Remote-job listing sites that copy employers' postings are aggregators, not employers."""

from __future__ import annotations

import pytest

from ultron.core.feeds.urls import is_aggregator_host


# globalremotely.com reached a live sweep's shortlist as if it were the employer's posting.
@pytest.mark.parametrize("host", ["globalremotely.com", "www.globalremotely.com", "remotefirstjobs.com", "jooble.org"])
def test_listing_sites_are_aggregators(host):
    assert is_aggregator_host(host)


@pytest.mark.parametrize("host", ["boards.greenhouse.io", "jobs.ashbyhq.com", "careers.example.com"])
def test_employer_and_ats_hosts_are_not_aggregators(host):
    assert not is_aggregator_host(host)
