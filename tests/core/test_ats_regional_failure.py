"""Lever and Jobvite report the primary host's failure, not the EU fallback's 404 (audit finding)."""

from __future__ import annotations

import pytest

from ultron.core.ats.clients.base import AtsClientError, regional_failure
from ultron.core.ats.clients.jobvite import fetch_jobvite_jobs
from ultron.core.ats.clients.lever import fetch_lever_jobs
from ultron.infra.http_errors import HttpError
from ultron.infra.urlpolicy import URLRejected


class _ByHost:
    """Answers or raises per host, offline."""

    def __init__(self, answers: dict[str, object]):
        self.answers = answers

    def _answer(self, url):
        for host, answer in self.answers.items():
            if f"//{host}/" in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(url)

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        return self._answer(url)

    def request_text(self, url, timeout=None):
        return self._answer(url)


def _status(exc_info) -> int | None:
    return exc_info.value.status_code


def test_lever_primary_outage_is_not_masked_by_eu_404():
    client = _ByHost({"api.lever.co": HttpError("down", 503), "api.eu.lever.co": HttpError("nf", 404)})
    with pytest.raises(HttpError) as caught:
        fetch_lever_jobs("acme", client=client)
    assert _status(caught) == 503


def test_jobvite_primary_outage_is_not_masked_by_eu_404():
    client = _ByHost({"jobs.jobvite.com": HttpError("down", 503), "jobs.eu.jobvite.com": HttpError("nf", 404)})
    with pytest.raises(HttpError) as caught:
        fetch_jobvite_jobs("acme", client=client)
    assert _status(caught) == 503


def test_jobvite_primary_outage_is_not_masked_by_eu_support_redirect():
    client = _ByHost({"jobs.jobvite.com": HttpError("down", 503), "jobs.eu.jobvite.com": "<html>Support</html>"})
    with pytest.raises(HttpError) as caught:
        fetch_jobvite_jobs("acme", client=client)
    assert _status(caught) == 503


def test_jobvite_unknown_tenant_is_still_board_not_found():
    client = _ByHost({"jobs.jobvite.com": "<html>Support</html>", "jobs.eu.jobvite.com": "<html>Support</html>"})
    with pytest.raises(AtsClientError, match="board_not_found"):
        fetch_jobvite_jobs("acme", client=client)


def test_regional_failure_prefers_a_non_404_status():
    primary_404, eu_503 = HttpError("nf", 404), HttpError("down", 503)
    assert regional_failure([primary_404, eu_503]) is eu_503
    both = [HttpError("nf", 404), HttpError("nf", 404)]
    assert regional_failure(both) is both[0]


def test_regional_failure_keeps_primary_404_over_fallback_rejection():
    primary_404 = HttpError("nf", 404)
    assert regional_failure([primary_404, URLRejected("dns_resolution_failed")]) is primary_404
