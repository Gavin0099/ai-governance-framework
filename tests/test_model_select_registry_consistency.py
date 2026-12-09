"""Authorized routes must trace to a recorded qualification (W03, #401).

PROFILE_REGISTRY defaults and _ADDITIONAL_PROFILES alternatives are owner
adoptions. Each must keep a PROFILE_CANDIDATES record on the same platform and
tier, so the qualification evidence behind a route stays reviewable. A route
whose record is not ``qualified`` is listed below with its reason; a new one
fails until it is qualified or explicitly listed.
"""
from governance_tools import model_select_router as router

# Claude routes use CLI aliases; the candidate table records full model ids.
_CLAUDE_ALIASES = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
}
_ADOPTED_UNQUALIFIED = {
    # Owner adoption 2026-12-02 (MS-D03c, .agent/model-routing.md "Routed
    # defaults"): the K3 rubric accepted but the independent astra/high review
    # failed, so the record stays a candidate. Changing this needs the owner.
    ("codex", "T3", "gpt-6.2-sol"),
}


def _routes():
    for platform, tiers in router.PROFILE_REGISTRY.items():
        for tier, profile in tiers.items():
            if profile.name != "deterministic":
                yield platform, tier, profile
    for platform, tiers in router._ADDITIONAL_PROFILES.items():
        for tier, profiles in tiers.items():
            for profile in profiles:
                yield platform, tier, profile


def _record(platform, tier, name):
    model = _CLAUDE_ALIASES.get(name, name) if platform == "claude" else name
    rows = [row for row in router.PROFILE_CANDIDATES
            if row.platform == platform and row.tier == tier and row.model_id == model]
    return rows


def test_every_authorized_route_has_a_candidate_record_on_its_tier():
    missing = [(p, t, prof.name) for p, t, prof in _routes() if not _record(p, t, prof.name)]
    assert missing == []


def test_authorized_routes_are_qualified_or_listed_owner_adoptions():
    unqualified = {
        (p, t, prof.name) for p, t, prof in _routes()
        if not any(row.status == "qualified" for row in _record(p, t, prof.name))
    }
    assert unqualified == _ADOPTED_UNQUALIFIED


def test_route_effort_matches_its_record_when_the_registry_sets_one():
    mismatched = []
    for platform, tier, profile in _routes():
        if profile.effort is None:
            continue
        efforts = {row.effort for row in _record(platform, tier, profile.name)}
        if profile.effort not in efforts:
            mismatched.append((platform, tier, profile.name, profile.effort, sorted(efforts)))
    assert mismatched == []


def test_policy_does_not_deny_the_installed_copilot_route_hint():
    policy = router.DEFAULT_POLICY_PATH.read_text(encoding="utf-8")
    assert "has no prompt-context hook" not in policy
