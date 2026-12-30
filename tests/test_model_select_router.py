"""Behavior and refusal cases from the owner-specified routing contract."""

import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from governance_tools.model_select_router import (
    COPILOT_AUTO_REGISTRY,
    DEFAULT_POLICY_PATH,
    PROFILE_REGISTRY,
    escalate_route,
    select_route,
)


ROOT = Path(__file__).resolve().parents[1]
POLICY = """# Model Routing

## Task Routing Table

| Tier | Work |
| --- | --- |
| T0 | Deterministic tools |
| T1 | Bounded summaries |
| T2 | Localized implementation |
| T3 | Ambiguous root causes |

## Replacement and hold

Use an authorized replacement; hold when no authorized route is available.
"""


@pytest.fixture
def policy(tmp_path):
    path = tmp_path / "model-routing.md"
    path.write_text(POLICY, encoding="utf-8")
    return path


def expected(policy, *, platform="codex", tier="T1", requested=None,
             effective="gpt-6-luna", decision="SELECTED", fallback=False,
             escalated=False, reason=None, account_mode="full", capability_limit=None):
    # A fixed output contract, with no selection or escalation algorithm.
    return {
        "decision": decision,
        "platform": platform,
        "tier": tier,
        "requested_profile": requested,
        "effective_profile": effective,
        "fallback_used": fallback,
        "escalated": escalated,
        "hold_reason": reason,
        "policy_source": str(policy),
        "account_mode": account_mode,
        "capability_limit": capability_limit,
        "effective_effort": registered_effort(platform, effective, account_mode),
    }


def registered_effort(platform, name, account_mode="full"):
    table = COPILOT_AUTO_REGISTRY if (platform, account_mode) == ("copilot", "auto_only") else PROFILE_REGISTRY[platform]
    return next((p.effort for p in table.values() if p.name == name), None)


@pytest.mark.parametrize("platform,tier,profile", [
    ("codex", "T0", "deterministic"),
    ("codex", "T1", "gpt-6-luna"),
    ("codex", "T2", "gpt-6.1-terra"),
    ("codex", "T3", "gpt-6.2-sol"),
    ("claude", "T0", "deterministic"),
    ("claude", "T1", "haiku"),
    ("claude", "T2", "sonnet"),
    ("claude", "T3", "opus"),
    ("copilot", "T0", "deterministic"),
    ("copilot", "T1", "claude-haiku-5.5"),
    ("copilot", "T2", "gemini-4-hydrogen"),
    ("copilot", "T3", "gemini-4-neon"),
    ("antigravity", "T0", "deterministic"),
    ("antigravity", "T1", "gemini-4-hydrogen-low"),
    ("antigravity", "T2", "gemini-4-hydrogen-medium"),
    ("antigravity", "T3", "gemini-4-hydrogen-xhigh"),
])
def test_select_route_platform_tier_defaults(policy, platform, tier, profile):
    assert select_route(platform, tier, policy_path=policy) == expected(
        policy, platform=platform, tier=tier, effective=profile,
    )


def test_registry_has_structured_profiles_and_cannot_be_modified():
    assert set(PROFILE_REGISTRY) == {"codex", "claude", "copilot", "antigravity", "vscode"}
    assert set(PROFILE_REGISTRY["vscode"]) == {"T0"}
    assert set(PROFILE_REGISTRY["codex"]) == {"T0", "T1", "T2", "T3"}
    assert PROFILE_REGISTRY["codex"]["T1"].cost_rank < PROFILE_REGISTRY["codex"]["T2"].cost_rank
    with pytest.raises(TypeError):
        PROFILE_REGISTRY["codex"]["T1"] = PROFILE_REGISTRY["codex"]["T3"]


@pytest.mark.parametrize(("profile", "model", "effort"), [
    ("sol-medium", "gpt-6.2-sol", "medium"),
    (None, "gpt-6.1-terra", "medium"),
    ("gpt-6.2-sol", "gpt-6.2-sol", "xhigh"),
])
def test_codex_t2_selects_sol_medium_only_by_explicit_alias(policy, profile, model, effort):
    route = select_route("codex", "T2", requested_profile=profile, policy_path=policy)
    assert (route["decision"], route["effective_profile"], route["effective_effort"]) == (
        "SELECTED", model, effort)
    assert route["fallback_used"] is False


@pytest.mark.parametrize(("tier", "inventory"), [
    ("T1", None), ("T3", None), ("T2", ["gpt-6.1-terra"]),
])
def test_codex_sol_medium_holds_outside_available_t2_route(policy, tier, inventory):
    route = select_route("codex", tier, "sol-medium", available_profiles=inventory, policy_path=policy)
    assert route["decision"] == "HOLD"
    assert route["effective_profile"] is None


def test_antigravity_t3_neon_alternative_and_strict_default(policy):
    hydrogen, neon = "gemini-4-hydrogen-xhigh", "gemini-4-neon-high"
    default = select_route("antigravity", "T3", policy_path=policy)
    assert (default["decision"], default["effective_profile"]) == ("SELECTED", hydrogen)
    explicit = select_route("antigravity", "T3", neon, policy_path=policy)
    assert (explicit["decision"], explicit["effective_profile"], explicit["effective_effort"]) == (
        "SELECTED", neon, None)
    fallback = select_route("antigravity", "T3", available_profiles=[neon], policy_path=policy)
    assert (fallback["decision"], fallback["effective_profile"], fallback["fallback_used"]) == (
        "FALLBACK", neon, True)
    strict = select_route("antigravity", "T3", hydrogen, True, [neon], policy_path=policy)
    assert (strict["decision"], strict["hold_reason"]) == ("HOLD", f"required_profile_unavailable: {hydrogen}")


