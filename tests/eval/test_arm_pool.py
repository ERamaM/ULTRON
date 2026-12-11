"""Arm comparison pooling: clusters, stable job ids, blind labels and the spot check."""

from __future__ import annotations

import arm_pool as ap
import pytest
import yaml
from arm_pool_identity import board_requisition


def _row(n, company="Acme", title=None, location="Remote EU", url=None):
    return {"title": title or f"ML Engineer {n}", "company": company,
            "apply_url": url or f"https://jobs.example.test/{n}", "location": location}


def _state(arms, top_n=10, job_ids=None):
    return {"top_n": top_n, "arms": {arm: {rep: {"rows": rows} for rep, rows in reps.items()}
                                     for arm, reps in arms.items()}, "job_ids": job_ids or {}}


def test_alias_merges_same_posting_on_two_urls():
    alias = _row(9, title="ML Engineer 1", url="https://careers.example.test/x/1")
    pooled = ap.assign_ids(_state({"baseline": {"1": [_row(1)]}, "ultron": {"1": [alias]}}))
    assert len(pooled["jobs"]) == 1
    assert len(next(iter(pooled["jobs"].values()))["variants"]) == 2


@pytest.mark.parametrize("other", [
    _row(2, title="ML Engineer 1", location="New York"),  # same title, another country
    _row(2, title="ML Engineer 1", company="Not found"),  # placeholder company
    _row(2, title="(Remote)", company="Acme"),  # nothing left after normalizing
    _row(2, title="ML Engineer 1", location=""),  # no location to compare
    _row(2, title="ML Engineer 1", company="company_not_found"),  # ULTRON's missing-company sentinel
    _row(2, title="title_not_found"),  # ULTRON's missing-title sentinel
])
def test_distinct_requisitions_stay_apart(other):
    first = {**_row(1), "title": other["title"], "company": other["company"]}
    if other["title"] == "ML Engineer 1" and other["company"] == "Acme":
        first = _row(1)  # differs from ``other`` only by location
    pooled = ap.assign_ids(_state({"baseline": {"1": [first, other]}}))
    assert len(pooled["jobs"]) == 2


def test_bridge_row_joins_clusters_transitively():
    a = _row(1)
    b = _row(2, title="ML Engineer 3", url="https://other.example.test/b")
    bridge = {**_row(3), "apply_url": a["apply_url"]}  # URL of a, title of b
    pooled = ap.assign_ids(_state({"baseline": {"1": [a, b]}, "ultron": {"1": [bridge]}}))
    assert len(pooled["jobs"]) == 1


def _lever(req, *, title="Mechanical Design Engineer", host="jobs.lever.co", query=""):
    return _row(1, company="Acme", title=title, location="Paris",
                url=f"https://{host}/acme/{req}{query}")


_LEVER_A = "12345678-9abc-4def-b012-001122334455"
_LEVER_B = "02345678-9abc-4def-b012-001122334455"


def test_distinct_ats_requisitions_reopen_the_old_shared_label():
    first = _lever(_LEVER_A)
    tracking_alias = _lever(_LEVER_A, host="jobs.eu.lever.co", query="?lever-source=direct")
    second = _lever(_LEVER_B)
    prior_id = "job:previously-pooled"
    state = _state({"baseline": {"1": [first]}, "ultron": {"1": [tracking_alias, second]}},
                   job_ids={f"id:lever:acme:{req}": prior_id for req in (_LEVER_A, _LEVER_B)})
    pooled = ap.assign_ids(state)

    first_id = pooled["rows"]["baseline", "1", 0]
    second_id = pooled["rows"]["ultron", "1", 1]
    assert first_id == pooled["rows"]["ultron", "1", 0]
    assert first_id != second_id
    assert {first_id, second_id} == set(pooled["relabel"][0])
    existing = {prior_id: {"relevant": True, "open": True, "eligible": True, "role_fit": True}}
    relabel, archive = ap.reconcile_labels(pooled, existing, {})
    assert relabel == pooled["relabel"]
    assert existing == {}
    assert archive[prior_id][0]["relevant"] is True


