"""Wrong-tenant protection: a guessed slug verifies only when the board provably belongs to the company."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.infra.net import HttpClient
from ultron.profiles import store as profiles
from ultron.seeds import Proposal, load_inventory, verify_proposal
from ultron.stages import http_factory
from ultron.storage import runs


def make_client(handler):
    return HttpClient(max_requests=300, max_requests_per_host=300, min_interval_per_host=0.0,
                      transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                      sleep=lambda s: None)


def gh_jobs(board: str, company_name: str | None = None) -> dict:
    job = {"id": 1, "title": "Engineer", "absolute_url": f"https://boards.greenhouse.io/{board}/jobs/1",
           "location": {"name": "Madrid"}}
    if company_name is not None:
        job["company_name"] = company_name
    return {"jobs": [job]}


def lever_jobs(board: str) -> list:
    return [{"id": "a1", "text": "Engineer", "hostedUrl": f"https://jobs.lever.co/{board}/a1",
             "categories": {"location": "Madrid"}}]


def handler_for(boards: dict[tuple[str, str], object]):
    """``boards``: (vendor, slug) -> JSON payload served for that board; everything else is a 404."""

    def handler(request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        for (vendor, slug), payload in boards.items():
            if vendor == "greenhouse" and host == "boards-api.greenhouse.io" and path == f"/v1/boards/{slug}/jobs":
                return httpx.Response(200, json=payload)
            if vendor == "lever" and host == "api.lever.co" and path == f"/v0/postings/{slug}":
                return httpx.Response(200, json=payload)
        return httpx.Response(404)

    return handler


def test_one_word_name_without_domain_is_ownership_unknown():
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme")}))
    res = verify_proposal(Proposal("Acme"), client=client, timeout=5)
    assert (res.status, res.reason) == ("unresolved", "ownership_unknown")
    assert res.candidate == {"ats": "greenhouse", "board": "acme", "postings": 1}
    # The board still becomes a seed (its postings are real), tagged and ranked last in its group.
    assert (res.seed.company, res.seed.board_identifier, res.seed.tags, res.seed.priority) == (
        "Acme", "acme", ["ownership:unknown"], seeds.UNCONFIRMED_SEED_PRIORITY)
    assert res.seed.source_type == seeds.UNCONFIRMED_SOURCE_TYPE and seeds.stored_seed(res) is res.seed
    assert res.seed.verification["method"] == "unconfirmed"


def test_one_word_name_needs_the_domain_slug_even_when_the_vendor_name_matches():
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme", "Acme")}))
    assert verify_proposal(Proposal("Acme"), client=client, timeout=5).reason == "ownership_unknown"


def test_legal_suffix_does_not_make_a_name_multi_word():
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme", "Acme")}))
    assert verify_proposal(Proposal("Acme GmbH"), client=client, timeout=5).reason == "ownership_unknown"


@pytest.mark.parametrize("domain", ["acme.com", "https://careers.acme.com/", "acme.co.uk"])
def test_domain_derived_slug_stays_unconfirmed(domain):
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme")}))
    res = verify_proposal(Proposal("Acme", domain=domain), client=client, timeout=5)
    assert res.status == "unresolved" and (res.seed.ats, res.seed.board_identifier) == ("greenhouse", "acme")
    assert seeds.is_unconfirmed(res.seed)


def test_short_name_with_a_domain_probes_the_domain_slug_on_every_vendor_first():
    seen: list[str] = []
    boards = {("greenhouse", "acme"): gh_jobs("acme"), ("lever", "acmeinsurance"): lever_jobs("acmeinsurance")}

    def recording(request):
        seen.append(str(request.url))
        return handler_for(boards)(request)

    res = verify_proposal(Proposal("Acme", domain="acmeinsurance.com"), client=make_client(recording), timeout=5)
    assert res.status == "unresolved" and res.seed.board_identifier == "acmeinsurance"
    first_name_guess = next(i for i, url in enumerate(seen) if "/boards/acme/" in url)
    assert any("acmeinsurance" in url for url in seen[:first_name_guess])

    seen.clear()
    del boards[("lever", "acmeinsurance")]
    res = verify_proposal(Proposal("Acme", domain="acmeinsurance.com"), client=make_client(recording), timeout=5)
    assert res.reason == "ownership_unknown" and res.candidate["board"] == "acme"
    first_name_guess = next(i for i, url in enumerate(seen) if "/boards/acme/" in url)
    # The domain slug goes to every vendor guessed early (low-yield vendors are guessed last) before any name slug.
    assert sum("acmeinsurance" in url for url in seen[:first_name_guess]) >= 13
    # The first answer to a short name ends guessing, so the deferred low-yield guesses are never sent.
    assert not any(host in url for url in seen for host in ("homerun.co", "breezy.hr", "bamboohr.com", "jobvite.com"))


def test_short_name_without_a_domain_stops_at_the_first_board_that_answers():
    seen: list[str] = []
    handler = handler_for({("greenhouse", "acme"): gh_jobs("acme")})

    def recording(request):
        seen.append(request.url.host)
        return handler(request)

    res = verify_proposal(Proposal("Acme"), client=make_client(recording), timeout=5)
    assert res.reason == "ownership_unknown" and seen == ["boards-api.greenhouse.io"]


def test_a_vendor_name_matching_the_company_is_not_proof_of_ownership():
    # Issue #207: the tenant writes the company name, so a matching name leaves the board unconfirmed.
    client = make_client(handler_for({("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Example Labs, Inc.")}))
    res = verify_proposal(Proposal("Example Labs"), client=client, timeout=5)
    assert (res.status, res.reason, res.candidate["board"]) == ("unresolved", "ownership_unknown", "examplelabs")
    assert (res.seed.company, res.seed.tags, res.seed.source_type, res.seed.priority) == (
        "Example Labs", ["ownership:unknown"], seeds.UNCONFIRMED_SOURCE_TYPE, seeds.UNCONFIRMED_SEED_PRIORITY)


def test_diacritics_and_legal_forms_are_normalized_in_the_vendor_name():
    client = make_client(handler_for({("greenhouse", "nanalabs"): gh_jobs("nanalabs", "NANA LABS S.L.")}))
    assert verify_proposal(Proposal("Ñaña Labs"), client=client, timeout=5).reason == "ownership_unknown"
    assert verify_proposal(Proposal("Ñaña Labs", title="Engineer"), client=client, timeout=5).status == "unresolved"


def test_multi_word_name_with_another_vendor_name_is_wrong_tenant():
    client = make_client(handler_for({("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Example Laboratories")}))
    res = verify_proposal(Proposal("Example Labs"), client=client, timeout=5)
    assert (res.status, res.reason) == ("unresolved", "wrong_tenant")
    assert res.candidate == {"ats": "greenhouse", "board": "examplelabs", "postings": 1}
    # Stored under the company the ATS reports, not attributed to the proposal.
    assert (res.seed.company, res.seed.tags, res.seed.priority, res.seed.source_type) == (
        "Example Laboratories", ["discovered_via:Example Labs"], seeds.UNCONFIRMED_SEED_PRIORITY,
        seeds.OTHER_COMPANY_SOURCE_TYPE)


def test_multi_word_name_without_vendor_metadata_is_ownership_unknown():
    client = make_client(handler_for({("lever", "examplelabs"): lever_jobs("examplelabs")}))
    res = verify_proposal(Proposal("Example Labs"), client=client, timeout=5)
    assert (res.reason, res.candidate["ats"]) == ("ownership_unknown", "lever")


def test_wrong_tenant_hit_does_not_stop_the_search_for_a_better_candidate():
    client = make_client(handler_for({
        ("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Other Company"),
        ("lever", "examplelabs"): lever_jobs("examplelabs"),
    }))
    res = verify_proposal(Proposal("Example Labs", domain="examplelabs.io"), client=client, timeout=5)
    # The unnamed Lever board is a better candidate than the board under another company.
    assert res.status == "unresolved" and res.seed.ats == "lever"
    client = make_client(handler_for({
        ("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Other Company"),
        ("greenhouse", "example-labs"): gh_jobs("example-labs", "Example Labs"),
    }))
    res = verify_proposal(Proposal("Example Labs"), client=client, timeout=5)
    # The search goes on past the other company's board; the one named like the company is kept, unconfirmed.
    assert (res.reason, res.candidate["board"]) == ("ownership_unknown", "example-labs")
    res = verify_proposal(Proposal("Example Labs", title="Engineer"), client=client, timeout=5)
    assert res.status == "unresolved" and res.seed.board_identifier == "example-labs"


def test_ownership_unknown_outranks_wrong_tenant():
    client = make_client(handler_for({
        ("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Other Company"),
        ("lever", "examplelabs"): lever_jobs("examplelabs"),
    }))
    res = verify_proposal(Proposal("Example Labs"), client=client, timeout=5)
    assert res.reason == "ownership_unknown" and res.candidate["ats"] == "lever"


def test_explicit_board_skips_the_ownership_check():
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme", "Somebody Else")}))
    assert verify_proposal(Proposal("Acme", ats="greenhouse", board="acme"), client=client, timeout=5).status == "verified"
    res = verify_proposal(Proposal("Acme", careers_url="https://boards.greenhouse.io/acme"), client=client, timeout=5)
    assert res.status == "verified"


def test_seeds_verify_reports_ownership_counts_and_the_candidate(capsys, tmp_path):
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "fast")
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler_for({
            ("greenhouse", "acme"): gh_jobs("acme"),
            ("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Example Laboratories"),
            ("greenhouse", "zentro"): gh_jobs("zentro"),
        })),
        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
    )
    src = tmp_path / "proposals.jsonl"
    src.write_text("".join(json.dumps(row) + "\n" for row in (
        {"company": "Acme"},
        {"company": "Example Labs"},
        {"company": "Zentro", "ats": "greenhouse", "board": "zentro"},
    )), encoding="utf-8")
    assert main(["seeds", "verify", "--run", run_id, "--from", str(src)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["verified"], out["unresolved"], out["ownership_unknown"], out["wrong_tenant"]) == (1, 2, 1, 1)
    unresolved = {r["company"]: r for r in runs.read_jsonl(runs.run_dir(run_id) / "seeds_unresolved.jsonl")}
    assert unresolved["Acme"]["candidate"] == {"ats": "greenhouse", "board": "acme", "postings": 1}
    assert unresolved["Example Labs"]["reason"] == "wrong_tenant"
    assert unresolved["Acme"]["stored_as"] == {"company": "Acme", "tags": ["ownership:unknown"]}
    assert unresolved["Example Labs"]["stored_as"] == {
        "company": "Example Laboratories", "tags": ["discovered_via:Example Labs"]}
    linked = {s.board_identifier: s for s in load_inventory(profiles.EXAMPLE_SLUG) if profiles.EXAMPLE_SLUG in s.profiles}
    assert set(linked) == {"zentro", "acme", "examplelabs"} and out["new"] == 3
    assert linked["zentro"].source_type == "agent_generated" and linked["zentro"].priority == 100
    assert linked["acme"].priority == linked["examplelabs"].priority == seeds.UNCONFIRMED_SEED_PRIORITY


def test_a_one_word_board_listing_the_hinted_posting_is_unconfirmed():
    # Campaign C21: Hudl's board was stored as ownership unknown and ranked last, though it listed the hint.
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme")}))
    res = verify_proposal(Proposal("Acme", title="  engineer "), client=client, timeout=5)
    assert (res.status, seeds.is_unconfirmed(res.seed)) == ("unresolved", True)


def test_a_hinted_title_the_board_does_not_list_keeps_ownership_unknown():
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme")}))
    res = verify_proposal(Proposal("Acme", title="Staff Data Scientist"), client=client, timeout=5)
    assert res.reason == "ownership_unknown"


def test_a_hinted_title_does_not_override_a_wrong_tenant():
    client = make_client(handler_for({("greenhouse", "acme"): gh_jobs("acme", "Other Corp")}))
    res = verify_proposal(Proposal("Acme", title="Engineer"), client=client, timeout=5)
    assert res.reason == "wrong_tenant"


def test_proposal_from_row_reads_every_field_and_strips_text():
    row = {"company": " Acme ", "title": " ML Engineer ", "domain": "acme.io", "extra": "ignored"}
    assert seeds.proposal_from_row(row) == Proposal("Acme", domain="acme.io", title="ML Engineer")


# Issue #207: a tenant registered at a guessable slug under another employer's name.

def recording_client(boards: dict, pages: dict[str, str] | None = None, seen: list[str] | None = None):
    """Serve ``boards`` like ``handler_for`` plus HTML ``pages`` (url -> HTML), recording every URL in ``seen``."""
    serve_board = handler_for(boards)

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        if pages and str(request.url) in pages:
            return httpx.Response(200, text=pages[str(request.url)], headers={"content-type": "text/html"})
        return serve_board(request)

    return make_client(handler)


def links(*urls: str) -> str:
    return "<html><body>" + "".join(f'<a href="{u}">job</a>' for u in urls) + "</body></html>"


def test_a_spoofing_tenant_stays_unconfirmed_and_stops_the_guesses():
    seen: list[str] = []
    client = recording_client({("greenhouse", "bigcorpholdings"): gh_jobs("bigcorpholdings", "BigCorp Holdings")},
                              seen=seen)
    res = verify_proposal(Proposal("BigCorp Holdings"), client=client, timeout=5)
    assert (res.status, res.reason) == ("unresolved", "ownership_unknown")
    stored = seeds.stored_seed(res)
    assert stored is not None and seeds.is_unconfirmed(stored) and stored.tags == ["ownership:unknown"]
    # The best board a guess can find: no request is spent on the remaining vendors and slugs.
    assert seen == ["https://boards-api.greenhouse.io/v1/boards/bigcorpholdings/jobs?content=false"]


def test_a_spoofing_tenant_naming_another_company_is_never_the_proposals():
    client = recording_client({("greenhouse", "examplelabs"): gh_jobs("examplelabs", "BigCorp Holdings")})
    for proposal in (Proposal("Example Labs"), Proposal("Example Labs", title="Engineer")):
        res = verify_proposal(proposal, client=client, timeout=5)
        assert (res.status, res.reason) == ("unresolved", "wrong_tenant")
        assert (res.seed.company, res.seed.source_type) == ("BigCorp Holdings", seeds.OTHER_COMPANY_SOURCE_TYPE)
        assert seeds.is_unconfirmed(res.seed)


def test_the_employers_own_careers_page_linking_the_board_proves_it():
    boards = {("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Example Labs")}
    pages = {"https://examplelabs.example/careers": links("https://boards.greenhouse.io/examplelabs")}
    res = verify_proposal(Proposal("Example Labs", domain="examplelabs.example"),
                          client=recording_client(boards, pages), timeout=5)
    assert res.status == "verified"
    assert res.seed.source_url == "https://examplelabs.example/careers"
    assert res.seed.verification["method"] == "company_page"
    res = verify_proposal(Proposal("Example Labs", domain="example-labs-group.example"),
                          client=recording_client(boards, {}), timeout=5)
    assert res.reason == "ownership_unknown"
    pages = {"https://example-labs-group.example/careers": links("https://boards.greenhouse.io/examplelabs")}
    res = verify_proposal(Proposal("Example Labs", domain="example-labs-group.example"),
                          client=recording_client(boards, pages), timeout=5)
    assert res.status == "verified" and res.seed.board_identifier == "examplelabs"


def test_feed_hint_with_matching_title_and_name_stays_unconfirmed():
    client = recording_client({("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Example Labs")})
    res = verify_proposal(Proposal("Example Labs", title="Staff Data Scientist"), client=client, timeout=5)
    assert (res.status, res.reason) == ("unresolved", "ownership_unknown")
    res = verify_proposal(Proposal("Example Labs", title="Engineer"), client=client, timeout=5)
    assert res.status == "unresolved" and seeds.is_unconfirmed(res.seed)


def test_an_aggregator_page_link_with_the_tenants_name_stays_unconfirmed():
    url = "https://remotive.com/remote-jobs/dev/engineer-1"
    boards = {("greenhouse", "zentro-careers"): gh_jobs("zentro-careers", "Zentro Labs")}
    pages = {url: links("https://boards.greenhouse.io/zentro-careers")}
    res = verify_proposal(Proposal("Zentro Labs", source_url=url), client=recording_client(boards, pages), timeout=5)
    assert (res.reason, res.candidate["board"]) == ("ownership_unknown", "zentro-careers")
    assert seeds.is_unconfirmed(res.seed)
    res = verify_proposal(Proposal("Zentro Labs", source_url=url, title="Engineer"),
                          client=recording_client(boards, pages), timeout=5)
    assert res.status == "unresolved" and res.seed.board_identifier == "zentro-careers"
    # The page also links a board the vendor reports under another company: never kept.
    boards = {("greenhouse", "othercorp"): gh_jobs("othercorp", "Other Corp")}
    pages = {url: links("https://boards.greenhouse.io/othercorp")}
    res = verify_proposal(Proposal("Zentro Labs", source_url=url, title="Engineer"),
                          client=recording_client(boards, pages), timeout=5)
    assert res.reason == "no_board_found" and res.seed is None


def test_an_explicit_careers_url_on_a_job_site_stays_unconfirmed():
    url = "https://jobsite.example/careers/zentro-123"
    boards = {("greenhouse", "zentro-careers"): gh_jobs("zentro-careers", "Zentro Labs")}
    pages = {url: links("https://boards.greenhouse.io/zentro-careers")}
    res = verify_proposal(Proposal("Zentro Labs", careers_url=url), client=recording_client(boards, pages), timeout=5)
    assert res.status == "unresolved" and res.seed.board_identifier == "zentro-careers"


@pytest.mark.parametrize(("company_name", "title", "expected"), [
    ("Example Labs", "", "name_match"),
    (None, "", "ownership_unknown"),
    ("Other Corp", "Engineer", "wrong_tenant"),
    ("Example Labs", "Engineer", "name_match"),
])
def test_guessed_board_ownership_verdicts(company_name, title, expected):
    jobs = [SimpleNamespace(title="Engineer", raw_payload=gh_jobs("examplelabs", company_name)["jobs"][0])]
    assert seeds.guessed_board_ownership(Proposal("Example Labs", title=title), jobs) == expected


def test_seeds_verify_counts_a_spoofed_name_as_ownership_unknown(capsys, tmp_path):
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "fast")
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler_for({
            ("greenhouse", "bigcorpholdings"): gh_jobs("bigcorpholdings", "BigCorp Holdings"),
        })),
        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
    )
    src = tmp_path / "proposals.jsonl"
    src.write_text(json.dumps({"company": "BigCorp Holdings"}) + "\n", encoding="utf-8")
    assert main(["seeds", "verify", "--run", run_id, "--from", str(src)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["verified"], out["ownership_unknown"]) == (0, 1)
    [stored] = [s for s in load_inventory(profiles.EXAMPLE_SLUG) if s.board_identifier == "bigcorpholdings"]
    assert seeds.is_unconfirmed(stored)


def test_a_tenant_at_the_domain_label_never_preempts_the_name_slug_board():
    # Codex security review of #219: a feed domain such as "lifeat<company>" points at a tenant someone else holds.
    boards = {
        ("greenhouse", "examplelabs"): gh_jobs("examplelabs", "Example Labs"),
        ("greenhouse", "lifeatexamplelabs"): gh_jobs("lifeatexamplelabs", "Other Corp"),
        ("lever", "lifeatexamplelabs"): lever_jobs("lifeatexamplelabs"),
    }
    domain = "lifeatexamplelabs.example"
    res = verify_proposal(Proposal("Example Labs", domain=domain, title="Engineer"),
                          client=recording_client(boards), timeout=5)
    assert res.status == "unresolved" and (res.seed.ats, res.seed.board_identifier) == ("greenhouse", "examplelabs")
    seen: list[str] = []
    res = verify_proposal(Proposal("Example Labs", domain=domain), client=recording_client(boards, seen=seen),
                          timeout=5)
    assert (res.reason, res.candidate["board"]) == ("ownership_unknown", "examplelabs")
    # The guesses stop at the board named like the company; only the employer's careers page is then read.
    assert not any("lifeatexamplelabs" in url for url in seen if "lifeatexamplelabs.example" not in url)
    named_other = boards[("greenhouse", "lifeatexamplelabs")]["jobs"]
    jobs = [SimpleNamespace(title="Engineer", raw_payload=named_other[0])]
    assert seeds.guessed_board_ownership(Proposal("Example Labs", domain=domain), jobs) == "wrong_tenant"


def test_a_short_names_domain_slug_is_probed_past_a_tenant_naming_another_company():
    boards = {("greenhouse", "acme"): gh_jobs("acme", "Other Corp"), ("lever", "acme"): lever_jobs("acme")}
    res = verify_proposal(Proposal("Acme", domain="acme.com"), client=recording_client(boards), timeout=5)
    assert res.status == "unresolved" and (res.seed.ats, res.seed.board_identifier) == ("lever", "acme")


@pytest.mark.parametrize(("method", "source", "expected"), [
    ("guess", "agent_generated", True),
    ("aggregator_page", "agent_generated", True),
    ("company_page", "feed_hint", False),
    ("explicit", "agent_generated", False),
    ("", "agent_generated", True),
    ("", "feed_hint", True),
    ("", "feed_company", True),
    ("", "manual_yaml", False),
])
def test_legacy_inventory_reports_uncorroborated_owners(method, source, expected):
    from ultron.core.models import AtsBoardSeed

    seed = AtsBoardSeed(seed_id="lever:acme", company="Acme", ats="lever", board_identifier="acme",
                        source_type=source, verification={"method": method} if method else {})
    assert seeds.is_unconfirmed(seed) is expected