def test_antigravity_t3_keeps_hydrogen_default_when_both_available(policy):
    hydrogen, neon = "gemini-4-hydrogen-xhigh", "gemini-4-neon-high"
    for inventory in ([hydrogen, neon], [neon, hydrogen]):
        route = select_route("antigravity", "T3", available_profiles=inventory, policy_path=policy)
        assert (route["decision"], route["effective_profile"], route["fallback_used"]) == (
            "SELECTED", hydrogen, False)
        # A lower-tier request that falls back upward still prefers Hydrogen.
        upward = select_route("antigravity", "T2", available_profiles=inventory, policy_path=policy)
        assert (upward["decision"], upward["effective_profile"]) == ("FALLBACK", hydrogen)
        escalated = select_route("antigravity", "T3", available_profiles=inventory,
                                 escalation_from="T2", policy_path=policy)
        assert (escalated["decision"], escalated["effective_profile"]) == ("ESCALATED", hydrogen)


def test_antigravity_neon_escalation_and_tier_limit(policy):
    neon = "gemini-4-neon-high"
    direct = select_route("antigravity", "T3", available_profiles=[neon],
                          escalation_from="T2", policy_path=policy)
    assert (direct["decision"], direct["effective_profile"]) == ("ESCALATED", neon)
    previous = select_route("antigravity", "T2", policy_path=policy)
    escalated = escalate_route(previous, available_profiles=[neon])
    assert (escalated["decision"], escalated["effective_profile"]) == ("ESCALATED", neon)
    assert escalate_route(escalated)["hold_reason"] == "escalation_tier_limit"
    # An alternative selected as a stronger fallback already has T3 strength.
    previous = select_route("antigravity", "T2", available_profiles=[neon], policy_path=policy)
    assert escalate_route(previous, available_profiles=[neon])["hold_reason"] == "no_stronger_profile_available"


@pytest.mark.parametrize("platform,mode,profiles,default,candidates", [
    ("codex", "full", None, "gpt-6.2-sol", {"gpt-6.2-sol"}),
    ("claude", "full", None, "opus", {"opus"}),
    ("copilot", "full", None, "gemini-4-neon", {"gemini-4-neon"}),
    ("copilot", "auto_only", None, "auto:intelligence", {"auto:intelligence"}),
    ("vscode", "full", {"T3": "model-three"}, "model-three", {"model-three"}),
])
def test_other_platform_t3_candidates_unchanged(policy, platform, mode, profiles, default, candidates):
    from governance_tools.model_select_router import _candidates, _table
    table = _table(platform, mode, profiles)
    assert {p.name for p in _candidates(platform, table, "T3")} == candidates
    route = select_route(platform, "T3", policy_path=policy, account_mode=mode, vscode_profiles=profiles)
    assert (route["decision"], route["effective_profile"]) == ("SELECTED", default)
    refused = select_route(platform, "T3", "gemini-4-neon-high", True,
                           policy_path=policy, account_mode=mode, vscode_profiles=profiles)
    assert refused["decision"] == "HOLD"


def test_profile_records_snapshot_unchanged():
    from governance_tools.model_select_router import profile_records
    encoded = json.dumps(profile_records(), sort_keys=True, ensure_ascii=True).encode()
    assert hashlib.sha256(encoded).hexdigest() == "6933b727b33a9c30fffa9bb45761e1d964ce4a1a487aec85c4bf670b798fb153"


def test_select_route_available_exact_request_is_preserved(policy):
    assert select_route("codex", "T1", "gpt-6.1-terra", True,
                        ["gpt-6-luna", "gpt-6.1-terra"], policy_path=policy) == expected(
        policy, requested="gpt-6.1-terra", effective="gpt-6.1-terra",
    )


@pytest.mark.parametrize("requested", [None, "missing", "sonnet"])
def test_select_route_unavailable_request_falls_back_upward(policy, requested):
    assert select_route("codex", "T1", requested,
                        available_profiles=["gpt-6.1-terra"], policy_path=policy) == expected(
        policy, requested=requested, effective="gpt-6.1-terra",
        decision="FALLBACK", fallback=True,
    )


@pytest.mark.parametrize("inventory", [
    ["gpt-6.1-terra", "gpt-6-luna"],
    ["gpt-6-luna", "gpt-6.1-terra", "gpt-6-luna"],
    {"gpt-6.1-terra", "gpt-6-luna"},
    ("gpt-6.1-terra", "gpt-6-luna"),
])
def test_select_route_fallback_uses_cost_order_not_inventory_order(policy, inventory):
    assert select_route("codex", "T1", "missing",
                        available_profiles=inventory, policy_path=policy) == expected(
        policy, requested="missing", decision="FALLBACK", fallback=True,
    )


def test_select_route_generator_inventory_is_supported(policy):
    result = select_route("claude", "T1", available_profiles=iter(["sonnet"]), policy_path=policy)
    assert result == expected(policy, platform="claude", effective="sonnet",
                              decision="FALLBACK", fallback=True)


@pytest.mark.parametrize("requested", [None, "missing", "sonnet"])
def test_select_route_strict_missing_request_holds_despite_fallback(policy, requested):
    wanted = "gpt-6-luna" if requested is None else requested
    assert select_route("codex", "T1", requested, True,
                        ["gpt-6.1-terra"], policy_path=policy) == expected(
        policy, requested=requested, effective=None, decision="HOLD",
        reason=f"required_profile_unavailable: {wanted}",
    )


@pytest.mark.parametrize("platform,tier,requested,inventory", [
    ("codex", "T2", None, ["gpt-6-luna"]),
    ("claude", "T3", "haiku", ["haiku"]),
    ("copilot", "T2", "auto:balance", ["auto:balance"]),
    ("antigravity", "T1", "deterministic", ["deterministic"]),
    ("codex", "T1", "sonnet", ["sonnet"]),
    ("claude", "T1", "invented", ["invented"]),
    ("codex", "T3", None, []),
])
def test_select_route_never_authorizes_foreign_or_lower_profiles(policy, platform, tier, requested, inventory):
    assert select_route(platform, tier, requested,
                        available_profiles=inventory, policy_path=policy) == expected(
        policy, platform=platform, tier=tier, requested=requested,
        effective=None, decision="HOLD", reason="no_authorized_profile_available",
    )


def test_select_route_lower_tier_request_replaced_with_authorized_profile(policy):
    assert select_route("claude", "T3", "haiku", available_profiles=["haiku", "opus"],
                        policy_path=policy) == expected(
        policy, platform="claude", tier="T3", requested="haiku", effective="opus",
        decision="FALLBACK", fallback=True,
    )


