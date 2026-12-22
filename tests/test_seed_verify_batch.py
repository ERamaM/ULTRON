"""Concurrent seed verification: input-order results, serial page-hop allocation and low-yield guess deferral."""

from __future__ import annotations

import random
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from ultron.core.ats.registry import infer_vendor_from_host
from ultron.infra.net import HttpClient
from ultron.seeds import (
    PAGE_HOP_TOTAL,
    UNCHECKED_REASONS,
    PageHops,
    Proposal,
    VerifyResult,
    verify_batch,
    verify_proposal,
    verify_proposals,
)
from ultron.seeds.guess_deferral import (
    LOW_YIELD_GUESS_CAP,
    LOW_YIELD_VENDORS,
    deferred_guesses,
    evidenced_vendors,
    split_guesses,
)
from ultron.seeds.guesses import guessed_boards


def make_client(handler, *, max_requests: int = 5000) -> HttpClient:
    return HttpClient(max_requests=max_requests, max_requests_per_host=5000, min_interval_per_host=0.0,
                      transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                      sleep=lambda s: None)


def gh_jobs(board: str) -> dict:
    return {"jobs": [{"id": 1, "title": "Engineer", "absolute_url": f"https://boards.greenhouse.io/{board}/jobs/1",
                      "location": {"name": "Madrid"}}]}


def _jitter(url: str) -> None:
    """A small delay that differs per URL, so concurrent verifications finish in a shuffled order."""
    time.sleep(random.Random(zlib.crc32(url.encode())).random() * 0.002)


def site_handler(request: httpx.Request) -> httpx.Response:
    """``coN.com/careers`` links greenhouse board ``coNboard`` for even N; that board lists one posting."""
    _jitter(str(request.url))
    host, path = request.url.host, request.url.path
    if host.startswith("co") and host.endswith(".com") and path == "/careers":
        number = int(host[2:-4])
        link = f'<a href="https://job-boards.greenhouse.io/co{number}board">Jobs</a>' if number % 2 == 0 else ""
        return httpx.Response(200, html=f"<html><body>{link}</body></html>")
    if host == "boards-api.greenhouse.io" and path.startswith("/v1/boards/co") and path.endswith("board/jobs"):
        return httpx.Response(200, json=gh_jobs(path.split("/")[3]))
    return httpx.Response(404)


def _summary(results: list[VerifyResult | None]) -> list[tuple]:
    return [None if r is None else (r.proposal.company, r.status, r.reason, r.seed.seed_id if r.seed else None)
            for r in results]


# --- deferral helpers ---------------------------------------------------------------------------------------------

def test_split_guesses_keeps_order_and_moves_low_yield_vendors_apart():
    pairs = guessed_boards("Zeta Analytics Labs", "")
    main, low = split_guesses(pairs)
    assert main and low and len(main) + len(low) == len(pairs)
    assert all(v not in LOW_YIELD_VENDORS for v, _ in main) and all(v in LOW_YIELD_VENDORS for v, _ in low)
    assert main == [p for p in pairs if p[0] not in LOW_YIELD_VENDORS]


def test_deferred_guesses_send_one_slug_per_vendor_unless_evidence_points_to_it():
    _main, low = split_guesses(guessed_boards("Zeta Analytics Labs", ""))
    capped = deferred_guesses(low, frozenset())
    assert len(capped) <= LOW_YIELD_GUESS_CAP
    assert len({v for v, _ in capped}) == len(capped)  # one guess per vendor
    assert all(capped[i] == next(p for p in low if p[0] == v) for i, (v, _) in enumerate(capped))  # its first slug
    backed = deferred_guesses(low, frozenset({"breezy"}))
    assert [p for p in backed if p[0] == "breezy"] == [p for p in low if p[0] == "breezy"]
    assert deferred_guesses([], frozenset({"breezy"})) == []