def test_unknown_title_alias_cannot_bridge_distinct_ats_requisitions():
    first = _lever(_LEVER_A)
    second = _lever(_LEVER_B, title="Design Engineer")
    unknown = _row(1, company="Acme", title=first["title"], location="Paris")
    alternate_title = {**unknown, "title": second["title"]}
    safe_unknown = _row(9)
    safe_alias = {**safe_unknown, "apply_url": "https://careers.example.test/9"}
    pooled = ap.assign_ids(_state({
        "baseline": {"1": [first, unknown, safe_unknown]},
        "ultron": {"1": [second, alternate_title, safe_alias]},
    }))
    by_rep = pooled["rows"]

    assert len({by_rep["baseline", "1", 0], by_rep["baseline", "1", 1], by_rep["ultron", "1", 0]}) == 3
    assert by_rep["baseline", "1", 1] == by_rep["ultron", "1", 1]
    assert by_rep["baseline", "1", 2] == by_rep["ultron", "1", 2]


def test_title_alias_can_join_boards_without_a_requisition_conflict():
    first = _lever(_LEVER_A)
    other_board = {**_lever(_LEVER_B), "apply_url": f"https://jobs.lever.co/acme-international/{_LEVER_B}"}
    same_title_url = {**first, "apply_url": "https://careers.acme.example/jobs/position"}
    pooled = ap.assign_ids(_state({"baseline": {"1": [first, other_board]}, "ultron": {"1": [same_title_url]}}))

    assert len(pooled["jobs"]) == 1


def test_unambiguous_ats_identity_keeps_a_fuzzy_copy_and_a_canonical_alias():
    first = _lever(_LEVER_A)
    tracking_alias = _lever(_LEVER_A, host="jobs.eu.lever.co", query="?lever-source=direct")
    fuzzy_copy = {**first, "apply_url": "https://careers.acme.example/jobs/position"}
    pooled = ap.assign_ids(_state({"baseline": {"1": [first]}, "ultron": {"1": [tracking_alias, fuzzy_copy]}}))

    assert len(pooled["jobs"]) == 1
    assert len(next(iter(pooled["jobs"].values()))["variants"]) == 3
    assert pooled["relabel"] == []


@pytest.mark.parametrize("url", [
    "https://fictional.wd1.myworkdayjobs.com/en-US/Careers?jobid=R12345",
    "https://fictional.wd1.myworkdayjobs.com/en-US/Archive_R12345/search",
    "https://fictional.wd1.myworkdayjobs.com/en-US/Archive_R12345/job/details",
    "https://fictional.jobs.personio.de/?id=12345678",
    "https://fictional.jobs.personio.de/job/devops-specialist",
    "https://fictional.recruitee.com/o/devops-specialist",
    "https://careers.fictional.example.com/opening?ashby_jid=12345678-9abc-4def-b012-001122334455",
    "https://boards.greenhouse.io/acme/jobsearch?jobid=123",
    "https://boards.greenhouse.io:80/acme/jobs/123",
    "https://jobs.lever.co:80/acme/12345678-9abc-4def-b012-001122334455",
])
def test_board_requisition_requires_an_explicit_stable_id(url):
    assert board_requisition(url) is None


def test_workday_requisition_keeps_its_site_and_a_distinct_repost_suffix():
    url = "https://fictional.wd1.myworkdayjobs.com"
    base = board_requisition(f"{url}/en-US/Careers/job/Paris/Test_R12345")
    localized = board_requisition(f"{url}/fr-FR/Careers/job/Paris/Test_R12345?source=direct")
    details = board_requisition(f"{url}/en-US/Careers/details/Test_R12345")
    repost = board_requisition(f"{url}/en-US/Careers/job/Paris/Test_R12345-2")
    other_site = board_requisition(f"{url}/en-US/OtherCareers/job/Paris/Test_R12345-2")
    assert base is not None and repost is not None and other_site is not None
    assert base == localized == details
    assert base.board == repost.board and base.identity != repost.identity
    assert repost.board != other_site.board and repost.identity == other_site.identity


def test_greenhouse_requisition_uses_posting_region_and_supports_official_embed():
    us = board_requisition("https://job-boards.greenhouse.io/fictional/jobs/45678001")
    eu = board_requisition("https://job-boards.eu.greenhouse.io/fictional/jobs/45678001")
    embed = board_requisition("https://boards.greenhouse.io/embed/job_app?for=fictional&token=45678001")
    assert us is not None and eu is not None
    assert us == embed and us.board != eu.board and us.identity == eu.identity


