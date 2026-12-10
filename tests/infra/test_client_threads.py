"""One ``HttpClient`` shared by parallel threads keeps its budgets exact and never overlaps requests to one host."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from ultron.infra.http_errors import RequestBudgetExceeded
from ultron.infra.net import HttpClient
from ultron.infra.vendor_budget import VendorBudget


def _client(handler, *, max_requests: int, per_host: int = 100, **options) -> HttpClient:
    return HttpClient(
        max_requests=max_requests, max_requests_per_host=per_host, min_interval_per_host=0, sleep=lambda s: None,
        resolver=lambda *_: ["93.184.216.34"], transport=httpx.MockTransport(handler), **options,
    )


def _request(client: HttpClient, url: str) -> str:
    try:
        return client.request_text(url)
    except RequestBudgetExceeded as exc:
        return f"refused:{exc.scope}"


def test_parallel_threads_never_exceed_the_global_budget():
    sent: list[str] = []
    lock = threading.Lock()

    def handler(request):
        time.sleep(0.002)  # keep requests in flight together
        with lock:
            sent.append(request.url.host)
        return httpx.Response(200, text="ok")

    urls = [f"https://h{i % 8}.example.com/{i}" for i in range(40)]
    with _client(handler, max_requests=13) as client, ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(lambda url: _request(client, url), urls))
    assert len(sent) == 13 and client.requests_made == 13
    assert answers.count("ok") == 13 and answers.count("refused:global") == 27
    assert sum(client.requests_by_host().values()) == 13


def test_parallel_threads_keep_the_per_host_cap_and_one_request_at_a_time_per_host():
    in_flight: dict[str, int] = {}
    overlap: list[str] = []
    lock = threading.Lock()

    def handler(request):
        host = request.url.host
        with lock:
            in_flight[host] = in_flight.get(host, 0) + 1
            if in_flight[host] > 1:
                overlap.append(host)
        time.sleep(0.002)
        with lock:
            in_flight[host] -= 1
        return httpx.Response(200, text="ok")

    urls = [f"https://h{i % 2}.example.com/{i}" for i in range(30)]
    with _client(handler, max_requests=100, per_host=5) as client, ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(lambda url: _request(client, url), urls))
    assert overlap == []
    assert client.requests_by_host() == {"h0.example.com": 5, "h1.example.com": 5}
    assert answers.count("refused:host") == 20


@pytest.mark.parametrize("workers", [1, 8])
def test_parallel_threads_keep_a_vendor_within_its_share(workers):
    budget = VendorBudget(max_requests=10, block_threshold=2)
    sent: list[str] = []

    def handler(request):
        sent.append(request.url.host)
        return httpx.Response(200, text="ok")

    urls = [f"https://t{i}.vendor.example/{i}" for i in range(20)]
    with _client(handler, max_requests=100, vendor_of=lambda host: "acme" if host.endswith("vendor.example") else None,
                 vendor_budget=budget, vendor_share=0.5) as client, ThreadPoolExecutor(max_workers=workers) as pool:
        answers = list(pool.map(lambda url: _request(client, url), urls))
    assert len(sent) == 5 and budget.requests == {"acme": 5} and client.requests_by_vendor() == {"acme": 5}
    assert answers.count("refused:vendor") == 15
