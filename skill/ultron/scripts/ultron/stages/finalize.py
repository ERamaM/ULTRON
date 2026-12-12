"""``finalize``: merge verdicts, build final rows, rank, cap, record history and export."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from ultron.core.decision.decision import DecisionFinalizer
from ultron.core.decision.heuristics import HeuristicConfig
from ultron.core.discovery.localized_queries import market_languages
from ultron.core.extractors.notice import current_approval
from ultron.core.final_row import _assemble_final_row, fallback_fit_signals, prepare_geography
from ultron.core.models import DiscardRecord, ExtractedJob, FinalRow, JobEvaluation, RunSummary
from ultron.core.ranker import dedupe_final_rows, rank_final_rows
from ultron.core.ranker.final_rows import list_locations
from ultron.core.remote_requirement import is_remote_required
from ultron.core.reporting.export import write_outputs
from ultron.core.rules.eligibility_evidence import drop_company_presence
from ultron.core.rules.geography import (
    body_states_open_eligibility,
    geo_scope,
    home_match_rank,
    listed_countries,
    names_open_country_list,
    open_region_includes,
    other_country_restriction,
    restricted_countries_label,
)
from ultron.core.rules.hard_filters import is_full_remote_only
from ultron.core.rules.hard_filters_signals import has_remote_work_hint, title_states_remote
from ultron.core.rules.language_requirements import language_note, other_required_languages, valid_spoken_languages
from ultron.core.rules.seniority_levels import (
    is_mid_level_posting,
    shows_early_career_signal,
    targets_junior_level,
    targets_senior_level,
)
from ultron.salary.display import format_salary_disclosure
from ultron.stages.discover import BOARD_REPORT_FILE, SEED_ATTEMPTS_FILE
from ultron.stages.feeds import FEED_PREFIX
from ultron.stages.final_helpers import (
    TOP_N,
    build_next_actions,
    candidate_of,
    discard_record,
    row_identity,
    seed_kept,
    web_query_hits,
)
from ultron.stages.posting_copies import MAX_REQUISITION_COPIES, cap_requisition_copies, requisition_key
from ultron.stages.scout_finalize import finalize_scout
from ultron.storage import run_publication, runs


def _cap_requisition_copies(
    ranked: list[FinalRow], requisition_keys: dict[int, tuple[str, str, str, str]], row_keys: dict[int, str],
    record: Callable[[DiscardRecord, str, str], None],
) -> list[FinalRow]:
    """``ranked`` with at most ``MAX_REQUISITION_COPIES`` rows of one requisition listed per city; the first of each
    group lists the towns of the copies left out, recorded as ``duplicate_role``.

    An on-site job in another town is a job of its own, so each copy may be a row, but an agency listing one text in
    28 towns filled a fifth of a shortlist (A/B session rn1). The cap runs before ``max_roles``: the freed rows go to
    other postings.
    """
    kept, dropped = cap_requisition_copies(ranked, lambda row: requisition_keys.get(id(row)))
    towns: dict[int, list[str]] = {}
    for row, first in dropped:
        towns.setdefault(id(first), []).append(row.location)
        record(DiscardRecord(
            apply_url=row.apply_url, reason="duplicate_role",
            detail=f"requisition copy of {first.apply_url}: more than {MAX_REQUISITION_COPIES} towns",
            title=row.title, company=row.company, location=row.location,
        ), row_keys[id(row)], "dedup")
    for row in kept:
        if id(row) in towns:
            row.location = list_locations([row.location, *towns[id(row)]])
    return kept


def finalize(run_id: str) -> dict:
    """Rank, deduplicate, export reports, and update ledger history for ``run_id`` (saved shortlists too)."""
    runs.require_stage(run_id, "finalize")
    run = runs.load_run(run_id)
    if runs.run_mode(run) == "scout":
        return finalize_scout(run_id, run)
    out_dir = runs.run_dir(run_id)
    criteria = dict((run.get("profile_snapshot") or {}).get("criteria") or {})
    geo = geo_scope(run.get("profile_snapshot") or {})
    max_roles = max(0, int(run["settings"].get("max_roles") or 0))

    entries = [*runs.read_jsonl(out_dir / "kept.jsonl"), *runs.read_jsonl(out_dir / "ambiguous.jsonl")]
    current = {e["identity_key"] for e in entries}
    # Evaluations for identity keys outside the current filter output are stale; ignore them.
    decisions = {
        r["identity_key"]: r for r in runs.read_jsonl(out_dir / "evaluations.jsonl") if r["identity_key"] in current
    }
    agent = {key: JobEvaluation.model_validate(r["evaluation"]) for key, r in decisions.items()}
    candidates = {r["identity_key"]: r.get("candidate") for r in runs.read_jsonl(out_dir / "postings.jsonl")}

    finalizer = DecisionFinalizer(HeuristicConfig(recall_mode_active=False, geo=geo), is_llama_cpp=lambda: False)
    fallback = fallback_fit_signals(criteria)
    # Only a required level excludes postings: with ``seniority.required: false`` the level is a preference.
    seniority = criteria.get("seniority") or {}
    junior_profile = seniority.get("required") is not False and targets_junior_level(seniority.get("preferred_terms") or ())
    # A required senior level: an untitled posting asking only mid-level years ("3-5 years", "4+ years of backend
    # engineering") is not one, whoever kept it (campaign C24: both such rows shown to a senior profile were invalid).
    preferred_levels = tuple(seniority.get("preferred_terms") or ())
    senior_terms = preferred_levels if seniority.get("required") is not False and targets_senior_level(
        preferred_levels) else ()

    # A profile that names no spoken languages leaves open whether its user speaks a language a posting requires,
    # unless it is English or a language of the markets the profile names (``market_languages``). Every such profile
    # is checked (A/B session ab-fin6: a profile with no languages shortlisted "Fluent in French, English" as a keep);
    # a market whose language is not known adds none, so its language is flagged too.
    implied_languages = (frozenset() if valid_spoken_languages(criteria.get("spoken_languages"))
                         else frozenset(market_languages(run.get("profile_snapshot") or {})))

    raw_rows: list[FinalRow] = []
    row_keys: dict[int, str] = {}
    opening_references: dict[int, str] = {}
    requisition_keys: dict[int, tuple[str, str, str, str]] = {}  # id(row) -> its requisition (``requisition_key``)
    remote_rows: set[int] = set()  # id() of rows whose posting is fully remote
    stage_discards: list[dict] = []

    def record(rec: DiscardRecord, key: str, stage: str) -> None:
        discards.append(rec)
        stage_discards.append({**rec.model_dump(mode="json"), "identity_key": key, "stage": stage})

    discards: list[DiscardRecord] = [
        DiscardRecord(**{k: v for k, v in d.items() if k in DiscardRecord.model_fields})
        for d in runs.read_jsonl(out_dir / "discarded.jsonl")
    ]
    for entry in entries:
        key = entry["identity_key"]
        job = ExtractedJob(**entry["job"])
        heuristic = JobEvaluation.model_validate(entry["heuristic"])
        if entry.get("document_review") and not current_approval(
            entry, decisions.get(key, {}).get("document_approval"), today=datetime.now(UTC).date(),
        ):
            choice = agent.get(key)
            reason = "document_not_confirmed"
            if choice and not choice.keep and choice.verdict == "discard":
                reason = choice.discard_reason or "llm_rejected"
            record(discard_record(job, reason), key, "document")
            continue
        if key in agent:
            evaluation = finalizer.finalize(
                agent[key], from_llm=True, heuristic_baseline=heuristic,
                allow_recovery=not (entry.get("role_review") or entry.get("document_review")),
            )
        else:
            evaluation = finalizer.finalize(heuristic, from_llm=False)
        if not (evaluation.keep or evaluation.verdict == "unsure"):
            record(discard_record(job, evaluation.discard_reason or "llm_rejected"), key, "evaluator")
            continue
        if junior_profile and evaluation.verdict == "unsure" and not shows_early_career_signal(
                job.title or "", job.body_text or ""):
            record(discard_record(job, "seniority_too_high", "no early-career signal"), key, "post_eval_level")
            continue
        if senior_terms and is_mid_level_posting(job.title or "", job.body_text or "", senior_terms):
            record(discard_record(job, "seniority_too_low", "asks only mid-level experience"), key, "post_eval_level")
            continue
        geography, geo_risk_note, geo_discard = prepare_geography(job, criteria, geo=geo)
        if geo_discard:
            record(discard_record(job, geo_discard, "post_eval_geo_conflict"), key, "post_eval_geo")
            continue
        # Rows limited to a country outside the profile's home places need a check: "Remote across Germany" is not
        # open to someone in Spain. An agent keep already answered the eligibility question; an unsure row (agent or
        # heuristic) limited that way is dropped, unless the profile takes jobs anywhere in a European region
        # ("Europe") that holds that country, and a heuristic keep becomes unsure. The agent read the whole posting
        # before leaving a row unsure, so for that row only its location fields count: a region the body names
        # (often the company blurb, "teams across Europe") no longer lifts the limit. Campaign C20: 5 of the 8
        # invalid unsure rows were limited this way ("Berlin, Remote in Germany", "Remote, Canada; Remote, Poland").
        # An agent keep is checked the same way, on its location fields, unless they list many countries ("& 13
        # other countries"). For a row the agent kept or left unsure, the limit is also lifted when a body sentence
        # about where the hire may work names a region or a home ("This role can be based remotely within the EU")
        # or leaves the place to the hire ("Fully remote team - choose where you live"), but only for a fully remote
        # job: hiring globally does not make an on-site role doable from home. An unsure row stays unsure.
        # A long country list does not lift an unsure row: the agent saw the list and still doubted it (campaign C24:
        # Anyone AI's ten countries leave out Spain). Campaign C24 had 6 invalid agent keeps limited to one or a few
        # countries outside the profile ("Remote - The Netherlands", "Berlin, Remote in Germany") whose body named
        # Europe only in a company blurb; campaigns C26 and C27 dropped rows whose body said "choose where you live"
        # or "remote-first company operating across Europe, so you can work from wherever you feel most comfortable".
        agent_read = key in agent and evaluation.verdict in {"keep", "unsure"}
        agent_keep = key in agent and evaluation.verdict == "keep"
        remote_job = is_full_remote_only(job.remote_text, job.body_text, job.title)
        # A country explicitly qualifying a remote location ("Remote, Poland" or a remote field "Remote Poland")
        # needs role-level evidence to broaden its scope. So does a row the agent never judged whose location
        # fields say nothing of remote work ("Warsaw", "Slovakia"): only the body made it look remote ("distributed
        # team"), so it is checked as the job at its location and a company blurb in the body ("a leading European
        # company", "distributed across the globe") no longer lifts the limit (A/B session fs1: unjudged keeps in
        # Athens, Poland, Slovakia and Warsaw stayed confident keeps for a profile in Spain). A title that sets remote
        # work apart ("Engineer (Remote, EU)") counts as such a field (Codex review of #266). Structured applicant
        # locations that name a country are role-level too (A/B session fs2: applicant country "Germany" with "can be
        # located anywhere the company has a hiring presence" in the body stayed a confident keep).
        fields_remote = (has_remote_work_hint(f"{job.location}\n{job.remote_text}".lower())
                         or title_states_remote(job.title or ""))
        country_qualified_remote = any(
            has_remote_work_hint(field.lower()) and len(listed_countries(field)) == 1
            for field in (job.location, job.remote_text)
        )
        needs_role_scope = (agent_read or country_qualified_remote or not fields_remote
                            or bool(listed_countries(job.applicant_locations)))
        place_body = drop_company_presence(job.body_text)  # "we have offices in ... Spain" is not this job's place
        limited_to = other_country_restriction(
            job.location, job.remote_text, criteria, place_body,
            remote_job=remote_job and (agent_read or fields_remote), body_lifts=not needs_role_scope,
        )
        if limited_to and ((agent_keep and names_open_country_list(job.location, job.remote_text))
                           or (needs_role_scope and remote_job and body_states_open_eligibility(place_body, criteria))):
            limited_to = None
        # Every listed country counts: "Canada; Portugal" is still open to a profile that takes jobs across Europe.
        open_country = limited_to and any(
            open_region_includes(criteria, country)
            for country in {limited_to, *listed_countries(job.location, job.remote_text)})
        place = limited_to and restricted_countries_label(limited_to, job.location, job.remote_text)
        if limited_to and (evaluation.verdict == "unsure" or agent_keep) and not open_country:
            record(discard_record(job, "location_limited", f"limited to {place}"), key, "post_eval_geo")
            continue
        if limited_to:
            evaluation = evaluation.model_copy(update={"verdict": "unsure", "keep": False, "eligibility": "unknown"})
            geo_risk_note = f"location limited to {place}"
        # A keep that requires another language (campaign ab-fin3: "You are fluent in English and German" for a
        # profile in Spain that names no languages) becomes unsure: the posting stays, flagged for the user.
        required = (other_required_languages(job.body_text or "", set(implied_languages), described=True)
                    if implied_languages and evaluation.verdict == "keep" else [])
        language_limited = bool(required)
        if language_limited:
            evaluation = evaluation.model_copy(update={"verdict": "unsure", "keep": False, "eligibility": "unknown"})
            geo_risk_note = geo_risk_note or language_note(required)
        requisition = requisition_key(key, entry["job"])  # before its copies' cities are added below
        # A posting filter merged with its per-city copies lists their cities, as finalize's own merge would.
        if entry.get("location_copies"):
            job = job.model_copy(update={"location": list_locations([job.location, *entry["location_copies"]])})
        row = _assemble_final_row(
            job, evaluation,
            heur_remote_policy=geography.remote_policy,
            heur_eligibility=geography.eligibility,
            geo_red_flags=geography.red_flags,
            geo_risk_note=geo_risk_note,
            candidate=candidate_of(candidates.get(key), job),
            fallback_fit_signals=fallback,
            profile_criteria=criteria,
            geo=geo,
            salary=format_salary_disclosure(job.body_text),
        )
        if limited_to or language_limited:
            row.eligibility = "unknown"
        row_keys[id(row)] = key
        if entry.get("document_review"):
            opening_references[id(row)] = decisions[key]["document_approval"]["reference"]
        if requisition is not None:
            requisition_keys[id(row)] = requisition
        if remote_job:
            remote_rows.add(id(row))
        raw_rows.append(row)

    # A remote posting listed once per city or country is one row; so is any such posting for a remote-only
    # profile, which can work any listed city. An on-site job keeps one row per city.
    agent_keeps = {id(row) for row in raw_rows if row_keys[id(row)] in agent and row.evaluation_verdict == "keep"}
    deduped, duplicates = dedupe_final_rows(
        raw_rows, merge_locations=is_remote_required(criteria), remote_rows=remote_rows,
        home_rank=lambda row: home_match_rank(row.location, row.title, criteria), agent_keeps=agent_keeps,
        opening_references=opening_references,
    )
    for row in duplicates:
        record(DiscardRecord(
            apply_url=row.apply_url, reason="duplicate_role",
            detail=f"duplicate of earlier role company={row.company} title={row.title}",
            title=row.title, company=row.company, location=row.location,
        ), row_keys[id(row)], "dedup")
    # A row the agent read and kept ranks before, and outlasts the role cap over, every row it did not confirm.
    ranked = rank_final_rows(deduped, use_match_score=True, today=datetime.fromisoformat(run["created_at"]).date(),
                             agent_keeps=agent_keeps)
    if not is_remote_required(criteria):
        ranked = _cap_requisition_copies(ranked, requisition_keys, row_keys, record)
    capped: list[FinalRow] = []
    if max_roles and len(ranked) > max_roles:
        capped = ranked[max_roles:]
        ranked = ranked[:max_roles]
    for row in capped:
        record(DiscardRecord(
            apply_url=row.apply_url, reason="final_cap", detail=f"ranked below max_roles={max_roles}",
            title=row.title, company=row.company, location=row.location,
        ), row_keys[id(row)], "final_cap")

    # A fixed end timestamp keeps repeated finalizes byte-identical.
    started_at = datetime.fromisoformat(run["created_at"])
    if "finalized_at" not in run:
        run["finalized_at"] = datetime.now(started_at.tzinfo).isoformat()
    ended_at = datetime.fromisoformat(run["finalized_at"])
    counts: dict[str, int] = {}
    for d in discards:
        counts[d.reason] = counts.get(d.reason, 0) + 1
    # A query counts when it added a candidate, whether or not fetch then read it (``max_pages``, or a posting
    # another source also found).
    query_hits = web_query_hits(runs.read_jsonl(out_dir / "candidates.jsonl") or candidates.values())
    board_report = runs.read_jsonl(out_dir / BOARD_REPORT_FILE)
    coverage = {
        "mode": "sweep", "preset": run["preset"],
        "boards_queried": sum(not row.get("skipped") for row in board_report),
        "boards_attempted": len(runs.read_jsonl(out_dir / SEED_ATTEMPTS_FILE)),
        "postings_fetched": len(candidates), "web_queries_with_hits": len(query_hits),
        "web_adaptive_queries_with_hits": sum(entry["adaptive"] for entry in query_hits.values()),
        "feed_postings_fetched": sum(
            isinstance(candidate, dict) and str(candidate.get("source_type", "")).startswith(FEED_PREFIX)
            for candidate in candidates.values()
        ),
        "agent_evaluated": len(agent), "heuristic_fallback": len(current - agent.keys()),
    }
    run["coverage"] = coverage
    summary = RunSummary(
        run_id=run_id, started_at=started_at, ended_at=ended_at,
        ats_pages_opened=len(candidates), roles_kept=len(ranked), discard_counts=counts,
        full_query_log=[{key: entry[key] for key in ("query_id", "query", "hits")} for entry in query_hits.values()],
        unsure_to_keep_count=sum(1 for r in ranked if r.evaluation_verdict == "unsure"),
    )

    is_new, outputs = run_publication.publish_run(
        run, summary, ranked, discards, stage_discards, seeds=seed_kept(out_dir, ranked), writer=write_outputs,
    )
    return {
        "roles": len(ranked),
        "new_roles": sum(1 for r in ranked if is_new[row_identity(r)]),
        "unsure": sum(1 for r in ranked if r.evaluation_verdict == "unsure"),
        "discarded": len(discards),
        "final_cap": len(capped),
        "agent_evaluated": len(agent),
        "heuristic_fallback": len(current - agent.keys()),
        "coverage": coverage,
        "next_actions": build_next_actions(run_id, run["profile_slug"], mode="sweep"),
        "outputs": outputs,
        "top": [
            {"title": r.title, "company": r.company, "match_score": r.match_score, "is_new": is_new[row_identity(r)]}
            for r in ranked[:TOP_N]
        ],
    }