def test_ids_are_stable_whatever_the_ingestion_order():
    state = _state({"ultron": {"1": [_row(1, url="https://u.example.test/1")]}})
    first = ap.assign_ids(state)
    job = next(iter(first["jobs"]))
    state["arms"]["baseline"] = {"1": {"rows": [_row(1)]}}  # alias of the same job, sorts first
    second = ap.assign_ids(state)
    assert list(second["jobs"]) == [job] and second["relabel"] == []


def test_merged_ids_are_reported():
    state = _state({"baseline": {"1": [_row(1)]}, "ultron": {"1": [_row(2)]}})
    ap.assign_ids(state)
    state["arms"]["ultron"]["2"] = {"rows": [{**_row(1), "apply_url": _row(2)["apply_url"]}]}
    assert len(ap.assign_ids(state)["relabel"]) == 1


def test_split_cluster_gets_distinct_ids_and_relabel():
    state = _state({"baseline": {"1": [_row(1)]}, "ultron": {"1": [_row(2)]}})
    state["arms"]["ultron"]["2"] = {"rows": [{**_row(1), "apply_url": _row(2)["apply_url"]}]}  # bridge
    merged = ap.assign_ids(state)
    assert len(merged["jobs"]) == 1
    del state["arms"]["ultron"]["2"]  # the bridge repetition is discarded
    split = ap.assign_ids(state)
    assert len(split["jobs"]) == 2 and len(set(split["rows"].values())) == 2
    assert split["relabel"] and set(split["relabel"][0]) == set(split["jobs"])


def test_unused_id_skips_taken_ids():
    taken = {ap._job_id("id:a")}
    assert ap._unused_id(["id:a"], taken) not in taken


def _hosted(n=123, board="acme", host="boards.greenhouse.io", **fields):
    return _row(1, url=f"https://{host}/{board}/jobs/{n}", **fields)


def _embedded(n=123, host="careers.acme.example", **fields):
    return _row(1, url=f"https://{host}/careers/position?gh_jid={n}", **fields)


def test_greenhouse_copy_joins_with_company_and_title_even_if_locations_differ():
    hosted = _hosted(location="Spain; France")
    embedded = _embedded(location="Remote from France", company="Acme Inc.")
    result = ap.assign_ids(_state({"baseline": {"1": [embedded]}, "ultron": {"1": [hosted]}}))

    assert len(result["jobs"]) == 1
    assert {row["apply_url"] for row in next(iter(result["jobs"].values()))["variants"]} == {
        hosted["apply_url"], embedded["apply_url"],
    }


@pytest.mark.parametrize("other", [
    _embedded(host="careers.another.example"),
    _embedded(company="Acme Holdings"),
    _embedded(company="unknown"),
    _embedded(title="title_not_found"),
    _embedded(title="Other role"),
    _embedded(n="123&gh_jid=456"),
    _embedded(n=456),
    _hosted(n=456),
    _hosted(board="another"),
    _hosted(host="boards.eu.greenhouse.io"),
])
def test_greenhouse_requisitions_stay_distinct_without_corroboration(other):
    result = ap.assign_ids(_state({"baseline": {"1": [other]}, "ultron": {"1": [_hosted()]}}))

    assert len(result["jobs"]) == 2


@pytest.mark.parametrize("ambiguous", [
    _hosted(board="another"),
    _hosted(host="boards.eu.greenhouse.io"),
    _embedded(host="jobs.acme.test"),
    _embedded(company="Other"),
    _hosted(title="A different role"),
])
def test_greenhouse_copy_does_not_make_an_ambiguous_chain(ambiguous):
    hosted, embedded = _hosted(), _embedded()
    result = ap.assign_ids(_state({"baseline": {"1": [embedded, ambiguous]}, "ultron": {"1": [hosted]}}))

    assert result["rows"]["baseline", "1", 0] != result["rows"]["ultron", "1", 0]


def test_greenhouse_copy_keeps_role_words_that_the_fuzzy_alias_ignores():
    hosted = _hosted(title="Sensing Engineer")
    embedded = _embedded(title="Remote Sensing Engineer")

    result = ap.assign_ids(_state({"baseline": {"1": [embedded]}, "ultron": {"1": [hosted]}}))

    assert len(result["jobs"]) == 2


def test_two_embedded_requisitions_with_the_same_title_and_location_stay_separate():
    first = _embedded(123)
    second = _embedded(456)

    result = ap.assign_ids(_state({"baseline": {"1": [first, second]}}))

    assert len(result["jobs"]) == 2


