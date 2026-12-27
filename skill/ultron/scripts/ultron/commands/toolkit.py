"""The agent toolkit commands: ``ultron search``, ``inspect``, ``shortlist save`` and the ``mcp`` server."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ultron.commands.output import emit, fail
from ultron.core import presets
from ultron.core.web_search.cascade import WEB_PROVIDERS
from ultron.profiles import store as profile_store
from ultron.storage import runs
from ultron.toolkit import find
from ultron.toolkit.gather import DEFAULT_QUERIES, SearxngUnavailableError, gather_candidates
from ultron.toolkit.index_batch import DEFAULT_BATCH, MAX_BATCH, index_batch
from ultron.toolkit.inspect import inspect_jobs
from ultron.toolkit.mcp_server import serve
from ultron.toolkit.search import DEFAULT_LIMIT, search_jobs
from ultron.toolkit.search_budget import SearchBudgetError, cli_search_budget
from ultron.toolkit.shortlist import EmptyShortlist, save_shortlist


def _check(profile: str, preset: str) -> int | None:
    """A failure exit code for an unknown preset or profile, else ``None``."""
    try:
        presets.resolve(preset)
    except KeyError as exc:
        return fail("unknown_preset", str(exc.args[0]))
    try:
        profile_store.load_search_profile(profile)
    except FileNotFoundError:
        return fail("profile_not_found", f"profile not found: {profile}")
    return None


def read_inputs(path: str) -> tuple[list[str | dict], list[str]]:
    """URLs and company names from a file: one URL per line, or JSONL rows with ``url`` (and its ``company``) or
    ``company`` alone."""
    urls, companies = [], []
    for line in Path(path).read_text(encoding="utf-8").split("\n"):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text.startswith("{"):
            row = json.loads(text)
            if row.get("url"):  # the company, when given, helps follow an aggregator page to its employer
                urls.append({"url": str(row["url"]), "company": str(row.get("company") or "")})
            elif row.get("company"):
                companies.append(str(row["company"]))
        else:
            urls.append(text)
    return urls, companies


def _discover_with_budget(args: argparse.Namespace, operation) -> dict:
    with cli_search_budget(args.profile, args.preset, new_search=getattr(args, "new_search", False)) as (budget, _):
        result = operation(budget)
        return {**result, "search_budget": {"blocked_hosts": budget.host_blocks, "blocked_vendors": sorted(budget.blocked)}}


def _inspect(args: argparse.Namespace) -> int:
    if (code := _check(args.profile, args.preset)) is not None:
        return code
    urls, companies = list(args.url or []), list(args.company or [])
    if args.source:
        try:
            more_urls, more_companies = read_inputs(args.source)
        except (OSError, ValueError) as exc:
            return fail("invalid_input", str(exc))
        urls, companies = urls + more_urls, companies + more_companies
    if not urls and not companies:
        return fail("usage", "give --url, --company or --from")
    try:
        emit(_discover_with_budget(args, lambda budget: inspect_jobs(
            args.profile, urls, companies, detail=args.detail, show_all=args.all, preset=args.preset,
            vendor_budget=budget, refresh=args.refresh, compact=args.compact, check=args.check,
        )))
    except SearchBudgetError as exc:
        return fail("search_budget_unavailable", str(exc))
    return 0


def _search(args: argparse.Namespace) -> int:
    if (code := _check(args.profile, args.preset)) is not None:
        return code
    try:
        emit(_discover_with_budget(args, lambda budget: search_jobs(
            args.profile, args.query or "", new_only=args.new_only, limit=args.limit, preset=args.preset,
            vendor_budget=budget,
        )))
    except SearchBudgetError as exc:
        return fail("search_budget_unavailable", str(exc))
    return 0


def _gather(args: argparse.Namespace) -> int:
    if (code := _check(args.profile, args.preset)) is not None:
        return code
    try:
        if (args.follow_up or args.more) and args.new_search:
            raise ValueError("--follow-up and --more require the current search budget")
        result = _discover_with_budget(args, lambda budget: gather_candidates(
            args.profile, args.query, limit=args.limit, max_queries=args.max_queries, follow_up=args.follow_up,
            web_provider=args.web_provider, new_only=args.new_only, detail=args.detail, more=args.more,
            preset=args.preset, allow_fallback=args.allow_fallback, vendor_budget=budget, compact=args.compact,
        ))
    except SearchBudgetError as exc:
        return fail("search_budget_unavailable", str(exc))
    except SearxngUnavailableError as error:
        emit({"error": "searxng_unavailable", "detail": error.detail, "user_confirmation_required": True,
              "web_search": error.web_search})
        return 2
    except profile_store.ProfileInvalidError:
        raise
    except ValueError as error:
        return fail("invalid_input", str(error))
    emit(result)
    return 0


def _index(args: argparse.Namespace) -> int:
    if (code := _check(args.profile, args.preset)) is not None:
        return code
    if not 1 <= args.limit <= MAX_BATCH or args.offset < 0:
        return fail("invalid_input", f"--limit accepts 1 to {MAX_BATCH} and --offset 0 or more")
    emit(index_batch(args.profile, limit=args.limit, offset=args.offset, new_only=args.new_only, preset=args.preset))
    return 0


def _find(args: argparse.Namespace) -> int:
    if (code := _check(args.profile, args.preset)) is not None:
        return code
    saving = bool(args.top or args.keep or args.unsure or args.source or args.discard_rest)
    if not saving and (not 1 <= args.limit <= find.MAX_LIMIT or args.offset < 0):
        return fail("invalid_input", f"--limit accepts 1 to {find.MAX_LIMIT} and --offset 0 or more")
    try:
        own = runs.read_jsonl(args.source) if args.source else []
        with cli_search_budget(args.profile, args.preset) as (budget, state):
            if not saving:
                for piece in find.find_postings(args.profile, limit=args.limit, offset=args.offset, new_only=not args.all,
                                                preset=args.preset, vendor_budget=budget):
                    print(piece, flush=True)
                return 0
            result = find.save_selection(args.profile, top=args.top, keep=args.keep, unsure=args.unsure, own=own,
                                         discard_rest=args.discard_rest, preset=args.preset, vendor_budget=budget)
            if result["run_id"] is not None:
                state.unlink(missing_ok=True)
        emit(result)
    except SearchBudgetError as exc:
        return fail("search_budget_unavailable", str(exc))
    except (OSError, ValueError) as exc:
        return fail("invalid_input", str(exc))
    return 0


def _save(args: argparse.Namespace) -> int:
    if (code := _check(args.profile, args.preset)) is not None:
        return code
    try:
        rows = runs.read_jsonl(args.source)
    except (OSError, ValueError) as exc:
        return fail("invalid_input", str(exc))
    try:
        with cli_search_budget(args.profile, args.preset) as (budget, state):
            result = save_shortlist(args.profile, rows, preset=args.preset, vendor_budget=budget)
            if result["run_id"] is not None:
                state.unlink(missing_ok=True)
        emit(result)
    except SearchBudgetError as exc:
        return fail("search_budget_unavailable", str(exc))
    except EmptyShortlist as exc:
        return fail("usage", str(exc))
    return 0


def _mcp(_args: argparse.Namespace) -> int:
    # The protocol needs UTF-8 on both streams, whatever the console code page (Windows).
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    return serve()


def register(subparsers) -> None:
    """Register ``search``, ``inspect``, ``shortlist save`` and ``mcp``."""
    mcp = subparsers.add_parser("mcp", help="serve gather, search, inspect and save as MCP tools over stdio")
    mcp.set_defaults(func=_mcp)

    gather = subparsers.add_parser("gather", help="discover and inspect candidates for one round of judging")
    gather.add_argument("--profile", required=True)
    gather.add_argument("--query", default="", help="an additional role query for the profile")
    gather.add_argument("--follow-up", action="append", metavar="PHRASE",
                        help="search only the web for additional postings, once per gather (repeat for 1-3 phrases)")
    gather.add_argument("--more", action="store_true",
                        help="read the next open dossiers from this gather without making requests")
    gather.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="maximum dossiers to return (1-100)")
    gather.add_argument("--max-queries", type=int, default=DEFAULT_QUERIES, help="maximum phrases in the initial plan or follow-up (1-40)")
    gather.add_argument("--web-provider", choices=WEB_PROVIDERS, help="keyless web provider, or none")
    gather.add_argument("--allow-fallback", action="store_true",
                        help="continue without SearXNG using fallback sources after user confirmation")
    gather.add_argument("--new-search", action="store_true", help="reset the profile's previous interactive budget")
    gather.add_argument("--new-only", action="store_true", help="only postings the profile has never seen")
    gather.add_argument("--compact", action="store_true", help="short role excerpts with source eligibility quotes")
    gather.add_argument("--detail", action="store_true", help="longer role excerpts")
    gather.add_argument("--preset", default=presets.DEFAULT_PRESET)
    gather.set_defaults(func=_gather)

    found = subparsers.add_parser("find", help="a table of open postings that may fit, or save the lines you choose")
    found.add_argument("--profile", required=True)
    found.add_argument("--limit", type=int, default=find.DEFAULT_LIMIT, help=f"postings to open (1-{find.MAX_LIMIT})")
    found.add_argument("--offset", type=int, default=0, help="continue the table: the number after next")
    found.add_argument("--all", action="store_true", help="also postings the profile has already seen")
    found.add_argument("--top", default="", help="save: lines of the best fits, best first (1,4,7-9)")
    found.add_argument("--keep", default="", help="save: lines of the other fits")
    found.add_argument("--unsure", default="", help="save: lines worth a look by the user")
    found.add_argument("--discard-rest", action="store_true", help="save: never show the lines not chosen again")
    found.add_argument("--from", dest="source", default="", metavar="FILE", help="save: JSONL with your own finds")
    found.add_argument("--preset", default=presets.DEFAULT_PRESET)
    found.set_defaults(func=_find)
    index = subparsers.add_parser("index", help="postings of the public employer-board index with their text, best first")
    index.add_argument("--profile", required=True)
    index.add_argument("--limit", type=int, default=DEFAULT_BATCH, help=f"postings per batch (1-{MAX_BATCH})")
    index.add_argument("--offset", type=int, default=0, help="start of the batch: next_offset of the previous one")
    index.add_argument("--new-only", action="store_true", help="only postings the profile has never seen")
    index.add_argument("--preset", default=presets.DEFAULT_PRESET)
    index.set_defaults(func=_index)

    search = subparsers.add_parser("search", help="postings from the watch, watched boards and role job APIs")
    search.add_argument("--profile", required=True)
    search.add_argument("--query", help="a role query instead of the profile's target titles")
    search.add_argument("--new-search", action="store_true", help="reset the profile's previous interactive budget")
    search.add_argument("--new-only", action="store_true", help="only postings the profile has never seen")
    search.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    search.add_argument("--preset", default=presets.DEFAULT_PRESET)
    search.set_defaults(func=_search)

    inspect = subparsers.add_parser("inspect", help="open postings, boards and companies at once; compact dossiers")
    inspect.add_argument("--profile", required=True)
    inspect.add_argument("--url", action="append", help="a posting, aggregator or ATS board URL (repeatable)")
    inspect.add_argument("--company", action="append", help="a company name whose ATS board to list (repeatable)")
    inspect.add_argument("--from", dest="source", help="file with one URL per line, or JSONL with url/company")
    inspect.add_argument("--refresh", action="store_true", help="read the current source, bypassing recent gather evidence")
    inspect.add_argument("--check", action="store_true",
                         help="only whether each URL is open now: every outcome, no board listings or excerpts")
    inspect.add_argument("--compact", action="store_true", help="focused detail with source eligibility quotes")
    inspect.add_argument("--detail", action="store_true", help="longer role excerpts")
    inspect.add_argument("--all", action="store_true", help="also return closed, failed and unresolved results")
    inspect.add_argument("--preset", default=presets.DEFAULT_PRESET)
    inspect.set_defaults(func=_inspect)

    shortlist = subparsers.add_parser("shortlist", help="save the agent's judged shortlist")
    sub = shortlist.add_subparsers(dest="shortlist_command", required=True)
    save = sub.add_parser("save", help="save judged postings (JSONL) as a finalized shortlist")
    save.add_argument("--profile", required=True)
    save.add_argument("--from", dest="source", required=True, help="JSONL rows with id or url, verdict, priority")
    save.add_argument("--preset", default=presets.DEFAULT_PRESET)
    save.set_defaults(func=_save)