def test_evidenced_vendors_read_the_proposal_urls_and_the_page_links():
    assert evidenced_vendors(Proposal("Acme", domain="acme.breezy.hr")) == {"breezy"}
    assert evidenced_vendors(Proposal("Acme", careers_url="https://acme.bamboohr.com/careers")) == {"bamboohr"}
    links = ["https://acme.homerun.co/", "https://jobs.lever.co/acme", "not a url", "mailto:x@acme.com"]
    assert evidenced_vendors(Proposal("Acme", domain="acme.com"), links) == {"homerun"}
    assert evidenced_vendors(Proposal("Acme")) == frozenset()


def _low_yield_requests(seen: list[str]) -> list[str]:
    return [url for url in seen if infer_vendor_from_host(httpx.URL(url).host) in LOW_YIELD_VENDORS]


def test_low_yield_guesses_come_last_and_are_capped():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(404)

    res = verify_proposal(Proposal("Zeta Analytics Labs"), client=make_client(handler), timeout=5)
    assert res.reason == "no_board_found"
    low = _low_yield_requests(seen)
    assert low and seen[-len(low):] == low  # after every other guess
    _main, all_low = split_guesses(guessed_boards("Zeta Analytics Labs", ""))
    assert len({infer_vendor_from_host(httpx.URL(u).host) for u in low}) == len(LOW_YIELD_VENDORS)
    assert len(all_low) > LOW_YIELD_GUESS_CAP  # the cap left guesses unsent


def test_a_capped_low_yield_guess_still_finds_a_board_on_its_first_slug():
    def handler(request):
        if request.url.host == "zetaanalyticslabs.breezy.hr":
            return httpx.Response(200, json=[{"id": "1", "name": "Engineer", "url": "https://zetaanalyticslabs.breezy.hr/p/1",
                                              "location": {"name": "Madrid"}}])
        return httpx.Response(404)

    res = verify_proposal(Proposal("Zeta Analytics Labs"), client=make_client(handler), timeout=5)
    assert res.candidate is not None and res.candidate["ats"] == "breezy"


def test_a_careers_page_link_to_a_low_yield_vendor_lifts_the_cap_for_that_vendor():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "zeta.com" and request.url.path == "/careers":
            return httpx.Response(200, html='<a href="https://widgets.breezy.hr/embed.js">Open roles</a>')
        return httpx.Response(404)

    verify_proposal(Proposal("Zeta Analytics Labs", domain="zeta.com"), client=make_client(handler), timeout=5)
    breezy = [u for u in _low_yield_requests(seen) if "breezy.hr" in u]
    _main, low = split_guesses(guessed_boards("Zeta Analytics Labs", "zeta.com"))
    guessed_hosts = {u.split("/")[2] for u in breezy} - {"widgets.breezy.hr"}  # the linked board itself
    assert guessed_hosts == {f"{slug}.breezy.hr" for vendor, slug in low if vendor == "breezy"}
    careers = seen.index("https://zeta.com/careers")
    assert all(seen.index(u) > careers for u in breezy)


# --- concurrency and determinism ----------------------------------------------------------------------------------

def test_results_follow_input_order_when_workers_finish_in_reverse(monkeypatch):
    count = 6
    finished = [threading.Event() for _ in range(count)]

    def fake(p, **_kwargs):
        index = int(p.company[3:])
        if index + 1 < count:  # finish only after every later proposal has finished
            assert finished[index + 1].wait(5)
        finished[index].set()
        return VerifyResult(p, "unresolved", None, 0, f"reason{index}")

    monkeypatch.setattr(verify_batch, "verify_proposal", fake)
    results = verify_proposals([Proposal(f"Co {i}") for i in range(count)], client=None, timeout=5, workers=count)
    assert [r.reason for r in results] == [f"reason{i}" for i in range(count)]


def test_page_hops_go_to_the_earliest_proposals_even_when_a_later_one_asks_first(monkeypatch):
    count = 4
    asked = [threading.Event() for _ in range(count)]
    granted: dict[int, bool] = {}

    def fake(p, *, page_hops, **_kwargs):
        index = int(p.company[3:])
        if index + 1 < count:  # ask only after every later proposal has asked (and is waiting for its turn)
            assert asked[index + 1].wait(5)
            time.sleep(0.01)
        asked[index].set()
        granted[index] = page_hops.take("same.example")
        return VerifyResult(p, "unresolved", None, 0, "no_board_found")

    monkeypatch.setattr(verify_batch, "verify_proposal", fake)
    hops = PageHops(total=2, per_host=5)
    verify_proposals([Proposal(f"Co {i}") for i in range(count)], client=None, timeout=5, page_hops=hops,
                     workers=count)
    assert granted == {0: True, 1: True, 2: False, 3: False}
    assert hops.used == {"same.example": 2}


