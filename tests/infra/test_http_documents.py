"""Binary job documents never reach parsers that expect HTML or JSON."""

import httpx
import pytest

from ultron.infra.http_errors import HttpError, RequestBudgetExceeded
from ultron.infra.net import HttpClient

URL = "https://careers.timber.example/jobs/notice"
PDF = b"%PDF-1.6\n\x96\xff\x00\n%%EOF\n"


def client(body=PDF, *, mime="", status=200, max_requests=10, **options):
    headers = {"Content-Type": mime, "Location": URL + "/next"}
    return HttpClient(
        max_requests=max_requests, max_requests_per_host=10,
        transport=httpx.MockTransport(lambda req: httpx.Response(status, content=body, headers=headers)),
        resolver=lambda h, p: ["93.184.216.34"], min_interval_per_host=0.0, sleep=lambda s: None, **options,
    )


@pytest.mark.parametrize("call", ["get_text", "request_text", "request_json"])
@pytest.mark.parametrize("data, mime", [
    (PDF, "text/html"),
    (b"\xef\xbb\xbf \t" + PDF, ""),
    (b"{}", "APPLICATION/PDF; charset=UTF-8"),
])
def test_document_is_not_a_text_page(call, data, mime):
    with client(data, mime=mime) as c:
        with pytest.raises(HttpError, match="PDF"):
            getattr(c, call)(URL)
        assert c.requests_made == 1


def test_single_response_preserves_binary_and_charges_the_shared_budget():
    with client(max_requests=1) as c:
        assert c.request_pdf(URL, max_bytes=len(PDF)) == PDF
        with pytest.raises(RequestBudgetExceeded):
            c.get_text(URL)


@pytest.mark.parametrize("status", [206, 302, 403, 404, 429])
def test_no_partial_document_redirect_or_rate_limit_retry(status):
    with client(status=status) as c:
        with pytest.raises(HttpError) as err:
            c.request_pdf(URL, max_bytes=1024)
        assert err.value.status_code == status
        assert c.requests_made == 1


@pytest.mark.parametrize("data", [b"<html>not a PDF</html>", PDF[:-6], b"not-pdf", b""])
def test_a_mime_label_cannot_confirm_a_complete_document(data):
    with client(data, mime="application/pdf") as c, pytest.raises(HttpError, match="PDF"):
        c.request_pdf(URL, max_bytes=1024)


@pytest.mark.parametrize("local,shared", [(10, 1000), (1000, 10)])
def test_pdf_must_fit_both_byte_limits(local, shared):
    with client(max_bytes=shared) as c, pytest.raises(HttpError, match="limit"):
        c.request_pdf(URL, max_bytes=local)


def test_invalid_byte_limit_prevents_dispatch():
    with client() as c:
        with pytest.raises(ValueError, match="positive"):
            c.request_pdf(URL, max_bytes=0)
        assert not c.requests_made


def test_an_error_status_survives_without_the_pdf_body():
    with client(status=404) as c:
        assert c.get_text(URL) == (404, URL, "")
