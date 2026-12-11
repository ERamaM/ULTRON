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


# Quick search (campaign E07) served listing pages of these sites as open postings.
@pytest.mark.parametrize("host", ["dailyremote.com", "remotestack.in", "remotelyaijobs.com", "www.glassdoor.co.in",
                                  "glassdoor.es"])
def test_listing_sites_seen_in_quick_search_are_aggregators(host):
    assert is_aggregator_host(host)


def test_listing_pages_of_these_sites_are_not_employer_pages():
    from ultron.stages.scout_resolve import classify_find

    assert classify_find("https://dailyremote.com/remote-ai-engineer-jobs").outcome == "aggregator"
    excluded = classify_find("https://www.glassdoor.co.in/Job/remote-senior-llm-engineer-jobs.htm")
    assert (excluded.outcome, excluded.reason) == ("rejected", "blocked_source")


@pytest.mark.parametrize(("url", "expected"), [
    ("https://jobs.lever.co/jobgether/98eed333-4b81-4627-83ca-4b4ccc624656", True),  # session ab-fin3
    ("https://jobs.lever.co/example/98eed333-4b81-4627-83ca-4b4ccc624656", False),
    ("https://boards.greenhouse.io/glassdoor/jobs/123", False),  # an aggregator hiring for itself
    ("https://jobgether.com/offer/abc", False),  # a host, not an ATS board (``is_aggregator_host`` covers it)
])
def test_is_aggregator_board(url, expected):
    from ultron.core.feeds.urls import is_aggregator_board

    assert is_aggregator_board(url) is expected


def test_web_hits_on_aggregator_boards_and_four_day_week_copies_are_dropped():
    from ultron.stages.candidates import hit_drop_reason

    assert hit_drop_reason("https://jobs.lever.co/jobgether/98eed333-4b81-4627-83ca-4b4ccc624656") == "aggregator"
    assert hit_drop_reason("https://4dayweek.io/job/finance-business-partner-at-example-03b00b79") == "aggregator"
    assert hit_drop_reason("https://jobs.lever.co/example/98eed333-4b81-4627-83ca-4b4ccc624656") == ""


@pytest.mark.parametrize("url", [
    # A/B session ab-fin6: listing pages rescued from ``outside_ats_allowlist`` and copies kept by the heuristic.
    "https://www.virtualvocations.com/job/fpa-manager-3228744-i.html",
    "https://www.eu-startups.com/job/senior-financial-analyst-remote",
    "https://jobera.com/job/example-finance-business-partner-manager-remote-0c74b7f7",
    "https://www.nomado24.de/en/remote-jobs/job/finance-business-partner-remote-5d06b560f9",
])
def test_job_board_copies_seen_in_web_finds_are_dropped_and_never_rescued(url):
    from ultron.stages.candidates import hit_drop_reason
    from ultron.stages.filter import allows_outside_allowlist

    host = url.split("/")[2]
    assert hit_drop_reason(url) == "aggregator"
    row = {"candidate": {"source_type": "web_search"}, "job": {"apply_url": url, "domain": host},
           "ats_fingerprint": True}
    assert not allows_outside_allowlist(row)


@pytest.mark.parametrize("url", [
    # A/B session rn1: public and multi-employer job boards that web finds returned; one answered 403 and then
    # ``host_blocked`` for 18 URLs at fetch.
    "https://findajob.dwp.gov.uk/details/18111938",
    "https://www.jobs.service.gov.uk/jobs/6a84a1f0f29bb41dedd4659c",
    "https://www.carehome.co.uk/jobs/job.cfm/id/96009134353",
])
def test_public_and_multi_employer_job_boards_are_aggregator_listings(url):
    from ultron.stages.candidates import hit_drop_reason

    assert hit_drop_reason(url) == "aggregator"


def test_other_government_hosts_are_not_aggregators():
    from ultron.core.feeds.urls import is_aggregator_host, is_aggregator_name

    assert not is_aggregator_host("www.gov.uk")
    assert not is_aggregator_host("dwp.gov.uk")
    assert not is_aggregator_host("apply-for-teacher-training.service.gov.uk")
    assert is_aggregator_name("Find a job")  # the board's own name on a hit names no employer
    assert not is_aggregator_name("Department for Work and Pensions")


def test_a_site_reposting_other_employers_postings_is_an_aggregator():
    # A/B session ab-fs2: a dreamworkhq.com page reposted an employer's posting ("View original posting", a salary
    # marked "Dreamwork estimate - not employer-provided") and was read as that employer's own page.
    from ultron.core.feeds.urls import is_aggregator_host

    assert is_aggregator_host("www.dreamworkhq.com")
    assert is_aggregator_host("dreamworkhq.com")


@pytest.mark.parametrize("host", ["arc.net", "startup.com", "join.de", "hiring.com", "reed.com", "jobs.bosch", "web3.com"])
def test_ordinary_labels_do_not_mark_other_hosts_as_aggregators(host):
    assert not is_aggregator_host(host)
