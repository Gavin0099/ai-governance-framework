"""Local, stdlib-only model routing; selects profiles without invoking them.

The Markdown policy is a required metadata gate, not executable configuration.
The owner-authorized registry below supplies profiles and relative cost order;
cost ranks are routing preferences, not measured prices. ``None`` availability
means the registered profiles are available; an empty inventory means none are.
Tier records the requested task tier, even when a stronger fallback is selected.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType


DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[1] / ".agent" / "model-routing.md"
TIERS = ("T0", "T1", "T2", "T3")
ACCOUNT_MODES = ("full", "auto_only")
_COPILOT_AUTO_PROFILES = ("auto:balance", "auto:intelligence")
COPILOT_FUSION_PROFILES = ("fusion:standard", "fusion:high", "fusion:max")
CODEX_SOL_MEDIUM_PROFILE = "sol-medium"
_REQUIRED_SECTIONS = ("Task Routing Table", "Replacement and hold")


@dataclass(frozen=True)
class AuthorizedProfile:
    name: str
    cost_rank: int
    # Reasoning effort the executor requests; None leaves the platform default.
    # A requested effort is not an observed one: executors verify it separately.
    effort: str | None = None


def _registry(table):
    return MappingProxyType({
        platform: MappingProxyType(dict(zip(TIERS, profiles))) for platform, profiles in table.items()
    })


# Each tier has an authorized default (owner adoption 2026-12-02, MS-D03c, from
# the live qualification evidence in PROFILE_CANDIDATES). A repeated name does
# not establish a stronger profile for escalation; delegation provides no such
# proof either.
# 2026-12-08 owner: Neon High authorized as Antigravity T3 alternative (#401 R1); default unchanged
PROFILE_REGISTRY = _registry({
    "codex": (
        AuthorizedProfile("deterministic", 0),
        AuthorizedProfile("gpt-6-luna", 1, "low"),
        AuthorizedProfile("gpt-6.1-terra", 2, "medium"),
        AuthorizedProfile("gpt-6.2-sol", 3, "xhigh"),
    ),
    "claude": (
        AuthorizedProfile("deterministic", 0),
        AuthorizedProfile("haiku", 1),
        AuthorizedProfile("sonnet", 2),
        AuthorizedProfile("opus", 3),
    ),
    "copilot": (
        AuthorizedProfile("deterministic", 0),
        AuthorizedProfile("claude-haiku-5.5", 1, "medium"),
        AuthorizedProfile("gemini-4-hydrogen", 2, "medium"),
        AuthorizedProfile("gemini-4-neon", 3, "high"),
    ),
    "vscode": (AuthorizedProfile("deterministic", 0),),
    # Main-session model ids (effort is part of the id). Native subagent
    # aliases cannot carry T2/T3 work: in agy 1.5.10 a subagent cannot execute
    # commands (sandbox configuration error; bypass denied by a pre-tool hook).
    "antigravity": (
        AuthorizedProfile("deterministic", 0),
        AuthorizedProfile("gemini-4-hydrogen-low", 1),
        AuthorizedProfile("gemini-4-hydrogen-medium", 2),
        AuthorizedProfile("gemini-4-hydrogen-xhigh", 3),
    ),
})

_ADDITIONAL_PROFILES = MappingProxyType({
    "antigravity": MappingProxyType({"T3": (AuthorizedProfile("gemini-4-neon-high", 3),)}),
})

# Copilot accounts limited to Auto cannot name a model; they keep Auto tiers.
COPILOT_AUTO_REGISTRY = _registry({
    "copilot": (
        AuthorizedProfile("deterministic", 0),
        AuthorizedProfile("auto:balance", 1),
        AuthorizedProfile("auto:intelligence", 2),
        AuthorizedProfile("auto:intelligence", 2),
    ),
})["copilot"]


def _table(platform: str, account_mode: str = "full", vscode_profiles=None):
    if vscode_profiles is not None and platform != "vscode":
        raise ValueError("vscode_profiles requires platform vscode")
    if platform == "copilot" and account_mode == "auto_only":
        return COPILOT_AUTO_REGISTRY
    if vscode_profiles is None:
        return PROFILE_REGISTRY[platform]
    if not isinstance(vscode_profiles, Mapping):
        raise ValueError("vscode_profiles must map T1, T2 or T3 to native models")
    profiles = dict(PROFILE_REGISTRY["vscode"])
    names = set()
    for tier, name in vscode_profiles.items():
        if (tier not in TIERS[1:] or not _native_copilot_profile(name)
                or name.strip().lower() == "auto" or name.casefold() in names):
            raise ValueError("vscode_profiles must use distinct concrete native models at T1, T2 or T3")
        names.add(name.casefold())
        profiles[tier] = AuthorizedProfile(name, TIERS.index(tier))
    return profiles


def parse_vscode_profiles(entries):
    """Parse repeatable TIER=MODEL arguments without silently overriding a tier."""
    if entries is None:
        return None
    profiles = {}
    for entry in entries:
        tier, sep, model = entry.partition("=")
        if not sep or not model or tier in profiles:
            raise ValueError("use one --vscode-profile TIER=MODEL per tier")
        profiles[tier] = model
    return profiles


@dataclass(frozen=True)
class ProfileRecord:
    """One candidate model profile with its evidence; never selectable by itself.

    ``status`` stays ``candidate`` until a live qualification task on that
    platform passes acceptance with the actual model verified; it is then
    ``qualified``, which is still not an authorized default.
    ``availability`` is what was observed locally, not a plan claim.
    """
    platform: str
    model_id: str
    tier: str
    effort: str
    roles: tuple[str, ...]
    availability: str
    cost: str
    fallback: str
    evidence: str
    last_verified: str
    status: str = "candidate"


_R = ProfileRecord
_OFFICIAL = "official model docs and pricing as of 2026-12-02"
_CODEX_CLI = "Codex CLI 0.167 (plugin app-server build); the 0.171 sandbox build lacks code-mode-host"
_QUAL = "D03b live qualification 2026-12-02 n=1: "
_LIGHT = ("inventory", "summary", "simple_edit")
_MAIN = ("implement", "debug", "unit_test", "code_review")
_DEEP = ("architecture", "complex_bug", "security_review", "cross_module")
# Tiering weighs coding, reasoning, tool use, cost and platform availability.
# Inclusion grants nothing: PROFILE_REGISTRY above remains the authorized
# default until a record is qualified live and the owner adopts it.
PROFILE_CANDIDATES: tuple[ProfileRecord, ...] = (
    _R("codex", "gpt-6-luna", "T1", "low", _LIGHT, _CODEX_CLI,
       "USD 0.10/0.50 per 1M in/out", "gpt-6.1-terra",
       _QUAL + "K2 inventory accepted; rollout turn_context gpt-6-luna/low", "2026-12-02", "qualified"),
    _R("codex", "gpt-6.1-terra", "T2", "medium", _MAIN, _CODEX_CLI,
       "unknown (official price not checked)", "gpt-6.2-sol medium",
       _QUAL + "Q2 debug fix accepted (patch applied, tests pass); rollout turn_context gpt-6.1-terra/medium",
       "2026-12-02", "qualified"),
    _R("codex", "gpt-6.2-sol", "T2", "medium", _MAIN, _CODEX_CLI,
       "USD 2/10 per 1M in/out", "gpt-6.2-sol xhigh", _OFFICIAL, "2026-12-02"),
    _R("codex", "gpt-6.2-sol", "T3", "xhigh", _DEEP, _CODEX_CLI,
       "USD 2/10 per 1M in/out", "gpt-6.2-astra high",
       _QUAL + "K3 accepted by rubric (python run, turn_context gpt-6.2-sol/xhigh) but independent review "
       "by gpt-6.2-astra/high FAIL: claimed bypass not reproduced", "2026-12-02"),
    _R("codex", "gpt-6.2-astra", "T3", "high", _DEEP, _CODEX_CLI,
       "USD 8/40 per 1M in/out", "hold",
       "D03b used as reviewer; turn_context gpt-6.2-astra/high", "2026-12-02"),
    _R("claude", "claude-haiku-5-5", "T1", "default", _LIGHT,
       "Claude Code native subagent model haiku; claude CLI not on PATH",
       "from USD 0.10/0.50 per 1M in/out", "claude-sonnet-5-5",
       _QUAL + "K2 inventory accepted; transcript model claude-haiku-5-5; effort not recorded",
       "2026-12-02", "qualified"),
    _R("claude", "claude-sonnet-5-5", "T2", "default", _MAIN,
       "Claude Code native subagent model sonnet; claude CLI not on PATH",
       "USD 2/10 per 1M in/out", "claude-opus-5-5",
       _QUAL + "Q2 debug fix accepted (patch applied, 4 tests pass); transcript model claude-sonnet-5-5",
       "2026-12-02", "qualified"),
    _R("claude", "claude-opus-5-5", "T3", "default", _DEEP,
       "Claude Code native subagent model opus; claude CLI not on PATH",
       "USD 4/20 per 1M in/out", "claude-fable-5-2",
       _QUAL + "K3 security review with python reproduction accepted; independent review by claude-sonnet-5-5 PASS",
       "2026-12-02", "qualified"),
    _R("claude", "claude-fable-5-2", "T3", "high", _DEEP,
       "Claude Code native subagent alias fable; claude CLI not on PATH",
       "USD 8/40 per 1M in/out", "hold", _OFFICIAL, "2026-12-02"),
    _R("copilot", "claude-haiku-5.5", "T1", "medium", _LIGHT,
       "Copilot CLI 1.0.105 billed; effort medium in usage_record",
       "USD 0.10/0.50 per 1M in/out up to 100K; K2 0.74 AIU", "gpt-6-luna",
       _QUAL + "K2 inventory accepted; usage_record claude-haiku-5.5/medium", "2026-12-02", "qualified"),
    _R("copilot", "gpt-6-luna", "T1", "low", _LIGHT, "Copilot CLI 1.0.105 billed",
       "USD 0.10/0.50 per 1M in/out", "mai-code-2-flash",
       "S45 billed usage; " + _OFFICIAL, "2026-12-02"),
    _R("copilot", "mai-code-2-flash", "T1", "default", ("inventory", "summary"),
       "Copilot CLI auto availableModels", "unknown", "claude-haiku-5.5",
       "auto-routed T1 audit 5/5 in the cross-platform pilot", "2026-12-02"),
    _R("copilot", "claude-sonnet-5.5", "T2", "medium", _MAIN, "Copilot CLI 1.0.105 billed",
       "unknown", "gpt-6.2-sol", "S54 billed usage", "2026-12-02"),
    _R("copilot", "gpt-6.2-sol", "T2", "medium", _MAIN, "Copilot CLI 1.0.105 billed",
       "USD 2/10 per 1M in/out", "gemini-4-hydrogen",
       "S54 billed usage; " + _OFFICIAL, "2026-12-02"),
    _R("copilot", "gemini-4-hydrogen", "T2", "medium", ("implement", "debug", "unit_test"),
       "Copilot CLI 1.0.105 billed; effort medium in usage_record",
       "USD 1.50/7.50 per 1M in/out; Q2 7.19 + rework 7.72 AIU", "claude-sonnet-5.5",
       _QUAL + "Q2 first attempt cited a wrong line, accepted after one rework; usage_record gemini-4-hydrogen/medium",
       "2026-12-02", "qualified"),
    _R("copilot", "gemini-4-neon", "T3", "high", _DEEP,
       "Copilot CLI 1.0.105 billed; effort high in usage_record",
       "USD 3/15 per 1M in/out; K3 25.15 AIU, review 17.72 AIU", "gemini-4-carbon",
       _QUAL + "K3 with python reproduction accepted; independent review by claude-sonnet-5.5/high PASS",
       "2026-12-02", "qualified"),
    _R("copilot", "gemini-4-carbon", "T3", "high", _DEEP, "Copilot CLI 1.0.105 billed",
       "USD 4/20 per 1M in/out after the promotion ended 2026-12-01; S54 233.3 AIU", "hold",
       "S54 T3 security review passed acceptance, n=1", "2026-12-02"),
    _R("copilot", "gpt-6.2-astra", "T3", "high", ("architecture", "security_review"),
       "rejected by Copilot CLI 1.0.105 --model for this account", "USD 8/40 per 1M in/out",
       "gemini-4-neon", "local probe rejection", "2026-12-02", "unavailable"),
    _R("copilot", "claude-opus-5.5", "T3", "high", ("architecture", "security_review"),
       "listed by CLI config help but rejected by --model for this account",
       "USD 4/20 per 1M in/out", "gemini-4-neon", "local probe rejection", "2026-12-02",
       "unavailable"),
    _R("antigravity", "gemini-4-hydrogen-low", "T1", "low", _LIGHT,
       "agy 1.5.10 models; main model recorded in conversation gen_metadata",
       "plan quota; per-task cost unknown", "gemini-4-hydrogen-medium",
       _QUAL + "K2 inventory accepted; gen_metadata gemini-4-hydrogen per generation", "2026-12-02",
       "qualified"),
    _R("antigravity", "gemini-4-hydrogen-medium", "T2", "medium", _MAIN, "agy 1.5.10 models",
       "plan quota; per-task cost unknown", "gemini-4-hydrogen-high",
       _QUAL + "Q2 debug fix accepted (patch applied, 4 tests pass); gen_metadata gemini-4-hydrogen",
       "2026-12-02", "qualified"),
    _R("antigravity", "gemini-4-neon-high", "T3", "high", _DEEP,
       "agy 1.5.10 models; neon main model recorded in conversation gen_metadata",
       "plan quota; per-task cost unknown", "gemini-pro-orchestrator",
       _QUAL + "K3 with python reproduction accepted; independent review by claude-sonnet-5-5-high PASS",
       "2026-12-02", "qualified"),
    _R("antigravity", "gemini-4-hydrogen-xhigh", "T3", "xhigh", _DEEP,
       "agy 1.5.10 main session; commands ran only after the standard sandbox failed and the agent chose BypassSandbox",
       "plan quota; per-task cost unknown", "gemini-4-neon-high",
       _QUAL + "K3 with python reproduction accepted; independent review PASS; gen_metadata gemini-4-hydrogen",
       "2026-12-02", "qualified"),
    _R("antigravity", "gemini-3.5-flash-lite", "T1", "default", ("inventory", "summary"),
       "native subagent alias flash_lite; subagents cannot execute commands",
       "plan quota; per-task cost unknown", "gemini-4-hydrogen-low",
       _QUAL + "subagent K2 inventory accepted; child conversation gen_metadata gemini-3.5-flash-lite",
       "2026-12-02", "qualified"),
    _R("antigravity", "gemini-4-hydrogen-tiered-high", "T2", "high", ("code_review",),
       "native subagent alias flash; command execution denied by pre-tool hook",
       "plan quota; per-task cost unknown", "gemini-4-hydrogen-medium",
       _QUAL + "subagent Q2 accepted statically only; tests could not run", "2026-12-02"),
    _R("antigravity", "gemini-4-hydrogen-tiered-xhigh", "T3", "xhigh", ("architecture",),
       "native subagent alias pro; not Neon; command execution denied", "plan quota; per-task cost unknown",
       "gemini-4-hydrogen-xhigh",
       _QUAL + "subagent K3 rejected: no reproduction possible without command execution", "2026-12-02",
       "unavailable"),
    _R("antigravity", "claude-opus-5-5-high", "T3", "high", ("architecture", "security_review"),
       "agy 1.5.10 models", "plan quota; per-task cost unknown", "gemini-4-neon-xhigh",
       "agy models listing", "2026-12-02"),
)

# Antigravity subagent frontmatter aliases resolve to fixed models (agy 1.5.10,
# identical under Hydrogen and Neon main sessions). ``pro`` is Hydrogen at
# xhigh effort, not Neon or Carbon, so no alias satisfies a T3 profile.
ANTIGRAVITY_SUBAGENT_ALIASES = MappingProxyType({
    "flash_lite": "gemini-3.5-flash-lite",
    "flash": "gemini-4-hydrogen-tiered-high",
    "pro": "gemini-4-hydrogen-tiered-xhigh",
})


def profile_records(platform: str | None = None) -> list[dict]:
    """Return candidate records as plain dicts, optionally for one platform."""
    if platform is not None and platform not in PROFILE_REGISTRY:
        raise ValueError(f"Unknown platform: {platform!r}")
    return [{**r.__dict__, "roles": list(r.roles)}
            for r in PROFILE_CANDIDATES if platform is None or r.platform == platform]


def _validate_route(platform: str, tier: str) -> None:
    if not isinstance(platform, str) or platform not in PROFILE_REGISTRY:
        raise ValueError(f"Unknown platform: {platform!r}")
    if not isinstance(tier, str) or tier not in TIERS:
        raise ValueError(f"Unknown tier: {tier!r}")


def _validate_account_mode(account_mode: str) -> None:
    if not isinstance(account_mode, str) or account_mode not in ACCOUNT_MODES:
        raise ValueError(f"Unknown account_mode: {account_mode!r}")


def _inventory(available_profiles: Iterable[str] | None) -> set[str] | None:
    if available_profiles is None:
        return None
    if isinstance(available_profiles, (str, bytes)):
        raise ValueError("available_profiles must be an iterable of profile names")
    try:
        names = set(available_profiles)
    except TypeError as exc:
        raise ValueError("available_profiles must be an iterable of profile names") from exc
    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError("available_profiles must contain non-empty profile names")
    return names


def _policy_error(policy_path: Path) -> str | None:
    try:
        content = policy_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError, ValueError):
        return "policy_unreadable"

    # Mentions inside comments or fenced examples cannot authorize a route.
    content = re.sub(r"<!--.*?(?:-->|\Z)", "", content, flags=re.DOTALL)
    sections: dict[str, list[str]] = {}
    section = None
    fence = None
    for line in content.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if fence is not None:
            if re.fullmatch(r"\s{0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*", line):
                fence = None
            continue
        if marker:
            fence = marker.group(1)
            continue
        heading = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            section = heading.group(1).casefold()
            if section in sections and section in {s.casefold() for s in _REQUIRED_SECTIONS}:
                return "policy_duplicate_section"
            sections[section] = []
        elif section is not None:
            sections[section].append(line)
    for required in _REQUIRED_SECTIONS:
        body = sections.get(required.casefold())
        if body is None:
            return f"policy_missing_section: {required}"
        if not "\n".join(body).strip():
            return f"policy_empty_section: {required}"
    return None


def _candidates(platform: str, profiles: Mapping, tier: str) -> list[AuthorizedProfile]:
    unique = {profiles[t].name: profiles[t] for t in TIERS[TIERS.index(tier):] if t in profiles}
    for t in TIERS[TIERS.index(tier):]:
        for profile in _ADDITIONAL_PROFILES.get(platform, {}).get(t, ()):
            unique[profile.name] = profile
    return sorted(unique.values(), key=lambda p: (p.cost_rank, p.name))


def _strength(platform: str, name: str, profiles: Mapping) -> int:
    # A route selected under the full table and escalated under an Auto-only
    # restriction is ranked by its full-table tier; Auto tiers above it remain.
    for tier, alternatives in _ADDITIONAL_PROFILES.get(platform, {}).items():
        if any(profile.name == name for profile in alternatives):
            return TIERS.index(tier)
    for table in (profiles, PROFILE_REGISTRY[platform]):
        ranks = [i for i, tier in enumerate(TIERS) if tier in table and table[tier].name == name]
        if ranks:
            return max(ranks)
    raise ValueError(f"Unregistered profile: {name!r}")


def is_fusion_request(name):
    """Reserve the mode name, including malformed requests, from fixed-model fallback."""
    return isinstance(name, str) and re.match(r"^fusion(?:$|[^a-z0-9])", name.strip(), re.I) is not None


def _native_copilot_profile(name):
    # Short aliases from other platforms are not Copilot native model IDs.
    return (isinstance(name, str) and not is_fusion_request(name)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) is not None
            and name not in {"auto", "deterministic", "haiku", "sonnet", "opus", "delegated", "flash_lite", "flash", "pro"})


def _result(platform, tier, requested_profile, policy_path, *, decision="HOLD",
            effective_profile=None, fallback_used=False, hold_reason=None, effective_effort=None,
            account_mode="full", capability_limit=None):
    return {
        "decision": decision,
        "platform": platform,
        "tier": tier,
        "requested_profile": requested_profile,
        "effective_profile": effective_profile,
        "effective_effort": effective_effort,
        "fallback_used": fallback_used,
        "escalated": decision == "ESCALATED",
        "hold_reason": hold_reason,
        "policy_source": str(policy_path),
        "account_mode": account_mode,
        "capability_limit": capability_limit,
    }


def _select(platform, tier, requested_profile, strict_profile, available_profiles,
            escalation_from, policy_path, previous_profile=None, account_mode="full", vscode_profiles=None):
    _validate_route(platform, tier)
    _validate_account_mode(account_mode)
    profiles = _table(platform, account_mode, vscode_profiles)
    if requested_profile is not None and (
        not isinstance(requested_profile, str) or not requested_profile.strip()
    ):
        raise ValueError("requested_profile must be a non-empty profile name or None")
    if not isinstance(strict_profile, bool):
        raise ValueError("strict_profile must be a bool")
    if escalation_from is not None:
        _validate_route(platform, escalation_from)
        if (escalation_from, tier) not in (("T1", "T2"), ("T2", "T3")):
            raise ValueError("Escalation must be T1 -> T2 or T2 -> T3")
        if previous_profile is None:
            prior = profiles.get(escalation_from)
            if prior is None:
                return _result(platform, tier, requested_profile, policy_path,
                               hold_reason="no_stronger_profile_available", account_mode=account_mode)
            previous_profile = prior.name
    available = _inventory(available_profiles)
    policy_path = Path(policy_path)
    auto_only = platform == "copilot" and account_mode == "auto_only"
    unsupported_request = (auto_only and requested_profile is not None
                           and requested_profile not in _COPILOT_AUTO_PROFILES)
    capability_limit = "account_auto_only" if auto_only else None

    def hold(reason):
        return _result(platform, tier, requested_profile, policy_path, hold_reason=reason,
                       account_mode=account_mode, capability_limit=capability_limit)

    if platform == "vscode" and account_mode == "auto_only" and tier != "T0":
        return hold("vscode_auto_only_unsupported")
    if unsupported_request and strict_profile:
        return hold(f"account_auto_only_explicit_model_unsupported: {requested_profile}")
    error = _policy_error(policy_path)
    if error:
        return hold(error)
    # Owner-authorized LIVE12-R4 qualification. Keep it out of the default
    # and fallback candidates, which are keyed by native model name.
    if platform == "codex" and requested_profile == CODEX_SOL_MEDIUM_PROFILE:
        model = "gpt-6.2-sol"
        if tier != "T2" or escalation_from is not None or (available is not None and model not in available):
            return hold(f"required_profile_unavailable: {requested_profile}")
        return _result(platform, tier, requested_profile, policy_path, decision="SELECTED",
                       effective_profile=model, effective_effort="medium", account_mode=account_mode)
    # Fusion is a platform strategy. It has no implicit tier, relative strength
    # or authorization to replace a fixed model (even on a flexible request).
    if platform == "copilot" and is_fusion_request(requested_profile):
        if requested_profile not in COPILOT_FUSION_PROFILES:
            return hold("invalid_copilot_fusion_tier")
        if auto_only or tier == "T0" or previous_profile is not None:
            return hold("copilot_fusion_route_unavailable")
        if not available or requested_profile not in available:
            return hold(f"required_profile_unavailable: {requested_profile}")
        return _result(platform, tier, requested_profile, policy_path, decision="SELECTED",
                       effective_profile=requested_profile, account_mode=account_mode)
    candidates = _candidates(platform, profiles, tier)
    if auto_only and (tier != "T0" or unsupported_request):
        candidates = [p for p in candidates if p.name in _COPILOT_AUTO_PROFILES]
    if previous_profile is not None:
        previous_rank = _strength(platform, previous_profile, profiles)
        candidates = [p for p in candidates if _strength(platform, p.name, profiles) > previous_rank]
    available_candidates = [p for p in candidates if available is None or p.name in available]
    default = profiles.get(tier)
    wanted = requested_profile if requested_profile is not None else (default.name if default else None)
    selected = next((p for p in available_candidates if p.name == wanted), None)
    # Native Copilot model names are opt-in: both an explicit request and an
    # explicit inventory are required. Availability alone never changes defaults
    # or establishes an unregistered model's relative strength.
    if (selected is None and platform == "copilot" and not auto_only and requested_profile is not None
            and available is not None and wanted in available
            and _native_copilot_profile(wanted) and previous_profile is None and tier != "T0"):
        selected = AuthorizedProfile(wanted, profiles[tier].cost_rank)
    if selected is None:
        if strict_profile:
            return hold(f"required_profile_unavailable: {wanted}")
        if not available_candidates:
            return hold("no_stronger_profile_available" if escalation_from else "no_authorized_profile_available")
        selected = available_candidates[0]
    fallback = selected.name != wanted
    return _result(
        platform, tier, requested_profile, policy_path,
        decision=("FALLBACK" if unsupported_request else "ESCALATED" if escalation_from
                  else "FALLBACK" if fallback else "SELECTED"),
        effective_profile=selected.name, fallback_used=fallback, effective_effort=selected.effort,
        account_mode=account_mode,
        capability_limit="account_auto_only_fallback" if unsupported_request else capability_limit,
    )


def select_route(platform: str, tier: str, requested_profile: str | None = None,
                 strict_profile: bool = False, available_profiles: Iterable[str] | None = None,
                 escalation_from: str | None = None,
                 policy_path: str | Path = DEFAULT_POLICY_PATH,
                 account_mode: str = "full",
                 vscode_profiles: Mapping[str, str] | None = None) -> dict:
    """Select the requested authorized profile or the cheapest eligible fallback.

    Invalid platform/tier or malformed arguments raise ValueError. Policy or
    availability failures return HOLD. An explicit request cannot authorize a
    foreign or lower-tier profile, even if it appears in the inventory.
    ``escalation_from`` names the preceding task tier and compares against that
    tier's default. Use ``escalate_route`` to compare an actual prior selection.
    Copilot ``auto_only`` accounts cannot request explicit models; flexible
    requests may fall back only to authorized Auto profiles. VS Code model
    tiers require explicit platform profiles. T0 remains local.
    Codex ``sol-medium`` is an explicit T2 qualification profile. Its native
    inventory name is ``gpt-6.2-sol`` and it never uses fallback.
    """
    return _select(platform, tier, requested_profile, strict_profile, available_profiles,
                   escalation_from, policy_path, account_mode=account_mode, vscode_profiles=vscode_profiles)


def escalate_route(previous_result: Mapping, available_profiles: Iterable[str] | None = None,
                   account_mode: str = "full", *, vscode_profiles: Mapping[str, str] | None = None) -> dict:
    """Attempt one tier increase using the prior effective profile and policy.

    No stronger registered profile, T0, T3, or a previous HOLD produces HOLD.
    The policy is read again, so a removed or damaged policy revokes routing.
    Malformed prior records raise ValueError; no record is modified in place.
    A previous ``auto_only`` restriction is retained even if the caller uses
    the default ``full`` mode; escalation cannot relax account capabilities.
    """
    _validate_account_mode(account_mode)
    required = ("platform", "tier", "decision", "effective_profile", "policy_source")
    if not isinstance(previous_result, Mapping) or any(k not in previous_result for k in required):
        raise ValueError("previous_result is missing routing fields")
    platform, tier = previous_result["platform"], previous_result["tier"]
    _validate_route(platform, tier)
    previous_mode = previous_result.get("account_mode", "full")
    _validate_account_mode(previous_mode)
    previous_profiles = _table(platform, previous_mode, vscode_profiles)
    if previous_mode == "auto_only":
        account_mode = "auto_only"
    capability_limit = "account_auto_only" if platform == "copilot" and account_mode == "auto_only" else None
    decision, effective = previous_result["decision"], previous_result["effective_profile"]
    if decision not in ("SELECTED", "FALLBACK", "ESCALATED", "HOLD"):
        raise ValueError("previous_result has an invalid decision")
    source = previous_result["policy_source"]
    if not isinstance(source, str) or not source.strip():
        raise ValueError("previous_result has an invalid policy_source")
    available = _inventory(available_profiles)
    if decision == "HOLD":
        if effective is not None:
            raise ValueError("previous_result HOLD must not have an effective_profile")
    elif (platform == "copilot" and tier != "T0"
          and effective == previous_result.get("requested_profile")
          and (_native_copilot_profile(effective) or effective in COPILOT_FUSION_PROFILES)):
        # No evidence establishes a stronger replacement for an explicit native
        # model; do not silently substitute an Auto tier after its failure.
        return _result(platform, tier, None, source,
                       hold_reason=_policy_error(Path(source)) or "no_stronger_profile_available",
                       account_mode=account_mode, capability_limit=capability_limit)
    elif not isinstance(effective, str) or effective not in {p.name for p in _candidates(platform, previous_profiles, tier)}:
        raise ValueError("previous_result has an unauthorized effective_profile")
    error = _policy_error(Path(source))
    reason = error or ("previous_route_on_hold" if decision == "HOLD" else
                       "escalation_tier_limit" if tier in ("T0", "T3") else None)
    if reason:
        return _result(platform, tier, None, source, hold_reason=reason,
                       account_mode=account_mode, capability_limit=capability_limit)
    next_tier = TIERS[TIERS.index(tier) + 1]
    return _select(platform, next_tier, None, False, available, tier, source, effective,
                   account_mode=account_mode, vscode_profiles=vscode_profiles)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--list-profiles" in argv:
        listing = argparse.ArgumentParser(description="List candidate profile records.")
        listing.add_argument("--list-profiles", action="store_true", required=True)
        listing.add_argument("--platform", choices=tuple(PROFILE_REGISTRY))
        options = listing.parse_args(argv)
        print(json.dumps(profile_records(options.platform), ensure_ascii=False, sort_keys=True))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True, choices=tuple(PROFILE_REGISTRY))
    parser.add_argument("--tier", required=True, choices=TIERS)
    parser.add_argument("--requested-profile", "--profile")
    parser.add_argument("--strict-profile", action="store_true")
    parser.add_argument("--account-mode", choices=ACCOUNT_MODES, default="full")
    parser.add_argument("--available-profiles", nargs="*", default=None)
    parser.add_argument("--escalation-from", choices=TIERS)
    parser.add_argument("--vscode-profile", dest="vscode_profiles", action="append", metavar="TIER=MODEL")
    parser.add_argument("--policy-path", default=DEFAULT_POLICY_PATH, type=Path)
    args = parser.parse_args(argv)
    try:
        args.vscode_profiles = parse_vscode_profiles(args.vscode_profiles)
        result = select_route(**vars(args))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))
    return 2 if result["decision"] == "HOLD" else 0


if __name__ == "__main__":
    raise SystemExit(main())