def test_concurrent_verification_matches_a_serial_pass():
    proposals = [Proposal(f"Co{i}", domain=f"co{i}.com") for i in range(PAGE_HOP_TOTAL + 4)]
    serial_hops, parallel_hops = PageHops(), PageHops()
    serial = verify_proposals(proposals, client=make_client(site_handler), timeout=5, page_hops=serial_hops, workers=1)
    for _attempt in range(3):
        parallel_hops = PageHops()
        parallel = verify_proposals(proposals, client=make_client(site_handler), timeout=5, page_hops=parallel_hops)
        assert _summary(parallel) == _summary(serial)
        assert parallel_hops.used == serial_hops.used
    reasons = [r.reason for r in serial]
    assert reasons.count("page_budget_exhausted") == 4  # the hop budget ran out after PAGE_HOP_TOTAL proposals
    assert [r.status for r in serial[:PAGE_HOP_TOTAL:2]] == ["verified"] * (PAGE_HOP_TOTAL // 2)


def test_proposals_not_started_after_the_budget_ran_out_are_not_tried():
    proposals = [Proposal(f"Zeta {i} Labs") for i in range(20)]
    results = verify_proposals(proposals, client=make_client(lambda r: httpx.Response(404), max_requests=30),
                               timeout=5, workers=2)
    assert len(results) == 20
    assert any(r is not None and r.reason == "budget_exhausted" for r in results)
    assert results[-1] is None


def test_an_empty_batch_returns_nothing():
    assert verify_proposals([], client=None, timeout=5) == []


@pytest.mark.parametrize("workers", [1, 3])
def test_a_failing_verification_still_releases_its_page_hop_turn(monkeypatch, workers):
    def fake(p, *, page_hops, **_kwargs):
        if p.company == "Co 0":
            raise RuntimeError("boom")
        return VerifyResult(p, "unresolved", None, 0, str(page_hops.take("h")))

    monkeypatch.setattr(verify_batch, "verify_proposal", fake)
    with pytest.raises(RuntimeError):
        verify_proposals([Proposal(f"Co {i}") for i in range(3)], client=None, timeout=5, workers=workers)


def test_a_failed_call_releases_a_proposal_waiting_for_a_cancelled_one():
    hops = verify_batch.OrderedPageHops(PageHops(), 2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(hops.take, 1, "h")  # proposal 0 was cancelled: it never finishes its turn
        hops.close()
        assert waiting.result(timeout=10) is False


def test_explicit_guesses_are_sent_as_given_without_deferral():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(404)

    guesses = [("breezy", "zeta"), ("greenhouse", "zeta")]
    [res] = verify_proposals([Proposal("Zeta", domain="zeta.com")], client=make_client(handler), timeout=5,
                             page_hops=PageHops(total=0), guesses=[guesses])
    assert res is not None and res.status == "unresolved"
    vendors = [infer_vendor_from_host(httpx.URL(url).host) for url in seen]
    assert vendors[0] == "breezy" and set(vendors) == {"breezy", "greenhouse"}  # a low-yield guess, first


def test_guesses_go_to_their_own_proposal():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(404)

    proposals = [Proposal("Alpha", domain="alpha.com"), Proposal("Beta", domain="beta.com")]
    verify_proposals(proposals, client=make_client(handler), timeout=5, page_hops=PageHops(total=0),
                     guesses=[[("greenhouse", "alphaguess")], [("lever", "betaguess")]])
    assert any("alphaguess" in u and "greenhouse" in u for u in seen)
    assert any("betaguess" in u and "lever" in u for u in seen)
    assert not any("alphaguess" in u and "lever" in u for u in seen)


@pytest.mark.parametrize("workers", [1, 8])
def test_proposals_naming_a_careers_page_get_page_hops_first(monkeypatch, workers):
    # Campaign ab-fin5: domain-only proposals ahead of Spacelift's careers_url spent the call's page budget.
    granted: dict[str, bool] = {}

    def fake(p, *, page_hops, **_kwargs):
        granted[p.company] = page_hops.take(p.domain)
        return VerifyResult(p, "unresolved", None, 0, "no_board_found" if granted[p.company] else "page_budget_exhausted")

    monkeypatch.setattr(verify_batch, "verify_proposal", fake)
    proposals = [Proposal(f"Co {i}", domain=f"co{i}.example") for i in range(10)]
    proposals.append(Proposal("Named", domain="named.example", careers_url="https://careers.named.example/jobs/1"))
    results = verify_proposals(proposals, client=None, timeout=5, page_hops=PageHops(total=3, per_host=2),
                               workers=workers)
    assert [r.proposal.company for r in results] == [p.company for p in proposals]  # results keep input order
    assert granted["Named"] is True and results[-1].reason == "no_board_found"
    assert [name for name, ok in granted.items() if ok and name != "Named"] == ["Co 0", "Co 1"]


# --- per-run guess shares (A/B session ab-fin5, run x3) -----------------------------------------------------------

def _budget_client(handler, spent: dict[str, int], *, cap: int = 400) -> HttpClient:
    from ultron.infra.vendor_budget import VendorBudget
    from ultron.stages.http_factory import vendor_for_host

    budget = VendorBudget(max_requests=cap, state={"requests": spent})
    return HttpClient(max_requests=5000, max_requests_per_host=5000, min_interval_per_host=0.0,
                      transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                      sleep=lambda s: None, vendor_of=vendor_for_host, vendor_budget=budget)


def test_guess_shares_leave_discover_and_fetch_their_part_of_each_vendor_cap():
    from ultron.seeds.guess_deferral import GUESS_VENDOR_SHARE, LOW_YIELD_GUESS_SHARE, guess_share, has_guess_room

    assert guess_share("greenhouse") == GUESS_VENDOR_SHARE
    assert guess_share("jobvite") == LOW_YIELD_GUESS_SHARE < GUESS_VENDOR_SHARE
    assert guess_share("jobvite", frozenset({"jobvite"})) == GUESS_VENDOR_SHARE
    client = _budget_client(lambda request: httpx.Response(404), {"greenhouse": 119, "lever": 120})
    assert has_guess_room(client, "greenhouse", GUESS_VENDOR_SHARE)
    assert not has_guess_room(client, "lever", GUESS_VENDOR_SHARE)
    assert has_guess_room(make_client(lambda request: httpx.Response(404)), "lever", 0.0)  # no vendor cap


def test_a_spent_guess_share_skips_that_vendors_guesses_but_not_a_named_board():
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.host)
        if request.url.host == "boards-api.greenhouse.io" and request.url.path == "/v1/boards/zeta/jobs":
            return httpx.Response(200, json=gh_jobs("zeta"))
        return httpx.Response(404)

    # Greenhouse is past its guess share; Jobvite past the low-yield share; Lever still has room.
    spent = {"greenhouse": 130, "jobvite": 70, "lever": 10}
    res = verify_proposal(Proposal("Zeta Analytics Labs"), client=_budget_client(handler, spent), timeout=5)
    assert res.status == "unresolved" and res.reason == "vendor_budget_exhausted"  # not really checked
    assert not any("greenhouse" in host or "jobvite" in host for host in seen)
    assert any("lever" in host for host in seen)
    # A board the proposal names is no guess: it is still verified.
    named = verify_proposal(Proposal("Zeta", ats="greenhouse", board="zeta"), client=_budget_client(handler, spent),
                            timeout=5)
    assert named.status == "verified" and named.seed.seed_id == "greenhouse:zeta"


def test_a_name_a_posting_gave_keeps_its_guesses_past_the_guess_share():
    """Feed hints and aggregator leads come after the agent's seed rounds: the guess share must not cut them first."""
    seen: list[str] = []
    client = _budget_client(_rootstock_handler(seen), {"greenhouse": 130})
    res = verify_proposal(Proposal("RootstockLabs", title="Financial Controller Lead"), client=client, timeout=5)
    assert res.candidate is not None and res.candidate["board"] == "rootstocklabsltd"


def test_a_name_only_proposal_whose_guesses_were_all_skipped_reports_the_vendor_budget():
    spent = dict.fromkeys(("greenhouse", "lever", "ashby", "recruitee", "teamtailor", "pinpoint"), 200)
    spent.update(dict.fromkeys(LOW_YIELD_VENDORS, 200))
    seen: list[str] = []
    client = _budget_client(lambda request: seen.append(str(request.url)) or httpx.Response(404), spent)
    res = verify_proposal(Proposal("Zeta Analytics Labs"), client=client, timeout=5)
    assert seen == [] and res.reason == "vendor_budget_exhausted"


# --- legal-suffix slugs for title-hinted names (A/B session ab-fin5) ------------------------------------------------

def _rootstock_handler(seen: list[str]):
    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "boards-api.eu.greenhouse.io" and request.url.path == "/v1/boards/rootstocklabsltd/jobs":
            return httpx.Response(200, json={"jobs": [{
                "id": 7, "title": "Financial Controller Lead", "location": {"name": "Remote - Europe"},
                "absolute_url": "https://job-boards.eu.greenhouse.io/rootstocklabsltd/jobs/7"}]})
        return httpx.Response(404)
    return handler


def test_a_hinted_name_finds_its_board_under_a_legal_suffix_slug_on_the_eu_host():
    """RootstockLabs' board is Greenhouse EU ``rootstocklabsltd``; the name carries no legal form."""
    seen: list[str] = []
    p = Proposal("RootstockLabs", title="Financial Controller - Lead")  # the aggregator hit's punctuation
    res = verify_proposal(p, client=make_client(_rootstock_handler(seen)), timeout=5)
    assert res.candidate is not None and (res.candidate["ats"], res.candidate["board"]) == (
        "greenhouse", "rootstocklabsltd")
    assert res.seed is not None and res.seed.source_type == "feed_hint"  # it lists the hinted posting
    suffixed = [url for url in seen if "rootstocklabsinc" in url or "rootstocklabsltd" in url]
    assert len(suffixed) <= 14  # one joined slug per suffix on the main vendors (Greenhouse asks two hosts)


def test_legal_suffix_slugs_need_a_title_hint_and_a_name_without_a_legal_form():
    for p in (Proposal("RootstockLabs"), Proposal("RootstockLabs Ltd", title="Financial Controller Lead")):
        seen: list[str] = []
        verify_proposal(p, client=make_client(_rootstock_handler(seen)), timeout=5)
        assert not any("rootstocklabsinc" in url for url in seen)
        assert p.company.endswith("Ltd") or not any("rootstocklabsltd" in url for url in seen)


def test_lists_title_ignores_punctuation_between_words():
    from types import SimpleNamespace

    from ultron.seeds.ownership import lists_title

    jobs = [SimpleNamespace(title="Financial Controller Lead")]
    assert lists_title(jobs, "Financial Controller - Lead") and lists_title(jobs, "financial  controller lead")
    assert not lists_title(jobs, "Financial Controller") and not lists_title(jobs, " - ")


def test_domain_only_proposals_past_the_call_cap_guess_only_their_domain_slug(monkeypatch):
    # A/B session ab-mat1: 25 domain-only proposals spent about 830 vendor requests on slug guesses.
    from ultron.seeds.guesses import domain_slug_guesses
    from ultron.seeds.verify_batch import DOMAIN_ONLY_FULL_GUESSES, capped_guesses

    domain_only = [Proposal(f"Acme Number {i}", domain=f"acme{i}.example") for i in range(DOMAIN_ONLY_FULL_GUESSES + 2)]
    named = [Proposal("Named Co", domain="named.example", careers_url="https://named.example/careers"),
             Proposal("Titled Co", domain="titled.example", title="Process Engineer"),
             Proposal("Board Co", domain="board.example", ats="greenhouse", board="boardco")]
    proposals = [*named, *domain_only]
    seen: dict[str, object] = {}

    def fake_verify(p, **kwargs):
        seen[p.company] = kwargs["guesses"]
        return VerifyResult(p, "unresolved", None, 0, "no_board_found")

    monkeypatch.setattr(verify_batch, "verify_proposal", fake_verify)
    verify_proposals(proposals, client=make_client(lambda request: httpx.Response(404)), timeout=5)
    assert all(seen[p.company] is None for p in [*named, *domain_only[:DOMAIN_ONLY_FULL_GUESSES]])
    for p in domain_only[DOMAIN_ONLY_FULL_GUESSES:]:
        assert seen[p.company] == domain_slug_guesses(p.domain)
        assert seen[p.company] and not any(vendor in LOW_YIELD_VENDORS for vendor, _slug in seen[p.company])
    # A caller's own guesses are kept as given, and only proposals without one count toward the cap.
    explicit = [[("lever", "x")]] * len(domain_only)
    assert capped_guesses(domain_only, explicit) == explicit
    assert capped_guesses([], None) == []


# A/B sessions ab-bk2 and ab-sc2: a proposal naming an ATS board that does not exist fell back to its careers page and,
# once the call's page budget was spent, came back as ``page_budget_exhausted``, hiding that the named board failed.
class _SpentPageHops:
    def take(self, host):
        return False


def test_a_missing_named_board_with_no_careers_page_checked_is_board_not_found():
    client = make_client(lambda request: httpx.Response(404))
    named = Proposal("Whirlpool", domain="whirlpoolcorp.com", ats="greenhouse", board="nosuchboard")
    assert verify_proposal(named, client=client, timeout=5, page_hops=_SpentPageHops()).reason == "board_not_found"
    page_only = Proposal("Acme", careers_url="https://acme.example/careers")
    assert verify_proposal(page_only, client=client, timeout=5,
                           page_hops=_SpentPageHops()).reason == "page_budget_exhausted"


def test_proposals_without_a_named_board_get_page_hops_before_named_boards(monkeypatch):
    granted: dict[str, bool] = {}

    def fake(p, *, page_hops, **_kwargs):
        granted[p.company] = page_hops.take(p.company)
        return VerifyResult(p, "unresolved", None, 0, "no_board_found")

    monkeypatch.setattr(verify_batch, "verify_proposal", fake)
    proposals = [Proposal("Named", domain="named.com", ats="greenhouse", board="named"),
                 Proposal("Domain", domain="domain.com"), Proposal("Page", careers_url="https://page.example/jobs")]
    results = verify_proposals(proposals, client=None, timeout=5, page_hops=PageHops(total=2), workers=1)
    assert [r.proposal.company for r in results] == ["Named", "Domain", "Page"]  # results stay in input order
    assert granted == {"Page": True, "Domain": True, "Named": False}


# Codex review, round 3: a 503 or a transport failure never showed the board is missing, so the outcome stays one
# ``seeds/rounds.py`` retries (``UNCHECKED_REASONS``); only a 404/410 or the vendor's not-found answer is definitive.
def _connect_error(request):
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize("handler", [lambda request: httpx.Response(503), _connect_error])
def test_a_named_board_that_failed_transiently_stays_retryable(handler):
    named = Proposal("Whirlpool", domain="whirlpoolcorp.com", ats="greenhouse", board="maybeboard")
    reason = verify_proposal(named, client=make_client(handler), timeout=5, page_hops=_SpentPageHops()).reason
    assert reason in UNCHECKED_REASONS


def test_a_vendor_not_found_answer_is_board_not_found():
    # An unknown Jobvite tenant redirects to the vendor's support site: no career page markup.
    support = httpx.Response(200, html="<html><title>Job Seeker FAQs and Support</title><body>Help</body></html>")
    named = Proposal("Acme", domain="acme.com", ats="jobvite", board="made-up")
    result = verify_proposal(named, client=make_client(lambda request: support), timeout=5, page_hops=_SpentPageHops())
    assert result.reason == "board_not_found"

