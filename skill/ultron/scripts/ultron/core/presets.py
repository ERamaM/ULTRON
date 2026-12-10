"""Run intensity presets. ``HttpClient`` max_requests = max_pages + max_seeds_per_run * 2."""

from __future__ import annotations

DEFAULT_PRESET = "deep"

# ``seed_target``: fitting seeds a run should have before discover (``ultron seeds plan`` asks the agent for the
# rest, in up to ``seed_rounds`` rounds). It is about what a profile covered by the bundled technology pack queries
# per run under the same seed and per-host caps (40 fast, 83 balanced, 113 deep, measured in session 3), so a
# profile without a matching pack aims at about the same coverage. It stays about 10% below those counts so a
# technology-pack profile needs no round even after a few dead boards are pruned or capped (the smaller regional
# packs do not reach it, so their profiles run rounds too); seed_boost aims higher to grow the inventory.
#
# ``packless_seed_target``: the target (at most ``seed_target``) for a profile that no bundled seed pack fits. Every
# board it lacks must be proposed by the agent, which costs most of a balanced run's seed time, while ``discover ats``
# also sweeps the boards of employers that this run's web search and feeds show hiring for the profile (employer
# expansion). Balanced asks for about what fast does; the other presets keep their target.
#
# ``max_requests_per_vendor``: requests per run to all hosts of one ATS vendor together (every Workday tenant, or
# the Greenhouse API and posting hosts), across stages. In session 3 a balanced run sent about 1,100 requests to
# 18 Workday tenants and Workday answered 429; the busiest other vendor (Greenhouse, S3 balanced) used about 220.
#
# ``max_seeds_per_run``: a ceiling on the boards ``discover ats`` lists, not a target (seed rounds aim at
# ``seed_target``). ``discover ats`` lists boards in parallel, one lane per vendor, so a high ceiling costs little
# time; every vendor still stops at its share of ``max_requests_per_vendor`` and every host at its per-host cap.
#
# ``max_pages``: candidates ``fetch`` reads per run (a Greenhouse or Himalayas listing costs a slot but no request).
# A balanced run's sweep of up to 600 boards gave about 540 candidates in December 2026, and 400 pages capped 142 of
# them unread; 1,000 leaves room while vendor and per-host caps still bound the requests. ``fetch`` reads candidates
# whose title shows the profile's role family first, so a cap drops the least relevant. Deep's 4,000 already covers
# its 1,000 boards.

PRESETS: dict[str, dict] = {
    "fast": {
        "min_roles": 3, "max_roles": 5, "max_pages": 70, "ats_api_timeout": 10,
        "ats_api_max_jobs_per_seed": 18, "max_requests_per_host": 8, "max_seeds_per_run": 120,
        "max_search_queries": 20, "llm_ambiguity_threshold": 55, "new_companies_per_run": 10,
        "seed_target": 35, "packless_seed_target": 35, "seed_rounds": 2, "max_requests_per_vendor": 120,
    },
    "balanced": {
        "min_roles": 15, "max_roles": 250, "max_pages": 1000, "ats_api_timeout": 12,
        "ats_api_max_jobs_per_seed": 35, "max_requests_per_host": 30, "max_seeds_per_run": 600,
        "max_search_queries": 40, "llm_ambiguity_threshold": 50, "new_companies_per_run": 25,
        "seed_target": 75, "packless_seed_target": 40, "seed_rounds": 3, "max_requests_per_vendor": 400,
    },
    "deep": {
        "min_roles": 15, "max_roles": 250, "max_pages": 4000, "ats_api_timeout": 12,
        "ats_api_max_jobs_per_seed": 55, "max_requests_per_host": 60, "max_seeds_per_run": 1000,
        "max_search_queries": 120, "llm_ambiguity_threshold": 45, "new_companies_per_run": 60,
        "seed_target": 100, "packless_seed_target": 100, "seed_rounds": 3, "max_requests_per_vendor": 1200,
    },
    "seed_boost": {
        "min_roles": 15, "max_roles": 250, "max_pages": 4000, "ats_api_timeout": 16,
        "ats_api_max_jobs_per_seed": 70, "max_requests_per_host": 40, "max_seeds_per_run": 1000,
        "max_search_queries": 220, "llm_ambiguity_threshold": 45, "new_companies_per_run": 120,
        "seed_target": 130, "packless_seed_target": 130, "seed_rounds": 4, "max_requests_per_vendor": 1200,
    },
}


def resolve(name: str) -> dict:
    """Return a copy of the named preset; ``KeyError`` if unknown."""
    if name not in PRESETS:
        raise KeyError(f"unknown preset: {name!r} (choose from {', '.join(PRESETS)})")
    return dict(PRESETS[name])


# Inclusive upper bounds for overrides that are percentages or scores.
_MAX_VALUES = {"llm_ambiguity_threshold": 100}


class PresetOverrideError(ValueError):
    """An invalid preset override (a usage error); ``key`` names the offending setting."""

    def __init__(self, message: str, *, key: str = "") -> None:
        super().__init__(message)
        self.key = key


def validate_overrides(overrides: dict, reference: dict | None = None) -> dict:
    """Return a copy of ``overrides`` after checking keys, types and bounds against ``reference`` (default balanced).

    ``reference`` is the preset the overrides apply to; ``min_roles`` is checked against its merged ``max_roles``.
    """
    reference = PRESETS[DEFAULT_PRESET] if reference is None else reference
    unknown = sorted(set(overrides) - set(reference))
    if unknown:
        raise PresetOverrideError(f"unknown override keys: {', '.join(unknown)}", key=unknown[0])
    out = {}
    for key, value in overrides.items():
        expected = reference[key]
        if isinstance(value, bool):
            raise PresetOverrideError(f"override {key!r} must be a number, got {value!r}", key=key)
        if isinstance(expected, float):
            if not isinstance(value, int | float):
                raise PresetOverrideError(f"override {key!r} must be a number, got {value!r}", key=key)
        elif not isinstance(value, int):
            raise PresetOverrideError(f"override {key!r} must be an integer, got {value!r}", key=key)
        if value <= 0:
            raise PresetOverrideError(f"override {key!r} must be positive, got {value!r}", key=key)
        if key in _MAX_VALUES and value > _MAX_VALUES[key]:
            raise PresetOverrideError(f"override {key!r} must be at most {_MAX_VALUES[key]}, got {value!r}", key=key)
        out[key] = value
    # min_roles is not read by any stage, so only an explicit min_roles is checked: lowering max_roles alone stays valid.
    if "min_roles" in out and "max_roles" in reference:
        max_roles = out.get("max_roles", reference["max_roles"])
        if out["min_roles"] > max_roles:
            raise PresetOverrideError(
                f"override 'min_roles' ({out['min_roles']}) must not exceed max_roles ({max_roles})", key="min_roles"
            )
    return out