def test_select_route_empty_inventory_is_not_unspecified_availability(policy):
    assert select_route("codex", "T1", available_profiles=[], policy_path=policy) == expected(
        policy, effective=None, decision="HOLD", reason="no_authorized_profile_available",
    )


def test_select_route_t0_fallback_can_only_use_same_or_higher_authorized_profiles(policy):
    assert select_route("codex", "T0", available_profiles=["gpt-6.1-terra", "gpt-6-luna"],
                        policy_path=policy) == expected(
        policy, tier="T0", decision="FALLBACK", fallback=True,
    )


@pytest.mark.parametrize("platform,tier,message", [
    ("gemini", "T1", "Unknown platform"),
    ("CODEX", "T1", "Unknown platform"),
    (None, "T1", "Unknown platform"),
    ([], "T1", "Unknown platform"),
    ("codex", "T4", "Unknown tier"),
    ("codex", "t1", "Unknown tier"),
    ("codex", 1, "Unknown tier"),
    ("codex", None, "Unknown tier"),
])
def test_select_route_invalid_platform_or_tier_raises_even_without_policy(tmp_path, platform, tier, message):
    with pytest.raises(ValueError, match=message):
        select_route(platform, tier, policy_path=tmp_path / "absent.md")


@pytest.mark.parametrize("kwargs,message", [
    ({"requested_profile": ""}, "requested_profile"),
    ({"requested_profile": "  "}, "requested_profile"),
    ({"requested_profile": []}, "requested_profile"),
    ({"strict_profile": "false"}, "strict_profile"),
    ({"strict_profile": 1}, "strict_profile"),
    ({"available_profiles": "gpt-6-luna"}, "available_profiles"),
    ({"available_profiles": b"gpt-6-luna"}, "available_profiles"),
    ({"available_profiles": 42}, "available_profiles"),
    ({"available_profiles": [None]}, "available_profiles"),
    ({"available_profiles": [[]]}, "available_profiles"),
    ({"available_profiles": [""]}, "available_profiles"),
])
def test_select_route_malformed_arguments_raise(policy, kwargs, message):
    with pytest.raises(ValueError, match=message):
        select_route("codex", "T1", policy_path=policy, **kwargs)


@pytest.mark.parametrize("text,reason", [
    ("", "policy_missing_section: Task Routing Table"),
    ("# Notes\nTask Routing Table\nReplacement and hold", "policy_missing_section: Task Routing Table"),
    ("## Replacement and hold\nHold.", "policy_missing_section: Task Routing Table"),
    ("## Task Routing Table\nT1 summary.", "policy_missing_section: Replacement and hold"),
    ("## Task Routing Table\n\n## Replacement and hold\nHold.", "policy_empty_section: Task Routing Table"),
    ("## Task Routing Table\nTable.\n## Replacement and hold\n", "policy_empty_section: Replacement and hold"),
    ("```md\n" + POLICY + "```", "policy_missing_section: Task Routing Table"),
    ("~~~~md\n" + POLICY + "~~~~", "policy_missing_section: Task Routing Table"),
    ("<!--\n" + POLICY + "-->", "policy_missing_section: Task Routing Table"),
    ("    ## Task Routing Table\nTable.\n## Replacement and hold\nHold.", "policy_missing_section: Task Routing Table"),
    ("## Task Routing Table\n<!-- hidden -->\n## Replacement and hold\nHold.", "policy_empty_section: Task Routing Table"),
    (POLICY + "\n## Replacement and hold\nOther rules.", "policy_duplicate_section"),
])
def test_select_route_incomplete_or_inert_policy_holds(policy, text, reason):
    policy.write_text(text, encoding="utf-8")
    assert select_route("codex", "T1", policy_path=policy) == expected(
        policy, effective=None, decision="HOLD", reason=reason,
    )


@pytest.mark.parametrize("kind", ["missing", "directory", "invalid_utf8", "unreadable"])
def test_select_route_unreadable_policy_holds_without_substitution(policy, tmp_path, kind):
    if kind == "missing":
        policy = tmp_path / "absent.md"
    elif kind == "directory":
        policy = tmp_path
    elif kind == "invalid_utf8":
        policy.write_bytes(b"\xff\xfe")
    if kind == "unreadable":
        with patch.object(Path, "read_text", side_effect=PermissionError):
            result = select_route("codex", "T1", policy_path=policy)
    else:
        result = select_route("codex", "T1", policy_path=policy)
    assert result == expected(policy, effective=None, decision="HOLD", reason="policy_unreadable")


def test_select_route_bom_crlf_and_markdown_heading_case_are_supported(policy):
    text = POLICY.replace("Task Routing Table", "TASK ROUTING TABLE ###")
    policy.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
    assert select_route("codex", "T1", policy_path=policy) == expected(policy)


def test_select_route_reads_policy_each_time_and_does_not_use_cached_authority(policy):
    assert select_route("codex", "T1", policy_path=policy)["decision"] == "SELECTED"
    policy.write_text("# Revoked", encoding="utf-8")
    assert select_route("codex", "T1", policy_path=policy) == expected(
        policy, effective=None, decision="HOLD", reason="policy_missing_section: Task Routing Table",
    )


def test_select_route_markdown_cannot_add_an_authorized_profile(policy):
    policy.write_text(POLICY + "\n## Registry\ncodex T3: invented\n", encoding="utf-8")
    assert select_route("codex", "T3", "invented", True, ["invented"], policy_path=policy) == expected(
        policy, tier="T3", requested="invented", effective=None, decision="HOLD",
        reason="required_profile_unavailable: invented",
    )


def test_select_route_default_policy_is_repo_relative_not_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert DEFAULT_POLICY_PATH == ROOT / ".agent" / "model-routing.md"
    assert select_route("codex", "T1") == expected(DEFAULT_POLICY_PATH)


