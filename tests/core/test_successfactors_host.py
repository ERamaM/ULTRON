from itertools import pairwise
from types import SimpleNamespace

import dns.name
import dns.resolver
import dns.rrset
import pytest

from ultron.core.ats import successfactors_host as sf


@pytest.mark.parametrize(("value", "expected"), [
    ("JOBS.Example.com.", "jobs.example.com"),
    ("2-careers.example.com", "2-careers.example.com"),
    ("example.com..", None),
    (" jobs.example.com", None),
    ("https://jobs.example.com", None),
    ("jobs.example.com/path", None),
    ("jobs.example.com:443", None),
    ("jobs.example.com@evil.example", None),
    ("jobs..example.com", None),
    ("jobs_.example.com", None),
    ("-jobs.example.com", None),
    ("jobs-.example.com", None),
    ("127.0.0.1", None),
    ("127.000.000.001", None),
    ("[::1]", None),
    ("jobs.exámple.com", None),
    ("jobs.Kexample.com", None),
    (f"{'x' * 64}.example.com", None),
    (".".join(["a" * 63] * 4), None),
])
def test_successfactors_host_accepts_only_bare_ascii_dns_names(value, expected):
    assert sf.successfactors_host(value) == expected


@pytest.mark.parametrize(("chain", "expected"), [
    ({"jobs.example.com": "customer.jobs2web.com."}, True),
    ({"jobs.example.com": "first.example.net.", "first.example.net": "customer.jobs2web.com."}, True),
    ({"jobs.example.com": "jobs2web.com."}, False),
    ({"jobs.example.com": "customer.jobs2web.com.example.net."}, False),
    ({"jobs.example.com": "customerjobs2web.com."}, False),
    ({"jobs.example.com": "customer.jobs2web.com.", "customer.jobs2web.com": "external.example.net."}, False),
    ({"jobs.example.com": "jobs.example.com."}, False),
    ({"jobs.example.com": "second.example.net.", "second.example.net": "jobs.example.com."}, False),
    ({"jobs.example.com": "127.0.0.1"}, False),
    ({}, False),
])
def test_dns_proof_requires_a_chain_ending_strictly_under_jobs2web(monkeypatch, chain, expected):
    monkeypatch.setattr(sf, "resolve_cname", chain.get)
    assert sf.proves_successfactors_host("jobs.example.com") is expected


def test_dns_proof_requires_at_least_one_alias(monkeypatch):
    monkeypatch.setattr(sf, "resolve_cname", lambda _host: None)
    assert not sf.proves_successfactors_host("customer.jobs2web.com")


@pytest.mark.parametrize(("hops", "expected"), [(4, True), (5, False)])
def test_dns_proof_bounds_the_chain(monkeypatch, hops, expected):
    chain = [*(f"alias{i}.example.com" for i in range(hops)), "customer.jobs2web.com"]
    links = dict(pairwise(chain))
    queried = []

    def cname(host):
        queried.append(host)
        return links.get(host)

    monkeypatch.setattr(sf, "resolve_cname", cname)
    assert sf.proves_successfactors_host(chain[0]) is expected
    assert queried == chain[:5]


def test_dns_proof_rejects_resolution_failures_and_invalid_input(monkeypatch):
    queried = []

    def cname(host):
        queried.append(host)
        raise dns.resolver.NXDOMAIN

    monkeypatch.setattr(sf, "resolve_cname", cname)
    assert not sf.proves_successfactors_host("jobs2web.com:443")
    assert not sf.proves_successfactors_host("jobs.example.com")
    assert queried == ["jobs.example.com"]


@pytest.mark.parametrize(("owner", "target", "expected"), [
    ("jobs.example.com.", "customer.jobs2web.com.", "customer.jobs2web.com."),
    ("jobs.example.com.", None, None),
    ("other.example.com.", "customer.jobs2web.com.", ValueError),
])
def test_resolve_cname_queries_absolute_name_without_search(monkeypatch, owner, target, expected):
    rrset = dns.rrset.from_text(owner, 60, "IN", "CNAME", target) if target else None

    def fake_resolve(name, record_type, **kwargs):
        assert name == dns.name.from_text("jobs.example.com.")
        assert name.is_absolute()
        assert record_type == "CNAME"
        assert kwargs["search"] is False
        assert kwargs["raise_on_no_answer"] is False
        assert 0 < kwargs["lifetime"] < 5
        return SimpleNamespace(canonical_name=name, rrset=rrset)

    monkeypatch.setattr(sf.dns.resolver, "resolve", fake_resolve)
    if expected is ValueError:
        with pytest.raises(ValueError, match="unexpected CNAME answer"):
            sf.resolve_cname("jobs.example.com")
    else:
        assert sf.resolve_cname("jobs.example.com") == expected