def test_greenhouse_canonical_matches_for_official_aliases_in_one_region():
    result = ap.assign_ids(_state({"baseline": {"1": [_hosted(host="job-boards.greenhouse.io")]},
                                  "ultron": {"1": [_hosted()]}}))

    assert len(result["jobs"]) == 1


@pytest.mark.parametrize(("path", "joins"), [
    ("/embed/job_app?for=acme&token=123", True),
    ("/embed/job_app?for=acme&token=123&token=456", False),
    ("/acme/jobsearch?jobid=123", False),
])
def test_greenhouse_copy_needs_an_explicit_hosted_requisition(path, joins):
    hosted = _row(1, url=f"https://boards.greenhouse.io{path}")
    result = ap.assign_ids(_state({"baseline": {"1": [_embedded()]}, "ultron": {"1": [hosted]}}))

    assert len(result["jobs"]) == (1 if joins else 2)


def test_only_top_n_rows_are_pooled():
    pooled = ap.assign_ids(_state({"ultron": {"1": [_row(1), _row(2), _row(3)]}}, top_n=2))
    assert len(pooled["jobs"]) == 2 and ("ultron", "1", 2) not in pooled["rows"]


def _labels_text(jobs, session="s1"):
    return yaml.safe_dump({"session": session, "jobs": jobs})


def test_parse_labels_accepts_pending_and_reads_it_as_unknown():
    labels = ap.parse_labels(_labels_text([{"id": "j1", "relevant": True, "open": True}]), "s1")
    assert labels["j1"]["eligible"] == ap.PENDING
    assert ap.scoring_labels(labels)["j1"] == {"relevant": True, "open": True, "eligible": None, "role_fit": None}
    assert ap.pending_jobs(labels, {"j1": {}, "j2": {}}) == ["j1", "j2"]


@pytest.mark.parametrize("text, message", [
    ("jobs: [\n", "invalid YAML at line"),
    ("jobs: 3\nsession: s1\n", "'jobs' list"),
    (_labels_text([{"id": "j1"}], session="other"), "belongs to session"),
    (_labels_text([{"relevant": True}]), "needs an id"),
    (_labels_text([{"id": "j1"}, {"id": "j1"}]), "listed twice"),
    (_labels_text([{"id": "j1", "relevant": 1}]), "true, false, null or pending"),
    (_labels_text([{"id": "j1", "relevant": True, "open": False}]), "relevant is true"),
])
def test_parse_labels_rejects_bad_files(text, message):
    with pytest.raises(ap.LabelError, match=message):
        ap.parse_labels(text, "s1")


def test_yaml_error_does_not_echo_the_file():
    with pytest.raises(ap.LabelError) as excinfo:
        ap.parse_labels("jobs: [\nSECRET-SENTINEL: {", "s1")
    assert "SECRET" not in str(excinfo.value)


def test_labels_yaml_is_blind_and_keeps_known_labels():
    jobs = {"j1": {"title": "T", "company": "C", "variants": []}, "j2": {"title": "U", "company": "C", "variants": []}}
    text = ap.labels_yaml("s1", jobs, {"j1": {"relevant": False, "open": True, "eligible": True, "role_fit": True}})
    parsed = ap.parse_labels(text, "s1")
    assert parsed["j1"]["relevant"] is False and parsed["j2"]["relevant"] == ap.PENDING
    assert "ultron" not in text and "baseline" not in text


def test_spotcheck_sample_and_agreement():
    jobs = {f"j{i}": {"title": "T", "company": "C", "variants": []} for i in range(5)}
    sample = ap.parse_labels(ap.spotcheck_yaml("s1", jobs, 3), "s1", fields=("relevant",))
    assert len(sample) == 3 and ap.spotcheck_yaml("s1", jobs, 3) == ap.spotcheck_yaml("s1", jobs, 3)
    labels = {"j0": {"relevant": True}, "j1": {"relevant": False}, "j2": {"relevant": None}}
    spot = {"j0": {"relevant": True}, "j1": {"relevant": True}, "j2": {"relevant": True}, "j3": {"relevant": "pending"}}
    result = ap.agreement(labels, spot, 0.15)
    assert result == {"compared": 2, "pending": 1, "disagreements": ["j1"], "disagreement_rate": 0.5, "relabel": True}
    assert ap.agreement({}, {}, 0.15)["disagreement_rate"] is None