@pytest.mark.parametrize("platform,profile", [
    ("codex", "gpt-6.1-terra"), ("claude", "sonnet"), ("copilot", "gemini-4-hydrogen"),
])
def test_escalate_route_t1_to_t2_selects_stronger_profile(policy, platform, profile):
    previous = select_route(platform, "T1", policy_path=policy)
    before = copy.deepcopy(previous)
    inventory = [profile]
    assert escalate_route(previous, inventory) == expected(
        policy, platform=platform, tier="T2", effective=profile,
        decision="ESCALATED", escalated=True,
    )
    assert previous == before
    assert inventory == [profile]


def test_select_route_explicit_escalation_marks_decision_and_flags(policy):
    assert select_route("codex", "T2", escalation_from="T1", policy_path=policy) == expected(
        policy, tier="T2", effective="gpt-6.1-terra", decision="ESCALATED", escalated=True,
    )


def test_select_route_escalation_with_unavailable_request_records_fallback(policy):
    assert select_route("codex", "T2", "missing", escalation_from="T1", policy_path=policy) == expected(
        policy, tier="T2", requested="missing", effective="gpt-6.1-terra",
        decision="ESCALATED", fallback=True, escalated=True,
    )


def test_select_route_escalation_does_not_override_strict_request(policy):
    assert select_route("codex", "T2", "missing", True, escalation_from="T1", policy_path=policy) == expected(
        policy, tier="T2", requested="missing", effective=None, decision="HOLD",
        reason="required_profile_unavailable: missing",
    )


@pytest.mark.parametrize("tier,source", [("T1", "T0"), ("T3", "T1"), ("T1", "T2"), ("T2", "T2"), ("T2", "T4")])
def test_select_route_escalation_cannot_skip_repeat_or_lower_tier(policy, tier, source):
    with pytest.raises(ValueError):
        select_route("codex", tier, escalation_from=source, policy_path=policy)


@pytest.mark.parametrize("platform,tier,inventory,reason", [
    ("codex", "T1", [], "no_stronger_profile_available"),
    ("claude", "T1", ["haiku"], "no_stronger_profile_available"),
    ("copilot", "T1", ["sonnet"], "no_stronger_profile_available"),
    ("codex", "T2", ["gpt-6.1-terra"], "no_stronger_profile_available"),
    ("claude", "T2", ["sonnet"], "no_stronger_profile_available"),
    ("copilot", "T2", ["auto:intelligence"], "no_stronger_profile_available"),
    ("antigravity", "T1", ["gemini-4-hydrogen-low"], "no_stronger_profile_available"),
    ("codex", "T3", None, "escalation_tier_limit"),
    ("antigravity", "T0", None, "escalation_tier_limit"),
])
def test_escalate_route_without_stronger_profile_holds(policy, platform, tier, inventory, reason):
    previous = select_route(platform, tier, policy_path=policy)
    target = {"T1": "T2", "T2": "T3"}.get(tier, tier)
    assert escalate_route(previous, inventory) == expected(
        policy, platform=platform, tier=target, effective=None, decision="HOLD", reason=reason,
    )


def test_escalate_route_compares_actual_fallback_instead_of_tier_default(policy):
    previous = select_route("codex", "T1", available_profiles=["gpt-6.1-terra"], policy_path=policy)
    assert previous["decision"] == "FALLBACK"
    assert escalate_route(previous, ["gpt-6-luna", "gpt-6.1-terra"]) == expected(
        policy, tier="T2", effective=None, decision="HOLD", reason="no_stronger_profile_available",
    )


def test_escalate_route_sequence_stops_after_stronger_profile_is_exhausted(policy):
    first = select_route("codex", "T1", policy_path=policy)
    second = escalate_route(first)
    third = escalate_route(second)
    assert second["decision"] == "ESCALATED" and second["effective_profile"] == "gpt-6.1-terra"
    assert third == expected(policy, tier="T3", effective="gpt-6.2-sol", decision="ESCALATED",
                             escalated=True)
    assert escalate_route(third) == expected(
        policy, tier="T3", effective=None, decision="HOLD", reason="escalation_tier_limit",
    )
    exhausted = escalate_route(second, ["gpt-6.1-terra"])
    assert exhausted == expected(policy, tier="T3", effective=None, decision="HOLD",
                                 reason="no_stronger_profile_available")
    assert escalate_route(exhausted) == expected(
        policy, tier="T3", effective=None, decision="HOLD", reason="previous_route_on_hold",
    )


def test_escalate_route_cannot_resume_previous_hold_even_if_inventory_recovers(policy):
    previous = select_route("codex", "T1", available_profiles=[], policy_path=policy)
    assert escalate_route(previous, ["gpt-6.1-terra"]) == expected(
        policy, effective=None, decision="HOLD", reason="previous_route_on_hold",
    )


def test_escalate_route_rechecks_previous_policy_source(policy):
    previous = select_route("codex", "T1", policy_path=policy)
    policy.unlink()
    assert escalate_route(previous) == expected(
        policy, effective=None, decision="HOLD", reason="policy_unreadable",
    )


@pytest.mark.parametrize("previous", [None, [], {}, {"platform": "codex"}])
def test_escalate_route_malformed_previous_record_raises(previous):
    with pytest.raises(ValueError, match="missing routing fields"):
        escalate_route(previous)


@pytest.mark.parametrize("field,value", [
    ("platform", "unknown"), ("tier", "T4"), ("decision", "SUCCESS"),
    ("effective_profile", "sonnet"), ("effective_profile", None), ("effective_profile", []),
    ("policy_source", None), ("policy_source", ""),
])
def test_escalate_route_invalid_previous_fields_raise(policy, field, value):
    previous = select_route("codex", "T1", policy_path=policy)
    previous[field] = value
    with pytest.raises(ValueError):
        escalate_route(previous)


def test_escalate_route_contradictory_hold_record_raises(policy):
    previous = select_route("codex", "T1", policy_path=policy)
    previous["decision"] = "HOLD"
    with pytest.raises(ValueError, match="HOLD must not have an effective_profile"):
        escalate_route(previous)


