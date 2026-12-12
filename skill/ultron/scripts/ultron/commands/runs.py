"""``ultron run new|sweep|extend`` and ``ultron runs list|show``."""

from __future__ import annotations

import argparse
from pathlib import Path

from ultron import seeds
from ultron.commands.output import emit, fail, fail_stage_order
from ultron.core import presets
from ultron.profiles.store import ProfileInvalidError
from ultron.seeds import rounds as seed_rounds
from ultron.stages.discover import COLD_START_SEEDS, eligible_seed_count
from ultron.stages.sweep import SweepRunning, extend_run, sweep_run
from ultron.stages.unattended import run_unattended
from ultron.storage import runs


def _new_payload(run_id: str) -> dict:
    """Assemble the ``run new`` output; later tasks extend this one function."""
    data = runs.load_run(run_id)
    eligible = eligible_seed_count(data["profile_slug"], data["profile_snapshot"] or {})
    coverage = seed_rounds.coverage(data)
    return {
        "run_id": run_id,
        "preset": data["preset"],
        "profile": data["profile_slug"],
        "query_plan": data["query_plan"],
        # Site scopes of the profile on a blocked host (terms forbid automated access): left out of the plan.
        **({"dropped_site_scopes": data["dropped_site_scopes"]} if data.get("dropped_site_scopes") else {}),
        "profile_seeds": sum(1 for s in seeds.load_inventory(data["profile_slug"]) if data["profile_slug"] in s.profiles),
        "new_companies_target": data["settings"]["new_companies_per_run"],
        "eligible_seeds": eligible,
        "cold_start": eligible < COLD_START_SEEDS,
        **coverage,
    }


def _run_new(args: argparse.Namespace) -> int:
    try:
        presets.resolve(args.preset)
    except KeyError as exc:
        return fail("unknown_preset", str(exc.args[0]))
    try:
        run_id = runs.new_run(args.profile, args.preset)
    except FileNotFoundError as exc:
        return fail("profile_not_found", str(exc))
    runs.mark_stage(run_id, "new")
    emit(_new_payload(run_id))
    return 0


def _run_default(args: argparse.Namespace) -> int:
    """``ultron run`` without a sub-action: only ``--unattended --profile`` is valid."""
    if not (args.unattended and args.unattended_profile):
        return fail("usage", "use `ultron run new --profile P` or `ultron run --unattended --profile P`")
    try:
        presets.resolve(args.unattended_preset)
    except KeyError as exc:
        return fail("unknown_preset", str(exc.args[0]))
    try:
        payload = run_unattended(args.unattended_profile, args.unattended_preset)
    except ProfileInvalidError:
        raise
    except FileNotFoundError as exc:
        return fail("profile_not_found", str(exc))
    except runs.RunInputBusy as exc:
        return fail("sweep_running", str(exc))
    except runs.StageOrderError as exc:
        return fail_stage_order(exc)
    except (OSError, ValueError) as exc:
        return fail("stage_failed", str(exc))
    emit(payload)
    return 0


def _run_sweep(args: argparse.Namespace) -> int:
    try:
        if args.run_command == "extend":
            payload = extend_run(args.run, Path(args.source), recheck_keeps=args.recheck_keeps, preview=args.preview)
        else:
            payload = sweep_run(args.run, suggest_titles=True) if args.title_options else sweep_run(args.run)
    except runs.RunNotFoundError as exc:
        return fail("run_not_found", str(exc))
    except SweepRunning as exc:
        return fail("sweep_running", str(exc))
    except runs.StageOrderError as exc:
        return fail_stage_order(exc)
    except (OSError, ValueError) as exc:
        return fail("stage_failed", str(exc))
    emit(payload)
    return 0


def _runs_list(args: argparse.Namespace) -> int:
    emit({"runs": runs.list_runs()})
    return 0


def _runs_show(args: argparse.Namespace) -> int:
    try:
        emit({"run": runs.load_run(args.run_id)})
    except runs.RunNotFoundError as exc:
        return fail("run_not_found", str(exc))
    return 0


def register(subparsers) -> None:
    """Register ``ultron run`` and ``ultron runs`` subcommands."""
    run = subparsers.add_parser("run", help="start a run (`run new`, or `run --unattended --profile P`)")
    run.add_argument("--unattended", action="store_true", help="chain discover, fetch, filter and finalize")
    run.add_argument("--profile", dest="unattended_profile")
    run.add_argument("--preset", dest="unattended_preset", default=presets.DEFAULT_PRESET)
    run.set_defaults(func=_run_default)
    run_sub = run.add_subparsers(dest="run_command", required=False, parser_class=type(run))
    new = run_sub.add_parser("new", help="create a run directory")
    new.add_argument("--profile", required=True)
    new.add_argument("--preset", default=presets.DEFAULT_PRESET)
    new.set_defaults(func=_run_new)
    sweep = run_sub.add_parser(
        "sweep", help="run every deterministic stage (feeds, verification, ATS boards, fetch, filter) up to evaluation",
    )
    sweep.add_argument("--run", required=True)
    sweep.add_argument("--title-options", action="store_true",
                       help="also offer alternative titles from confirmed boards on the first sweep")
    sweep.set_defaults(func=_run_sweep)
    extend = run_sub.add_parser("extend", help="check one additional batch of individual openings after a sweep")
    extend.add_argument("--run", required=True)
    extend.add_argument("--from", dest="source", required=True, help="JSONL of up to 40 direct links or title choices")
    extend.add_argument("--recheck-keeps", action="store_true",
                        help="also refresh earlier accepted web postings explicitly repeated in this file")
    extend.add_argument("--preview", action="store_true",
                        help="screen up to 500 input rows locally and report the selected row numbers without visiting")
    extend.set_defaults(func=_run_sweep)
    runs_p = subparsers.add_parser("runs", help="inspect runs")
    runs_sub = runs_p.add_subparsers(dest="runs_command", required=True, parser_class=type(runs_p))
    runs_sub.add_parser("list", help="list runs").set_defaults(func=_runs_list)
    show = runs_sub.add_parser("show", help="show a run")
    show.add_argument("run_id")
    show.set_defaults(func=_runs_show)