def test_resolve_cname_rejects_multiple_targets(monkeypatch):
    class MultipleAnswers(list):
        name = dns.name.from_text("jobs.example.com.")

    rrset = MultipleAnswers(["customer.jobs2web.com.", "other.jobs2web.com."])
    monkeypatch.setattr(
        sf.dns.resolver, "resolve", lambda name, *_args, **_kwargs: SimpleNamespace(canonical_name=name, rrset=rrset),
    )
    with pytest.raises(ValueError, match="unexpected CNAME answer"):
        sf.resolve_cname("jobs.example.com")


def test_resolve_cname_rejects_indirect_dns_alias_without_cname_rrset(monkeypatch):
    answer = SimpleNamespace(canonical_name=dns.name.from_text("other.example.com."), rrset=None)
    monkeypatch.setattr(sf.dns.resolver, "resolve", lambda *_args, **_kwargs: answer)
    with pytest.raises(ValueError, match="unexpected CNAME answer"):
        sf.resolve_cname("jobs.example.com")


# Session ab-mat1 (Windows): dnspython read nameservers of idle network adapters first, which refused or timed out
# within the 2 s lifetime, so no SAP career site could ever be proved and a proposed SAP board became
# ``no_board_found``. When no nameserver answers, the system resolver's alias chain is the proof.
@pytest.mark.parametrize("failure", [dns.resolver.LifetimeTimeout(timeout=2.0, errors={}), dns.resolver.NoNameservers()])
@pytest.mark.parametrize(("system", "expected"), [
    (("customer.jobs2web.com", ["jobs.example.com"], ["192.0.2.1"]), True),
    (("edge.jobs2web.com", ["jobs.example.com", "customer.jobs2web.com"], ["192.0.2.1"]), True),
    (("jobs.example.com", [], ["192.0.2.1"]), False),
    (("customer.jobs2web.com.example.net", ["jobs.example.com"], ["192.0.2.1"]), False),
    (("jobs2web.com", ["jobs.example.com"], ["192.0.2.1"]), False),
    (OSError("no address"), False),
])
def test_dns_proof_falls_back_to_the_system_resolver_when_no_nameserver_answers(monkeypatch, failure, system, expected):
    def cname(_host):
        raise failure

    def system_lookup(host):
        assert host == "jobs.example.com"
        if isinstance(system, Exception):
            raise system
        return system

    monkeypatch.setattr(sf, "resolve_cname", cname)
    monkeypatch.setattr(sf.socket, "gethostbyname_ex", system_lookup)
    assert sf.proves_successfactors_host("jobs.example.com") is expected


def test_dns_proof_does_not_fall_back_on_a_dns_answer(monkeypatch):
    # NXDOMAIN or a malformed answer is the DNS's own answer: the system resolver is not asked.
    monkeypatch.setattr(sf, "resolve_cname", lambda _host: (_ for _ in ()).throw(dns.resolver.NXDOMAIN()))
    monkeypatch.setattr(sf.socket, "gethostbyname_ex", lambda _host: pytest.fail("system resolver asked"))
    assert not sf.proves_successfactors_host("jobs.example.com")


def test_the_system_resolver_fallback_gives_up_at_its_deadline(monkeypatch):
    import threading

    release = threading.Event()

    def stuck_lookup(_host):
        release.wait(5)
        return ("careers.example.com.jobs2web.com", [], [])

    monkeypatch.setattr(sf.socket, "gethostbyname_ex", stuck_lookup)
    try:
        assert sf._bounded_canonical_name("careers.example.com", timeout=0.05) is None
    finally:
        release.set()