def test_select_route_result_and_inventory_do_not_leak_mutable_state(policy):
    inventory = ["gpt-6-luna", "gpt-6.1-terra"]
    first = select_route("codex", "T1", available_profiles=inventory, policy_path=policy)
    first["effective_profile"] = "tampered"
    assert inventory == ["gpt-6-luna", "gpt-6.1-terra"]
    assert select_route("codex", "T1", available_profiles=inventory, policy_path=policy) == expected(policy)


def run_cli(*args, cwd=ROOT):
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-B", "-m", "governance_tools.model_select_router", *args],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
    )


@pytest.mark.parametrize("args,wanted", [
    ([], {"decision": "SELECTED", "effective_profile": "gpt-6-luna", "fallback_used": False, "escalated": False}),
    (["--available-profiles", "gpt-6.1-terra"], {"decision": "FALLBACK", "effective_profile": "gpt-6.1-terra", "fallback_used": True, "escalated": False}),
    (["--tier", "T2", "--escalation-from", "T1"], {"decision": "ESCALATED", "effective_profile": "gpt-6.1-terra", "fallback_used": False, "escalated": True}),
    (["--requested-profile", "missing", "--strict-profile"], {"decision": "HOLD", "effective_profile": None, "fallback_used": False, "escalated": False}),
    (["--available-profiles"], {"decision": "HOLD", "effective_profile": None, "fallback_used": False, "escalated": False}),
])
def test_cli_json_and_exit_status_for_all_decisions(policy, args, wanted):
    result = run_cli("--platform", "codex", "--tier", "T1", "--policy-path", str(policy), *args)
    assert result.returncode == (2 if wanted["decision"] == "HOLD" else 0)
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert {key: payload[key] for key in wanted} == wanted
    assert set(payload) == set(expected(policy))
    assert payload["policy_source"] == str(policy)
    assert len(result.stdout.splitlines()) == 1


def test_cli_missing_policy_prints_hold_json_with_exit_two(tmp_path):
    missing = tmp_path / "missing.md"
    result = run_cli("--platform", "codex", "--tier", "T1", "--policy-path", str(missing))
    assert result.returncode == 2
    assert json.loads(result.stdout) == expected(missing, effective=None, decision="HOLD", reason="policy_unreadable")


def test_cli_default_policy_works_from_another_directory(tmp_path):
    result = run_cli("--platform", "claude", "--tier", "T1", cwd=tmp_path)
    assert result.returncode == 0
    assert json.loads(result.stdout) == expected(DEFAULT_POLICY_PATH, platform="claude", effective="haiku")


