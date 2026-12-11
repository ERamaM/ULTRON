"""iCIMS page-0 transport errors keep their HttpError status (audit finding)."""

from __future__ import annotations

import pytest

from ultron.core.ats.clients.icims import fetch_icims_jobs
from ultron.infra.http_errors import HttpError
from ultron.infra.urlpolicy import URLRejected


class _Failing:
    def __init__(self, exc):
        self.exc = exc

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        raise self.exc

    def request_text(self, url, timeout=None):
        raise self.exc


@pytest.mark.parametrize("status", [404, 429, 403, 503])
def test_icims_first_page_http_error_keeps_its_status(status):
    with pytest.raises(HttpError) as caught:
        fetch_icims_jobs("careers-acme.icims.com", client=_Failing(HttpError("x", status_code=status)))
    assert caught.value.status_code == status


def test_icims_first_page_url_rejection_propagates():
    with pytest.raises(URLRejected):
        fetch_icims_jobs("careers-acme.icims.com", client=_Failing(URLRejected("dns_resolution_failed")))