@pytest.mark.parametrize("args", [
    [], ["--platform", "unknown", "--tier", "T1"],
    ["--platform", "codex", "--tier", "T4"],
    ["--platform", "codex", "--tier", "T3", "--escalation-from", "T1"],
])
def test_cli_bad_arguments_exit_two_without_success_json(args):
    result = run_cli(*args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "error:" in result.stderr


@pytest.mark.parametrize("tier,profile,allowed", [
    ("T0", "deterministic", True),
    ("T1", "gemini-4-hydrogen-low", True), ("T1", "gemini-4-hydrogen-medium", True), ("T1", "gemini-4-hydrogen-xhigh", True),
    ("T2", "gemini-4-hydrogen-low", False), ("T2", "gemini-4-hydrogen-medium", True), ("T2", "gemini-4-hydrogen-xhigh", True),
    ("T3", "gemini-4-hydrogen-low", False), ("T3", "gemini-4-hydrogen-medium", False), ("T3", "gemini-4-hydrogen-xhigh", True),
    ("T1", "delegated", False), ("T1", "sonnet", False),
])
def test_antigravity_native_profile_authorization_matrix(policy, tier, profile, allowed):
    route = select_route("antigravity", tier, requested_profile=profile, strict_profile=True,
                         available_profiles=[profile], policy_path=policy)
    assert route["decision"] == ("SELECTED" if allowed else "HOLD")
    assert route["effective_profile"] == (profile if allowed else None)
    assert route["hold_reason"] == (None if allowed else f"required_profile_unavailable: {profile}")


@pytest.mark.parametrize("tier,inventory,profile", [
    ("T1", ["gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-low"], "gemini-4-hydrogen-low"),
    ("T1", ["gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-medium"], "gemini-4-hydrogen-medium"), ("T1", ["gemini-4-hydrogen-xhigh"], "gemini-4-hydrogen-xhigh"),
    ("T2", ["gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-low", "gemini-4-hydrogen-medium"], "gemini-4-hydrogen-medium"), ("T2", ["gemini-4-hydrogen-xhigh"], "gemini-4-hydrogen-xhigh"),
    ("T3", ["gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"], "gemini-4-hydrogen-xhigh"),
])
def test_antigravity_uses_cheapest_native_profile_at_or_above_tier(policy, tier, inventory, profile):
    route = select_route("antigravity", tier, available_profiles=inventory, policy_path=policy)
    assert route["effective_profile"] == profile
    assert route["fallback_used"] == (profile != PROFILE_REGISTRY["antigravity"][tier].name)


def test_antigravity_escalates_flash_lite_to_flash_to_pro_then_holds(policy):
    first = select_route("antigravity", "T1", policy_path=policy)
    second = escalate_route(first)
    third = escalate_route(second)
    assert [route["effective_profile"] for route in (first, second, third)] == ["gemini-4-hydrogen-low", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"]
    assert [route["tier"] for route in (first, second, third)] == ["T1", "T2", "T3"]
    assert [route["decision"] for route in (first, second, third)] == ["SELECTED", "ESCALATED", "ESCALATED"]
    assert escalate_route(third)["hold_reason"] == "escalation_tier_limit"


@pytest.mark.parametrize("profile,next_profile", [("gemini-4-hydrogen-medium", "gemini-4-hydrogen-xhigh"), ("gemini-4-hydrogen-xhigh", None)])
def test_antigravity_escalation_compares_actual_explicit_native_profile(policy, profile, next_profile):
    first = select_route("antigravity", "T1", requested_profile=profile, policy_path=policy)
    second = escalate_route(first)
    assert second["effective_profile"] == next_profile
    assert second["decision"] == ("ESCALATED" if next_profile else "HOLD")
    if next_profile is None:
        assert second["hold_reason"] == "no_stronger_profile_available"


@pytest.mark.parametrize("profile", ["gpt-6-luna", "claude-sonnet-5", "mai-code-2-flash"])
@pytest.mark.parametrize("tier", ["T1", "T2", "T3"])
def test_copilot_explicit_native_model_requires_request_and_inventory(policy, profile, tier):
    route = select_route("copilot", tier, requested_profile=profile, strict_profile=True,
                         available_profiles=[profile], policy_path=policy)
    assert route["decision"] == "SELECTED" and route["effective_profile"] == profile
    assert select_route("copilot", tier, available_profiles=[profile], policy_path=policy)["decision"] == "HOLD"
    assert select_route("copilot", tier, requested_profile=profile, strict_profile=True,
                        policy_path=policy)["decision"] == "HOLD"
    assert escalate_route(route)["hold_reason"] == "no_stronger_profile_available"


def test_fusion_is_never_an_implicit_model_fallback_or_escalation(policy):
    profile = "fusion:high"
    options = dict(available_profiles=[profile], policy_path=policy)
    route = select_route("copilot", "T2", requested_profile=profile, **options)
    assert route["effective_profile"] == profile and route["effective_effort"] is None
    assert escalate_route(route)["hold_reason"] == "no_stronger_profile_available"
    assert select_route("copilot", "T2", **options)["decision"] == "HOLD"
    assert select_route("copilot", "T0", requested_profile=profile, **options)["decision"] == "HOLD"
    assert select_route("copilot", "T2", requested_profile=profile, escalation_from="T1",
                        **options)["decision"] == "HOLD"
    for name in ("fusion", "fusion:fast", "fusion:", "fusion:High", "fusion-high", "FUSION"):
        route = select_route("copilot", "T2", requested_profile=name, policy_path=policy,
                             available_profiles=[name, "gemini-4-hydrogen"])
        assert route["hold_reason"] == "invalid_copilot_fusion_tier"


@pytest.mark.parametrize("profile", ["auto", "auto:efficiency", "--model=other", "model with spaces", "deterministic", "flash_lite"])
def test_copilot_native_inventory_cannot_authorize_policy_markers_or_invalid_names(policy, profile):
    route = select_route("copilot", "T1", requested_profile=profile, strict_profile=True,
                         available_profiles=[profile], policy_path=policy)
    assert route["decision"] == "HOLD" and route["effective_profile"] is None


@pytest.mark.parametrize("profile", [
    "gpt-6-luna", "claude-sonnet-5", "mai-code-2-flash", "unknown",
    "auto", "auto:efficiency", "deterministic", "model with spaces",
])
@pytest.mark.parametrize("tier", ["T0", "T1", "T2", "T3"])
def test_auto_only_strict_non_auto_request_holds_even_when_inventory_contains_it(policy, profile, tier):
    route = select_route("copilot", tier, requested_profile=profile, strict_profile=True,
                         available_profiles=[profile, "auto:balance", "auto:intelligence"],
                         policy_path=policy, account_mode="auto_only")
    assert route == expected(
        policy, platform="copilot", tier=tier, requested=profile, effective=None, decision="HOLD",
        reason=f"account_auto_only_explicit_model_unsupported: {profile}",
        account_mode="auto_only", capability_limit="account_auto_only",
    )


@pytest.mark.parametrize("tier,inventory,profile", [
    ("T0", ["gpt-6-luna", "deterministic", "auto:balance"], "auto:balance"),
    ("T1", None, "auto:balance"),
    ("T1", ["gpt-6-luna", "auto:balance", "auto:intelligence"], "auto:balance"),
    ("T1", ["gpt-6-luna", "auto:intelligence"], "auto:intelligence"),
    ("T2", ["gpt-6-luna", "auto:balance", "auto:intelligence"], "auto:intelligence"),
    ("T3", ["gpt-6-luna", "auto:intelligence"], "auto:intelligence"),
])
def test_auto_only_flexible_non_auto_request_falls_back_only_to_authorized_auto(policy, tier, inventory, profile):
    route = select_route("copilot", tier, "gpt-6-luna", available_profiles=inventory,
                         policy_path=policy, account_mode="auto_only")
    assert route == expected(
        policy, platform="copilot", tier=tier, requested="gpt-6-luna", effective=profile,
        decision="FALLBACK", fallback=True,
        account_mode="auto_only", capability_limit="account_auto_only_fallback",
    )


@pytest.mark.parametrize("tier,inventory", [
    ("T0", ["deterministic", "gpt-6-luna"]), ("T1", []), ("T1", ["gpt-6-luna"]),
    ("T2", ["gpt-6-luna", "auto:balance"]), ("T3", ["auto:efficiency", "gpt-6-luna"]),
])
def test_auto_only_flexible_request_holds_without_eligible_auto(policy, tier, inventory):
    route = select_route("copilot", tier, "gpt-6-luna", available_profiles=inventory,
                         policy_path=policy, account_mode="auto_only")
    assert route == expected(
        policy, platform="copilot", tier=tier, requested="gpt-6-luna", effective=None,
        decision="HOLD", reason="no_authorized_profile_available",
        account_mode="auto_only", capability_limit="account_auto_only",
    )


@pytest.mark.parametrize("tier,source,decision", [("T2", "T1", "FALLBACK"), ("T3", "T2", "HOLD")])
def test_auto_only_direct_escalation_cannot_authorize_explicit_request(policy, tier, source, decision):
    route = select_route("copilot", tier, "gpt-6-luna", escalation_from=source,
                         available_profiles=["gpt-6-luna", "auto:balance", "auto:intelligence"],
                         policy_path=policy, account_mode="auto_only")
    assert route["decision"] == decision
    assert route["effective_profile"] == ("auto:intelligence" if decision == "FALLBACK" else None)
    assert route["fallback_used"] is (decision == "FALLBACK")
    assert route["capability_limit"] == ("account_auto_only_fallback" if decision == "FALLBACK" else "account_auto_only")


@pytest.mark.parametrize("tier,profile", [
    ("T0", "deterministic"), ("T1", "auto:balance"),
    ("T2", "auto:intelligence"), ("T3", "auto:intelligence"),
])
@pytest.mark.parametrize("strict", [False, True])
def test_auto_only_default_selection_respects_tier_and_preserves_local_t0(policy, tier, profile, strict):
    route = select_route("copilot", tier, strict_profile=strict, policy_path=policy, account_mode="auto_only")
    assert route == expected(
        policy, platform="copilot", tier=tier, effective=profile,
        account_mode="auto_only", capability_limit="account_auto_only",
    )


@pytest.mark.parametrize("profile,tier,decision,effective", [
    ("auto:balance", "T1", "SELECTED", "auto:balance"),
    ("auto:intelligence", "T1", "SELECTED", "auto:intelligence"),
    ("auto:intelligence", "T2", "SELECTED", "auto:intelligence"),
    ("auto:balance", "T2", "HOLD", None),
])
def test_auto_only_explicit_auto_request_still_obeys_strict_tier_rules(policy, profile, tier, decision, effective):
    route = select_route("copilot", tier, profile, True, [profile], policy_path=policy, account_mode="auto_only")
    assert route["decision"] == decision and route["effective_profile"] == effective
    assert route["hold_reason"] == (f"required_profile_unavailable: {profile}" if decision == "HOLD" else None)
    assert route["capability_limit"] == "account_auto_only"


@pytest.mark.parametrize("mode", ["full", "auto_only"])
def test_auto_only_escalation_preserves_restriction_and_stops_after_intelligence(policy, mode):
    first = select_route("copilot", "T1", policy_path=policy, account_mode="auto_only")
    before = copy.deepcopy(first)
    second = escalate_route(first, account_mode=mode)
    third = escalate_route(second)
    fourth = escalate_route(third, ["gpt-6-luna", "auto:intelligence"])
    assert first == before
    assert second == expected(
        policy, platform="copilot", tier="T2", effective="auto:intelligence", decision="ESCALATED",
        escalated=True, account_mode="auto_only", capability_limit="account_auto_only",
    )
    assert third == expected(
        policy, platform="copilot", tier="T3", effective=None, decision="HOLD",
        reason="no_stronger_profile_available", account_mode="auto_only", capability_limit="account_auto_only",
    )
    assert fourth["hold_reason"] == "previous_route_on_hold" and fourth["effective_profile"] is None
    assert fourth["account_mode"] == "auto_only" and fourth["capability_limit"] == "account_auto_only"


@pytest.mark.parametrize("inventory", [[], ["auto:balance"], ["gpt-6-luna", "auto:balance"]])
def test_auto_only_escalation_cannot_use_explicit_models_when_stronger_auto_missing(policy, inventory):
    first = select_route("copilot", "T1", policy_path=policy, account_mode="auto_only")
    route = escalate_route(first, inventory)
    assert route["decision"] == "HOLD" and route["effective_profile"] is None
    assert route["hold_reason"] == "no_stronger_profile_available"
    assert route["capability_limit"] == "account_auto_only"


def test_auto_only_escalation_compares_actual_fallback_and_rechecks_policy(policy):
    first = select_route("copilot", "T1", "gpt-6-luna", available_profiles=["auto:intelligence"],
                         policy_path=policy, account_mode="auto_only")
    assert first["capability_limit"] == "account_auto_only_fallback"
    assert escalate_route(first)["hold_reason"] == "no_stronger_profile_available"
    policy.write_text("revoked", encoding="utf-8")
    route = escalate_route(first)
    assert route["decision"] == "HOLD" and route["hold_reason"].startswith("policy_")
    assert route["capability_limit"] == "account_auto_only"


def test_escalate_auto_only_can_restrict_legacy_full_route_without_relaxing_it(policy):
    first = select_route("copilot", "T1", policy_path=policy)
    del first["account_mode"]
    assert escalate_route(first, account_mode="auto_only")["account_mode"] == "auto_only"
    assert escalate_route(first)["capability_limit"] is None


@pytest.mark.parametrize("mode", ["unknown", "AUTO_ONLY", "", None, False, 1, [], {}])
def test_invalid_account_mode_raises_for_selection_and_escalation_even_without_policy(policy, tmp_path, mode):
    first = select_route("copilot", "T1", policy_path=policy)
    with pytest.raises(ValueError, match="account_mode"):
        select_route("copilot", "T1", policy_path=tmp_path / "absent", account_mode=mode)
    with pytest.raises(ValueError, match="account_mode"):
        escalate_route(first, account_mode=mode)
    first["account_mode"] = mode
    with pytest.raises(ValueError, match="account_mode"):
        escalate_route(first, account_mode="auto_only")


@pytest.mark.parametrize("platform,profile", [("codex", "gpt-6-luna"), ("claude", "haiku"), ("antigravity", "gemini-4-hydrogen-low")])
def test_auto_only_capability_restriction_is_copilot_specific(policy, platform, profile):
    route = select_route(platform, "T1", profile, True, [profile], policy_path=policy, account_mode="auto_only")
    assert route["decision"] == "SELECTED" and route["effective_profile"] == profile
    assert route["capability_limit"] is None


def test_full_mode_remains_default_and_allows_explicit_copilot_model(policy):
    args = dict(requested_profile="gpt-6-luna", strict_profile=True,
                available_profiles=["gpt-6-luna"], policy_path=policy)
    implicit = select_route("copilot", "T1", **args)
    assert implicit == select_route("copilot", "T1", account_mode="full", **args)
    assert implicit["effective_profile"] == "gpt-6-luna" and implicit["capability_limit"] is None


@pytest.mark.parametrize("strict,decision,profile,capability,exit_code", [
    (True, "HOLD", None, "account_auto_only", 2),
    (False, "FALLBACK", "auto:balance", "account_auto_only_fallback", 0),
])
def test_cli_auto_only_strict_hold_or_flexible_fallback(policy, strict, decision, profile, capability, exit_code):
    result = run_cli("--platform", "copilot", "--tier", "T1", "--account-mode", "auto_only",
                     "--policy-path", str(policy), "--requested-profile", "gpt-6-luna",
                     "--available-profiles", "gpt-6-luna", "auto:balance", *(["--strict-profile"] if strict else []))
    route = json.loads(result.stdout)
    assert result.returncode == exit_code and result.stderr == ""
    assert route["decision"] == decision and route["effective_profile"] == profile
    assert route["capability_limit"] == capability and route["account_mode"] == "auto_only"


def test_cli_invalid_account_mode_has_no_route_json():
    result = run_cli("--platform", "copilot", "--tier", "T1", "--account-mode", "unknown")
    assert result.returncode == 2 and result.stdout == "" and "invalid choice" in result.stderr


# --- Candidate profile registry (MS-D03a) -----------------------------------

from governance_tools.model_select_router import (  # noqa: E402
    ANTIGRAVITY_SUBAGENT_ALIASES,
    PROFILE_CANDIDATES,
    TIERS,
    main as router_main,
    profile_records,
)

_FIELDS = ("platform", "model_id", "tier", "effort", "roles", "availability", "cost",
           "fallback", "evidence", "last_verified", "status")


def test_candidate_records_carry_every_registry_field():
    assert PROFILE_CANDIDATES
    for record in PROFILE_CANDIDATES:
        assert record.platform in PROFILE_REGISTRY and record.tier in TIERS[1:]
        assert record.status in {"candidate", "qualified", "unavailable"}
        assert len(record.last_verified) == 10 and record.last_verified[4] == "-"
        for field in _FIELDS:
            value = getattr(record, field)
            assert value and (field != "roles" or all(isinstance(r, str) and r for r in value)), field


def test_every_platform_has_a_candidate_for_each_model_tier():
    for platform in PROFILE_REGISTRY.keys() - {"vscode"}:
        tiers = {r.tier for r in PROFILE_CANDIDATES if r.platform == platform and r.status in {"candidate", "qualified"}}
        assert tiers == {"T1", "T2", "T3"}, platform


def test_candidates_do_not_change_authorized_defaults(policy):
    # A candidate model is not selectable through the default route.
    for record in PROFILE_CANDIDATES:
        route = select_route(record.platform, record.tier, policy_path=policy)
        assert route["effective_profile"] == PROFILE_REGISTRY[record.platform][record.tier].name


def test_policy_document_mirrors_candidate_records():
    text = DEFAULT_POLICY_PATH.read_text(encoding="utf-8")
    for r in PROFILE_CANDIDATES:
        row = "| " + " | ".join([r.platform, f"`{r.model_id}`", r.tier, r.effort, ", ".join(r.roles),
                                 r.availability, r.cost, r.fallback, r.evidence, r.last_verified,
                                 r.status]) + " |"
        assert row in text, row
    assert sum(text.count(f"| {s} |") for s in ("candidate", "qualified", "unavailable")) == len(PROFILE_CANDIDATES)


def test_antigravity_aliases_cannot_satisfy_a_t3_profile():
    assert set(ANTIGRAVITY_SUBAGENT_ALIASES) == {"flash_lite", "flash", "pro"}
    for model in ANTIGRAVITY_SUBAGENT_ALIASES.values():
        assert not any(strong in model for strong in ("neon", "carbon", "opus"))
    t3 = [r.model_id for r in PROFILE_CANDIDATES if r.platform == "antigravity" and r.tier == "T3"]
    assert t3 and not set(t3) & set(ANTIGRAVITY_SUBAGENT_ALIASES)


def test_list_profiles_cli_filters_by_platform(capsys):
    assert router_main(["--list-profiles", "--platform", "claude"]) == 0
    records = json.loads(capsys.readouterr().out)
    assert records == profile_records("claude") and {r["platform"] for r in records} == {"claude"}
    assert profile_records("vscode") == []
    with pytest.raises(ValueError):
        profile_records("unknown-platform")


def test_vscode_route_requires_explicit_tier_profiles_and_native_inventory(policy):
    profiles = {"T1": "model-one", "T2": "model-two"}
    assert select_route("vscode", "T1", policy_path=policy)["hold_reason"] == "no_authorized_profile_available"
    route = select_route("vscode", "T1", policy_path=policy, vscode_profiles=profiles)
    assert (route["decision"], route["effective_profile"]) == ("SELECTED", "model-one")
    replacement = escalate_route(route, vscode_profiles=profiles)
    assert (replacement["tier"], replacement["effective_profile"]) == ("T2", "model-two")
    refused = escalate_route(route, vscode_profiles=profiles, available_profiles=["model-one"])
    assert refused["hold_reason"] == "no_stronger_profile_available"
    unapproved = select_route("vscode", "T1", requested_profile="different-model", strict_profile=True,
                              available_profiles=["different-model"], policy_path=policy, vscode_profiles=profiles)
    assert unapproved["hold_reason"] == "required_profile_unavailable: different-model"


@pytest.mark.parametrize("profiles", [
    {"T0": "unapproved"}, {"T1": "auto"}, {"T1": "auto:balance"}, {"T1": "deterministic"},
    {"T1": "same", "T2": "SAME"}, ["model-one"],
])
def test_vscode_route_rejects_invalid_explicit_platform_profiles(policy, profiles):
    with pytest.raises(ValueError, match="vscode_profiles"):
        select_route("vscode", "T1", policy_path=policy, vscode_profiles=profiles)


def test_vscode_profile_config_does_not_relax_account_or_change_other_platforms(policy):
    profiles = {"T1": "model-one"}
    held = select_route("vscode", "T1", policy_path=policy, vscode_profiles=profiles, account_mode="auto_only")
    assert held["hold_reason"] == "vscode_auto_only_unsupported"
    with pytest.raises(ValueError, match="requires platform vscode"):
        select_route("copilot", "T1", policy_path=policy, vscode_profiles=profiles)


@pytest.mark.parametrize("name", ["AUTO", "Auto", "auto"])
def test_vscode_profile_rejects_auto_case_insensitively(policy, name):
    with pytest.raises(ValueError, match="distinct concrete native models"):
        select_route("vscode", "T1", policy_path=policy, vscode_profiles={"T1": name})
