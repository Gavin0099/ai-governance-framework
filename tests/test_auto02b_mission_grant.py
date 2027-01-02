"""AUTO-02a §2.1–2.8 and §3: grant checks, default-old and dispatch boundary."""
from datetime import datetime, timezone
import hashlib
import json
from uuid import UUID

import pytest

from governance_tools import mission_grant as grant, orchestrator_status as status, plan_current_state as current
from tests.test_auto01b_admission_scope import scope_plan
from tests.test_plan_current_state import plan


NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
FENCE = "```"


def budget(limit=20, unit="tokens"):
    return {"unit": unit, "limit": limit, "unknown": "hold"}


def usage(used=0, unit="tokens"):
    return {"unit": unit, "used": used, "complete": True, "evidence_ref": "fixture:existing-budget-record"}


def slice_spec(identifier="a"):
    return {
        "slice_id": identifier, "priority": 1, "dependencies": [], "repository": "owner/repo",
        "allowed_paths": ["out/"], "forbidden_operations": [],
        "allowed_operations": ["implement_patch", "test_candidate", "review_candidate", "read_git_head",
                               "commit", "push_own_branch", "create_pr", "repair", "retry"],
        "conditions": {key: ["Controller verifies " + key]
                       for key in ("implementation", "test", "independent_review", "acceptance")},
        "repairs": {"allowed": True, "max_retries": 2},
        "permissions": {"commit": True, "push_own_branch": True, "create_pr": True}, "budget": budget(),
    }


def specification():
    return {
        "mission_id": "M-test", "owner_statement": "fixture:owner-exact-bytes-approval",
        "issued_at": "2026-12-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z",
        "slices": [slice_spec()], "tools": ["git", "python"],
        "models": [{"model": "primary", "capabilities": ["code", "read"]},
                   {"model": "fallback", "capabilities": ["code", "read"]}],
        "fallback": {"models": ["fallback"], "tools": ["git", "python"]},
        "mission_budget": budget(100),
        "lifecycle": {key: ["Controller verifies " + key] for key in ("stop", "revocation", "resume", "local_hold")},
    }


def encode(spec):
    return (f"## mission grant\n\n{FENCE}json\n" + json.dumps(spec) + f"\n{FENCE}\n").encode()


def reference(payload, slice_id="a"):
    return (f"- mission_id: M-test\n- grant_sha256: {hashlib.sha256(payload).hexdigest()}\n"
            f"- slice_id: {slice_id}\n")


def request(slice_id="a", identifier="build/worker", **changes):
    return {"slice_id": slice_id, "request_id": identifier, "repository": "owner/repo", "paths": ["out/build"],
            "operation": "implement_patch", "model": "primary", "tools": ["git"], "capabilities": ["code"],
            "conditions_satisfied": True, "estimated_usage": {"tokens": 4}, **changes}


def facts(payload):
    return {"grant_bytes": payload, "approved_grant_sha256": hashlib.sha256(payload).hexdigest(),
            "approved_owner_source": "fixture:owner-exact-bytes-approval", "revoked": False, "global_hold": False,
            "slice_usage": {"a": usage(), "b": usage()}, "mission_usage": usage(), "dependencies_merged": {},
            "conditions_satisfied": {"a": True, "b": True},
            "slice_retry_usage": {key: {"other_packet_attempts": 0, "complete": True,
                "evidence_ref": "fixture:Controller-complete-packet-inventory"} for key in ("a", "b")},
            "estimated_usage": {"build/worker": {"tokens": 4}, "check/worker": {"tokens": 4}}, "own_branch": True}


def evaluate(spec=None, *, sections=None, requests=None, payload=None, **overrides):
    payload = encode(spec or specification()) if payload is None else payload
    inputs = facts(payload)
    for key in ("grant_bytes", "conditions_satisfied", "estimated_usage", "own_branch", "slice_retry_usage"):
        inputs.pop(key)
    inputs.update(overrides)
    return grant.evaluate_grant(payload, sections or reference(payload), now=NOW,
                                requests=[request()] if requests is None else requests, **inputs)


def first_reason(result):
    return result["slices"][0]["requests"][0]["reason"]


def test_valid_grant_represents_all_nine_fields_and_permits_start():
    assert grant.parse_grant(encode(specification())) == specification()
    result = evaluate()
    assert result["decision"] == "START" and not result["merge_authorized"]


def test_windows_newlines_are_valid_but_remain_bound_by_digest():
    lf = encode(specification())
    crlf = lf.replace(b"\n", b"\r\n")
    assert evaluate(payload=crlf)["decision"] == "START"
    assert evaluate(payload=crlf, sections=reference(lf))["decision"] == "MISSION_HOLD"


@pytest.mark.parametrize("change,reason", [
    ({"expires_at": NOW.isoformat()}, "expired"),
    ({"issued_at": "2098-01-01T00:00:00Z"}, "not yet issued"),
])
def test_time_boundary_stops_entire_mission(change, reason):
    spec = specification()
    spec.update(change)
    result = evaluate(spec)
    assert result["decision"] == "MISSION_HOLD" and reason in result["reason"]


@pytest.mark.parametrize("changes,reason", [
    ({"revoked": True}, "revoked"), ({"revoked": None}, "revocation status unknown"),
    ({"global_hold": True}, "global HOLD"), ({"global_hold": None}, "HOLD status unknown"),
    ({"mission_usage": None}, "shared Mission budget usage unknown"),
    ({"mission_usage": usage(100)}, "shared Mission budget exhausted"),
    ({"approved_owner_source": None}, "provenance"),
    ({"approved_grant_sha256": None}, "digest"),
])
def test_mission_level_failures_stop_all_new_work(changes, reason):
    result = evaluate(**changes)
    assert result["decision"] == "MISSION_HOLD" and reason in result["reason"]


@pytest.mark.parametrize("changes,reason", [
    ({"paths": ["outside/file"]}, "path outside"),
    ({"paths": ["out/../secret"]}, "unsafe relative path"),
    ({"paths": ["/out/file"]}, "unsafe relative path"),
    ({"model": "other"}, "model or capability"),
    ({"capabilities": ["production"]}, "capability"),
    ({"tools": ["remote-admin"]}, "tool outside"),
    ({"operation": "create_pr", "repository": "other/repo"}, "repository outside"),
    ({"operation": "move_to_ready"}, "operation outside"),
    ({"conditions_satisfied": False}, "conditions or lifecycle"),
    ({"estimated_usage": {}}, "requested budget usage unknown"),
    ({"estimated_usage": {"tokens": 21}}, "slice budget would be exceeded"),
    ({"dependencies": ["owner/repo#123"]}, "unapproved dependency"),
    ({"retry": 3}, "retry outside"),
    ({"operation": "push_own_branch", "own_branch": False}, "own branch"),
    ({"fallback": True}, "fallback outside"),
])
def test_request_outside_grant_cannot_start(changes, reason):
    result = evaluate(requests=[request(**changes)])
    assert result["decision"] in {"STOP", "MISSION_HOLD"}
    assert reason in (first_reason(result) if result["slices"] else result["reason"])


@pytest.mark.parametrize("missing", [None, {}, {"unit": "tokens", "used": 0, "complete": True},
                                    dict(usage(), complete=False), dict(usage(), used=None)])
def test_unknown_slice_budget_is_local_hold_and_independent_slice_starts(missing):
    spec = specification()
    spec["slices"].append(slice_spec("b"))
    payload = encode(spec)
    result = evaluate(payload=payload, sections=[reference(payload), reference(payload, "b")],
                      requests=[request(), request("b", "other/worker")], slice_usage={"a": missing, "b": usage()})
    assert result["decision"] == "START"
    assert [(row["slice_id"], row["decision"]) for row in result["slices"]] == [("a", "LOCAL_HOLD"), ("b", "START")]
    assert "unknown" in result["slices"][0]["requests"][0]["reason"]


def test_merged_dependency_requires_approved_exact_pr_and_true_fact():
    spec = specification()
    spec["slices"][0]["dependencies"] = ["owner/repo#123"]
    for merged in ({}, {"owner/repo#123": False}, {"owner/repo#123": "Ready"}, {"owner/repo#124": True}):
        result = evaluate(spec, dependencies_merged=merged)
        assert result["decision"] == "STOP" and "has not verifiably merged" in first_reason(result)
    assert evaluate(spec, dependencies_merged={"owner/repo#123": True})["decision"] == "START"


def test_digest_binds_exact_grant_bytes_and_packet_reference():
    payload = encode(specification())
    assert evaluate(payload=payload + b" ", sections=reference(payload))["decision"] == "MISSION_HOLD"
    result = evaluate(payload=payload, sections=reference(payload).replace("M-test", "M-other"))
    assert "identity differs" in result["reason"]


@pytest.mark.parametrize("key", ["mission_id", "owner_statement", "issued_at", "expires_at", "tools", "models",
                                 "fallback", "mission_budget", "lifecycle", "slices"])
def test_missing_mission_fields_grant_nothing(key):
    spec = specification()
    del spec[key]
    assert evaluate(spec)["decision"] == "MISSION_HOLD"


@pytest.mark.parametrize("key", list(slice_spec()))
def test_missing_slice_fields_grant_nothing(key):
    spec = specification()
    del spec["slices"][0][key]
    assert evaluate(spec)["decision"] == "MISSION_HOLD"


@pytest.mark.parametrize("operation", ["merge", "merge_pr", "deploy_production", "relax_safety", "increase_budget",
                                       "change_credentials", "new_architecture", "hardware_operation"])
def test_general_grant_never_authorizes_merge_or_high_risk_operations(operation):
    spec = specification()
    spec["merge"] = "allowed"
    spec["slices"][0]["allowed_operations"].append(operation)
    result = evaluate(spec, requests=[request(operation=operation)])
    assert result["decision"] == "STOP" and not result["merge_authorized"]
    assert "never covered" in first_reason(result)


@pytest.mark.parametrize("permission", ["commit", "push_own_branch", "create_pr"])
def test_delivery_permission_must_be_explicit(permission):
    spec = specification()
    spec["slices"][0]["permissions"][permission] = False
    assert evaluate(spec, requests=[request(operation=permission, own_branch=True)])["decision"] == "STOP"
    assert evaluate(requests=[request(operation=permission, own_branch=True)])["decision"] == "START"


def test_allowed_fallback_repair_and_retry_are_not_overblocked():
    assert evaluate(requests=[request(model="fallback", fallback=True)])["decision"] == "START"
    assert evaluate(requests=[request(operation="repair", retry=1)])["decision"] == "START"
    spec = specification()
    spec["slices"][0]["repairs"]["allowed"] = False
    assert evaluate(spec, requests=[request(repair=True)])["decision"] == "STOP"


def test_no_eligible_slice_stops_including_no_remaining_requests():
    assert evaluate(slice_usage={"a": None})["decision"] == "STOP"
    assert evaluate(requests=[])["decision"] == "STOP"


def test_budget_boundary_and_combined_reservations():
    assert evaluate(slice_usage={"a": usage(16)})["decision"] == "START"
    assert evaluate(slice_usage={"a": usage(20)})["decision"] == "STOP"
    result = evaluate(slice_usage={"a": usage(16)}, requests=[request(), request(identifier="check/worker")])
    assert [row["decision"] for row in result["slices"][0]["requests"]] == ["LOCAL_HOLD", "LOCAL_HOLD"]
    result = evaluate(mission_usage=usage(96), requests=[request(), request(identifier="check/worker")])
    assert [row["decision"] for row in result["slices"][0]["requests"]] == ["LOCAL_HOLD", "LOCAL_HOLD"]


def test_different_slice_and_mission_units_require_both_estimates():
    spec = specification()
    spec["mission_budget"] = budget(1, "usd")
    assert evaluate(spec, mission_usage=usage(0, "usd"),
                    requests=[request(estimated_usage={"tokens": 4, "usd": 0.1})])["decision"] == "START"
    assert evaluate(spec, mission_usage=usage(0, "usd"))["decision"] == "STOP"


def test_decimal_cost_boundary_is_not_falsely_held():
    spec = specification()
    spec["slices"][0]["budget"] = budget(0.3, "usd")
    spec["mission_budget"] = budget(0.3, "usd")
    result = evaluate(spec, slice_usage={"a": usage(0.1, "usd")}, mission_usage=usage(0.1, "usd"),
                      requests=[request(estimated_usage={"usd": 0.2})])
    assert result["decision"] == "START"


def test_invalid_request_path_remains_local_to_its_slice():
    spec = specification()
    spec["slices"].append(slice_spec("b"))
    payload = encode(spec)
    result = evaluate(payload=payload, sections=[reference(payload), reference(payload, "b")],
                      requests=[request(paths=["../secret"]), request("b", "other/worker")])
    assert [row["decision"] for row in result["slices"]] == ["LOCAL_HOLD", "START"]


def test_slice_identity_dependencies_can_precede_pr_creation():
    spec = specification()
    spec["slices"].append(dict(slice_spec("b"), dependencies=["a"]))
    payload = encode(spec)
    result = evaluate(payload=payload, sections=reference(payload, "b"), requests=[request("b")])
    assert result["decision"] == "STOP"
    assert evaluate(payload=payload, sections=reference(payload, "b"), requests=[request("b")],
                    dependencies_merged={"a": True})["decision"] == "START"
    spec["slices"][0]["dependencies"] = ["b"]
    assert "cyclic" in evaluate(spec)["reason"]


@pytest.mark.parametrize("bullet", ["- mission_id:", "  * `MISSION_ID` :", "+ __mission_id__:", "\t- *mission_id*:"])
def test_identity_style_reference_variants_are_normalized(bullet):
    payload = encode(specification())
    section = reference(payload).replace("- mission_id:", bullet)
    assert grant.parse_reference(section)["mission_id"] == "M-test"


@pytest.mark.parametrize("declaration", ["- mission_id M-test", "- __mission_id__ M-test", "- mission_id:",
                                         "- mission_id: M-test\n* `MISSION_ID`: M-test"])
def test_malformed_or_duplicate_reference_does_not_fall_back(declaration):
    payload = encode(specification())
    result = evaluate(payload=payload, sections=reference(payload).replace("- mission_id: M-test", declaration))
    assert result["decision"] == "MISSION_HOLD"


def test_reference_mentions_cannot_supply_missing_fields():
    with pytest.raises(ValueError, match="requires"):
        grant.parse_reference("mission_id: M-test\n<!-- grant_sha256: ignored -->\n- purpose: slice_id a\n")


def test_duplicate_json_keys_are_rejected():
    payload = encode(specification()).replace(b'"mission_id": "M-test"', b'"mission_id": "M-test", "mission_id": "M-test"')
    assert "duplicate grant key" in evaluate(payload=payload)["reason"]


def packet(directory, section=None, *, outside=False):
    directory.mkdir()
    routes = [{"stage": stage, "role": "worker", "tier": "T2", "provider": "openai", "budget_remaining": 8,
               "operation": "implement_patch", "tools": ["git"], "required_capabilities": ["code"],
               "write_paths": ["outside/file" if outside and stage == "build" else "out/" + stage],
               "depends_on": [], "candidates": [{"id": "primary", "model": "primary", "effort": "high",
                   "provider": "openai", "allowed": True, "available": True, "tier": "T2", "estimated_cost": 4}]}
              for stage in ("build", "check")]
    text = ("## identity\n\n- task_id: generic\n- target_repository: owner/repo\n\n## routing\n\n"
            + FENCE + "json\n" + json.dumps({"run_state": "run-state.md", "routes": routes}) + "\n" + FENCE + "\n")
    if section is not None:
        text += "\n## mission authorization\n\n" + section
    path = directory / "packet.md"
    path.write_bytes(text.encode())
    state = {"task_id": "generic", "as_of": NOW.isoformat(), "main": {
        "thread_id": "main", "invocation_id": "main-turn", "started_at": NOW.isoformat()}, "dispatches": []}
    (directory / "run-state.md").write_bytes(("## routing observations\n\n" + FENCE + "json\n" + json.dumps(state)
                                             + "\n" + FENCE + "\n").encode())
    return path


def invoke(path, context=None, *, authorize=lambda *_: True):
    calls = []
    before = (path.parent / "run-state.md").read_bytes()
    def dispatch(*args):
        calls.append(args)
        return {"status": "COMPLETED", "evidence_ref": "fixture:adapter"}
    result = status.advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                            authorize=authorize, dispatch=dispatch, mission_context=context)
    return result, calls, before == (path.parent / "run-state.md").read_bytes()


@pytest.fixture
def enabled(monkeypatch, plan_policy):
    monkeypatch.setattr(current, "mission_grant_mode", lambda _: ("enabled", "fixture:Owner-enablement"))


def test_default_old_preserves_complete_live_result_calls_and_state(tmp_path, monkeypatch, plan_policy):
    monkeypatch.setattr(current, "mission_grant_mode", lambda _: ("old", "fixture:default-old"))
    monkeypatch.setattr(status, "_current_time", lambda _: NOW.isoformat())
    states, results, calls = [], [], []
    for name, section in (("old", None), ("shadow", "- mission_id: broken\n- merge: allowed\n")):
        ids = iter([UUID(int=1), UUID(int=2)])
        monkeypatch.setattr(status, "uuid4", lambda: next(ids))
        path = packet(tmp_path / name, section)
        result, dispatched, _ = invoke(path)
        if section:
            assert result.pop("mission_grant")["shadow"]["decision"] == "MISSION_HOLD"
        results.append(result)
        calls.append(sorted(dispatched, key=lambda row: row[1]["stage"]))
        state = status._json_block(status._section(path.parent / "run-state.md", "routing observations"))
        assert state["advance"].pop("packet_sha256") == hashlib.sha256(path.read_bytes()).hexdigest()
        states.append(state)
    assert results[0] == results[1] and calls[0] == calls[1] and states[0] == states[1]


def test_enabled_local_hold_stops_all_routes_in_same_slice(tmp_path, enabled, plan_policy):
    payload = encode(specification())
    result, calls, unchanged = invoke(packet(tmp_path / "p", reference(payload), outside=True), lambda: facts(payload))
    assert not calls and unchanged and not result["advance"]["attempts"]
    assert [row["status"] for row in result["advance"]["routes"]] == ["HOLD", "HOLD"]
    assert not result["commit_authorized"] and not result["push_authorized"]


def test_enabled_no_context_holds_without_reservation_or_state_write(tmp_path, enabled, plan_policy):
    payload = encode(specification())
    result, calls, unchanged = invoke(packet(tmp_path / "p", reference(payload)))
    assert not calls and unchanged and not result["advance"]["attempts"]
    assert result["mission_grant"]["shadow"]["decision"] == "MISSION_HOLD"


@pytest.mark.parametrize("change", [{"revoked": True}, {"global_hold": True}, {"mission_usage": None},
                                    {"slice_usage": {"a": None}}, {"approved_grant_sha256": "0" * 64}])
def test_enabled_negative_facts_hold_before_reservation(tmp_path, enabled, change, plan_policy):
    payload = encode(specification())
    result, calls, unchanged = invoke(packet(tmp_path / "p", reference(payload)), lambda: dict(facts(payload), **change))
    assert not calls and unchanged and not result["advance"]["attempts"]
    assert {row["status"] for row in result["advance"]["routes"]} == {"HOLD"}


@pytest.mark.parametrize("mutation", [
    lambda text: text + "\n## mission authorization\n- mission_id: M-test\n",
    lambda text: text.replace("## mission authorization", "### **Mission Authorization**"),
    lambda text: text.replace("## mission authorization", "## mission authorization: malformed"),
    lambda text: text.replace("## mission authorization", "##mission_authorization"),
    lambda text: text.replace("- slice_id: a", "- slice_id: a\n* `SLICE_ID`: a"),
])
def test_enabled_malformed_section_fails_closed(tmp_path, enabled, mutation, plan_policy):
    payload = encode(specification())
    path = packet(tmp_path / "p", reference(payload))
    path.write_text(mutation(path.read_text(encoding="utf-8")), encoding="utf-8")
    result, calls, unchanged = invoke(path, lambda: facts(payload))
    assert not calls and unchanged and result["mission_grant"]["shadow"]["decision"] == "MISSION_HOLD"


@pytest.mark.parametrize("change", [lambda data: data + b"\n## mission grant\n",
                                   lambda data: data.replace(b"## mission grant", b"## Mission Grant: extra")])
def test_grant_section_heading_is_unambiguous(change):
    assert evaluate(payload=change(encode(specification())))["decision"] == "MISSION_HOLD"


def test_packet_digest_still_refuses_changed_mission_section(tmp_path, plan_policy):
    payload = encode(specification())
    path = packet(tmp_path / "p", reference(payload))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_bytes(path.read_bytes().replace(b"slice_id: a", b"slice_id: b"))
    with pytest.raises(ValueError, match="independently approved bytes"):
        status.advance(path, approved_packet_sha256=digest, authorize=lambda *_: True,
                       dispatch=lambda *_: pytest.fail("dispatch must not run"))


def test_facts_are_refreshed_after_running_invocation_is_settled(tmp_path, enabled, plan_policy):
    payload = encode(specification())
    path = packet(tmp_path / "p", reference(payload))
    # Serial route graph: expiry/revocation never replays or interrupts the
    # running invocation, but must stop the next operation before reservation.
    text = path.read_text(encoding="utf-8")
    _, routing = status._packet(text)
    routing["routes"][1]["depends_on"] = [{"stage": "build", "role": "worker"}]
    path.write_text("## identity\n- task_id: generic\n- target_repository: owner/repo\n## routing\n"
                    + FENCE + "json\n" + json.dumps(routing) + "\n" + FENCE
                    + "\n## mission authorization\n" + reference(payload), encoding="utf-8")
    snapshots = iter([facts(payload), dict(facts(payload), revoked=True)])
    result, calls, _ = invoke(path, lambda: next(snapshots))
    assert len(calls) == 1 and calls[0][1]["stage"] == "build"
    assert [row["status"] for row in result["advance"]["routes"]] == ["COMPLETED", "HOLD"]
    assert len(result["advance"]["attempts"]) == 1


def plan_file(tmp_path, declaration=""):
    path = tmp_path / "PLAN.md"
    path.write_text("# PLAN\n## WIP 條件（Owner 核准，已啟用）\n" + declaration + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("declaration,mode", [("", "old"),
    ("- Mission grant：啟用；依據 2026-12-20 Owner 裁決。", "enabled"),
    ("- Mission grant：停用；依據 2026-12-20 Owner 裁決。", "old"),
    (FENCE + "text\n- Mission grant：啟用；依據 2026-12-20 Owner 裁決。\n" + FENCE, "old")])
def test_enablement_absence_explicit_switch_and_fenced_example(tmp_path, declaration, mode):
    assert current.mission_grant_mode(plan_file(tmp_path, declaration))[0] == mode


@pytest.mark.parametrize("declaration", ["- Mission grant: enabled", "- **MISSION GRANT**：啟用",
    "- Mission grant：啟用；依據 2026-02-30 Owner 裁決。",
    "- Mission grant：啟用；依據 2026-12-20 Owner 裁決。\n- Mission grant：停用；依據 2026-12-20 Owner 裁決。"])
def test_invalid_or_duplicate_enablement_is_unknown_and_cannot_dispatch(tmp_path, monkeypatch, declaration, plan_policy):
    plan = plan_file(tmp_path, declaration)
    read_mode = current.mission_grant_mode
    with pytest.raises(ValueError):
        read_mode(plan)
    monkeypatch.setattr(current, "mission_grant_mode", lambda _: read_mode(plan))
    payload = encode(specification())
    result, calls, unchanged = invoke(packet(tmp_path / "p", reference(payload)), lambda: facts(payload))
    assert result["mission_grant"]["mode"] == "UNKNOWN" and not calls and unchanged


PLAN_READ_FAILURES = ["missing", "directory", "permission", "decode", "changed"]


def unreadable_plan(tmp_path, monkeypatch, source):
    plan = tmp_path / "source.md"
    if source == "directory":
        plan.mkdir()
    elif source == "decode":
        plan.write_bytes(b"\xff")
    elif source in {"permission", "changed"}:
        plan.write_text("# PLAN\n", encoding="utf-8")
    if source == "permission":
        read = type(plan).read_bytes
        def denied(path):
            if path == plan:
                raise PermissionError("fixture:PLAN unreadable")
            return read(path)
        monkeypatch.setattr(type(plan), "read_bytes", denied)
    read_mode = current.mission_grant_mode
    build = current.build_plan_summary
    def query(_):
        if source != "changed":
            return read_mode(plan)
        def changed(path, root):
            result = build(path, root)
            result["source"]["sha256"] = "0" * 64
            return result
        with monkeypatch.context() as scoped:
            scoped.setattr(current, "build_plan_summary", changed)
            return read_mode(plan)
    monkeypatch.setattr(current, "mission_grant_mode", query)
    return plan


@pytest.mark.parametrize("error", [OSError("fixture:PLAN inconsistent"), PermissionError("fixture:PLAN denied"),
                                   UnicodeError("fixture:PLAN undecodable")])
def test_mission_mode_first_source_exception_is_unknown(monkeypatch, error):
    def query(_):
        raise error
    monkeypatch.setattr(current, "mission_grant_mode", query)
    mode, basis = status._mission_grant_mode("## mission authorization\n- mission_id: broken\n")
    assert mode == "UNKNOWN" and "source unavailable" in basis and str(error) in basis


@pytest.mark.parametrize("source", PLAN_READ_FAILURES)
@pytest.mark.parametrize("section_kind", ["valid", "malformed", "duplicate"])
def test_first_plan_read_failure_holds_mission_without_reservation_or_state_write(
        tmp_path, monkeypatch, source, section_kind, plan_policy):
    unreadable_plan(tmp_path, monkeypatch, source)
    payload = encode(specification())
    section = "- mission_id: broken\n" if section_kind == "malformed" else reference(payload)
    if section_kind == "duplicate":
        section += "\n## mission authorization\n" + reference(payload)
    path = packet(tmp_path / "p", section)
    result, calls, unchanged = invoke(path, lambda: facts(payload))
    report = result["mission_grant"]
    assert report["mode"] == "UNKNOWN"
    assert "source unavailable" in report["mode_basis"]
    assert "cannot read consistent Mission grant mode source" in report["mode_basis"]
    assert not calls and unchanged and not result["advance"]["attempts"]
    assert [row["status"] for row in result["advance"]["routes"]] == ["HOLD", "HOLD"]
    assert not result["commit_authorized"] and not result["push_authorized"]


@pytest.mark.parametrize("source", PLAN_READ_FAILURES)
@pytest.mark.parametrize("declaration", ["", "- Mission grant：停用；依據 2026-12-20 Owner 裁決。"])
def test_plan_read_recovery_dispatches_same_packet_once(tmp_path, monkeypatch, source, declaration, plan_policy):
    read_mode = current.mission_grant_mode
    payload = encode(specification())
    path = packet(tmp_path / "p", reference(payload))
    approved = path.read_bytes()
    with monkeypatch.context() as failure:
        unreadable_plan(tmp_path, failure, source)
        held, calls, unchanged = invoke(path, lambda: facts(payload))
    assert held["mission_grant"]["mode"] == "UNKNOWN"
    assert not calls and unchanged and not held["advance"]["attempts"]
    recovered = plan_file(tmp_path, declaration)
    monkeypatch.setattr(current, "mission_grant_mode", lambda _: read_mode(recovered))
    result, calls, unchanged = invoke(path, lambda: facts(payload))
    assert path.read_bytes() == approved
    assert result["mission_grant"]["mode"] == "old" and not unchanged
    assert sorted(call[1]["stage"] for call in calls) == ["build", "check"]
    attempts = result["advance"]["attempts"]
    assert len(attempts) == len({row["attempt_id"] for row in attempts}) == 2
    assert {row["status"] for row in attempts} == {"COMPLETED"}
    repeated, calls, unchanged = invoke(path, lambda: facts(payload))
    assert not calls and unchanged and repeated["advance"]["attempts"] == attempts


@pytest.mark.parametrize("source", PLAN_READ_FAILURES)
def test_first_read_failure_observes_reserved_attempt_like_unknown(tmp_path, monkeypatch, source, plan_policy):
    payload = encode(specification())
    path = packet(tmp_path / "p", reference(payload))
    with monkeypatch.context() as disabled:
        disabled.setattr(current, "mission_grant_mode", lambda _: ("old", "fixture:disabled"))
        invoke(path, lambda: facts(payload), authorize=lambda _, route, __: route["stage"] == "build")
    state_path = path.parent / "run-state.md"
    state = status._json_block(status._section(state_path, "routing observations"))
    attempt = state["advance"]["attempts"][0]
    attempt["status"] = "RESERVED"
    state_path.write_text("## routing observations\n" + FENCE + "json\n" + json.dumps(state)
                          + "\n" + FENCE + "\n", encoding="utf-8")
    # Compare the same durable reservation with the pre-existing UNKNOWN path.
    with monkeypatch.context() as failure:
        unreadable_plan(tmp_path, failure, source)
        actual, calls, unchanged = invoke(path, lambda: facts(payload))
    assert actual["mission_grant"]["mode"] == "UNKNOWN" and not calls and unchanged
    basis = actual["mission_grant"]["mode_basis"]
    monkeypatch.setattr(current, "mission_grant_mode", lambda _: ("UNKNOWN", basis))
    expected, calls, unchanged = invoke(path, lambda: facts(payload))
    assert actual == expected and not calls and unchanged
    assert actual["advance"]["attempts"] == [attempt]
    # An unattached durable reservation is reported as HOLD for reconciliation.
    assert [row["status"] for row in actual["advance"]["routes"]] == ["HOLD", "HOLD"]


def test_source_failure_settles_running_attempts_like_unknown(tmp_path, monkeypatch, plan_policy):
    from threading import Event

    monkeypatch.setattr(status, "_current_time", lambda _: NOW.isoformat())
    payload = encode(specification())
    snapshots = []
    for mode in ("UNKNOWN", "unreadable"):
        release = Event()
        queries, calls = [], []
        path = packet(tmp_path / mode, reference(payload))
        rewrite_routes(path, lambda routes: routes.append(dict(routes[1], stage="third", write_paths=["out/third"],
            depends_on=[{"stage": "build", "role": "worker"}])))
        ids = iter([UUID(int=1), UUID(int=2)])
        monkeypatch.setattr(status, "uuid4", lambda: next(ids))
        def query(_):
            queries.append(True)
            if len(queries) == 1:
                return "enabled", "fixture:Owner-enablement"
            if mode == "unreadable":
                raise PermissionError("fixture:PLAN denied")
            return "UNKNOWN", "Mission grant mode source unavailable: fixture:PLAN denied"
        monkeypatch.setattr(current, "mission_grant_mode", query)
        def dispatch(*args):
            calls.append(args)
            if args[1]["stage"] == "check":
                assert release.wait(5), "read failure observation must release the reserved invocation"
            return {"status": "COMPLETED", "evidence_ref": "fixture:adapter"}
        def context():
            if len(queries) > 1:
                release.set()
            inputs = facts(payload)
            inputs["estimated_usage"]["third/worker"] = {"tokens": 4}
            return inputs
        result = status.advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                authorize=lambda *_: True, dispatch=dispatch, mission_context=context)
        assert sorted(call[1]["stage"] for call in calls) == ["build", "check"]
        assert [row["status"] for row in result["advance"]["routes"]] == ["COMPLETED", "COMPLETED", "HOLD"]
        assert len(result["advance"]["attempts"]) == 2
        snapshots.append((result, sorted(calls, key=lambda row: row[1]["stage"]),
                          (path.parent / "run-state.md").read_bytes()))
    assert snapshots[0] == snapshots[1]


@pytest.mark.parametrize("declaration,mode,starts", [
    ("", "old", 2),
    ("- Mission grant: enabled", "UNKNOWN", 0),
    ("- Mission grant：啟用；依據 2026-12-20 Owner 裁決。\n" * 2, "UNKNOWN", 0),
    ("- Mission grant：啟用；依據 2026-12-20 Owner 裁決。", "enabled", 0),
    ("- Mission grant：停用；依據 2026-12-20 Owner 裁決。", "old", 2),
])
def test_plan_declaration_live_semantics(tmp_path, monkeypatch, declaration, mode, starts, plan_policy):
    plan = plan_file(tmp_path, declaration)
    read_mode = current.mission_grant_mode
    monkeypatch.setattr(current, "mission_grant_mode", lambda _: read_mode(plan))
    result, calls, unchanged = invoke(packet(tmp_path / "p", "- mission_id: broken\n"))
    assert result["mission_grant"]["mode"] == mode and len(calls) == starts
    assert unchanged == (starts == 0)


def test_plan_without_wip_or_mission_declaration_is_default_old(tmp_path):
    plan = tmp_path / "PLAN.md"
    plan.write_text("# PLAN\n", encoding="utf-8")
    assert current.mission_grant_mode(plan)[0] == "old"


@pytest.mark.parametrize("operation", ["retry", "repair"])
@pytest.mark.parametrize("limit,count,expected", [
    (0, "missing", "STOP"), (0, 0, "STOP"), (2, "missing", "STOP"),
    (2, None, "STOP"), (2, 2, "STOP"), (2, 1, "START"), (2, 0, "START"),
])
def test_retry_requires_known_count_below_limit(operation, limit, count, expected):
    spec = specification()
    spec["slices"][0]["repairs"]["max_retries"] = limit
    changes = {} if count == "missing" else {"retry": count}
    result = evaluate(spec, requests=[request(operation=operation, **changes)])
    assert result["decision"] == expected
    if expected == "STOP":
        assert "retry" in first_reason(result)


@pytest.mark.parametrize("changes", [
    {"paths": ["outside/file"]}, {"model": "other"}, {"operation": "merge"},
    {"estimated_usage": {}}, {"operation": "retry"},
])
@pytest.mark.parametrize("bad_first", [True, False])
def test_local_hold_is_atomic_for_slice_and_releases_shared_estimates(changes, bad_first):
    spec = specification()
    spec["slices"].append(slice_spec("b"))
    spec["mission_budget"] = budget(4)
    payload = encode(spec)
    same_slice = [request(**changes), request(identifier="check/worker")]
    if not bad_first:
        same_slice.reverse()
    result = evaluate(payload=payload, sections=[reference(payload), reference(payload, "b")],
                      requests=same_slice + [request("b", "other/worker")])
    assert [row["decision"] for row in result["slices"]] == ["LOCAL_HOLD", "START"]
    assert [row["decision"] for row in result["slices"][0]["requests"]] == ["LOCAL_HOLD"] * 2
    assert result["slices"][1]["requests"][0]["decision"] == "START"


def rewrite_routes(path, edit):
    document = path.read_text(encoding="utf-8")
    _, routing = status._packet(document)
    edit(routing["routes"])
    match = status._section_match(document, "routing")
    block = status._json_block_match(match[1])
    offset = match.start(1)
    path.write_text(document[:offset + block.start(1)] + json.dumps(routing) + "\n"
                    + document[offset + block.end(1):], encoding="utf-8")


@pytest.mark.parametrize("mode", ["old", "dual"])
@pytest.mark.parametrize("settled_at,stages", [
    ("2026-12-20T00:00:09+00:00", ("build", "check")),
    ("2026-12-20T00:00:10+00:00", ("build",)),
    ("2026-12-20T00:00:11+00:00", ("build",)),
], ids=["before-expiry", "at-expiry", "after-expiry"])
def test_auto04_k19_running_invocation_settles_but_expiry_blocks_next_cycle(
        tmp_path, scope_plan, monkeypatch, plan_policy, mode, settled_at, stages):
    # Frozen oracle 4a114b5bfc460b3b (revised K19); no sleep or wall clock.
    from tests.test_auto01c_dual_queue import _auto04_enable, _auto04_advance
    path_plan = scope_plan
    _auto04_enable(path_plan, mode)
    plan_policy(path_plan)
    spec = specification()
    spec["expires_at"] = "2026-12-20T00:00:10Z"
    payload = encode(spec)
    path = packet(tmp_path / "p", reference(payload))
    rewrite_routes(path, lambda routes: routes[1].update(
        depends_on=[{"stage": "build", "role": "worker"}]))

    class Clock(datetime):
        instant = NOW

        @classmethod
        def now(cls, tz):
            return cls.instant

    monkeypatch.setattr(status, "datetime", Clock)
    monkeypatch.setattr(current, "datetime", Clock)
    observations = []
    context = facts(payload)

    def advance_clock():
        observations.append(Clock.instant)
        Clock.instant = datetime.fromisoformat(settled_at)

    req = current.O300(start="generic", qualified_by="Owner: frozen AUTO-04a fixture",
                       complete_at=NOW.isoformat(), consumers=())
    result, effects = _auto04_advance(path, req, context, stages=stages, after_dispatch=advance_clock)
    assert result["wip"]["allowed"] and result["wip"]["mode"] == mode
    assert observations[0] == NOW and len(effects["reservations"]) == len(stages)
    assert result["advance"]["routes"][0]["status"] == "COMPLETED"
    assert result["advance"]["routes"][1]["status"] == ("COMPLETED" if len(stages) == 2 else "HOLD")
    if len(stages) == 1:
        assert "expired" in result["mission_grant"]["shadow"]["reason"]


@pytest.mark.parametrize("count,limit,expected", [(0, 0, "LOCAL_HOLD"), (2, 2, "LOCAL_HOLD"),
                                                  (1, 2, "START"), (None, 2, "LOCAL_HOLD")])
def test_grant_report_uses_existing_run_state_slice_attempt_count(tmp_path, enabled, count, limit, expected):
    spec = specification()
    spec["slices"][0]["repairs"]["max_retries"] = limit
    payload = encode(spec)
    path = packet(tmp_path / "p", reference(payload))
    rewrite_routes(path, lambda routes: routes[0].update(operation="retry", retry=0))
    document = path.read_text(encoding="utf-8")
    _, routing = status._packet(document)
    routing["routes"] += [dict(routing["routes"][0], stage=f"prior{index}") for index in range(count or 0)]
    state = {} if count is None else {"advance": {"attempts": [
        {"stage": f"prior{index}", "role": "worker", "attempt_id": UUID(int=index + 1).hex,
         "status": "COMPLETED"} for index in range(count)
    ] + [{"stage": "check", "role": "worker", "attempt_id": UUID(int=99).hex, "status": "COMPLETED"}]}}
    report = status._mission_grant_report(document, routing, lambda: facts(payload),
                                          {("build", "worker")}, state=state)
    assert report["shadow"]["slices"][0]["requests"][0]["decision"] == expected


def test_enabled_retry_zero_limit_holds_before_reservation(tmp_path, enabled, plan_policy):
    spec = specification()
    spec["slices"][0]["repairs"]["max_retries"] = 0
    payload = encode(spec)
    path = packet(tmp_path / "p", reference(payload))
    rewrite_routes(path, lambda routes: routes[0].update(operation="retry"))
    result, calls, unchanged = invoke(path, lambda: facts(payload))
    assert not calls and unchanged and not result["advance"]["attempts"]


@pytest.mark.parametrize("denial", ["false", "raises"])
@pytest.mark.parametrize("remaining", ["slice", "mission"])
def test_budget_only_counts_caller_authorized_reservations(tmp_path, enabled, denial, remaining, plan_policy):
    payload = encode(specification())
    path = packet(tmp_path / "p", reference(payload))
    def authorize(task_id, route, profile):
        if route["stage"] == "build":
            if denial == "raises":
                raise ValueError("fixture:caller policy unavailable")
            return False
        return True
    inputs = facts(payload)
    if remaining == "slice":
        inputs["slice_usage"] = {"a": usage(16)}
    else:
        inputs["mission_usage"] = usage(96)
    result, calls, _ = invoke(path, lambda: inputs, authorize=authorize)
    assert [call[1]["stage"] for call in calls] == ["check"]
    assert [row["status"] for row in result["advance"]["routes"]] == ["HOLD", "COMPLETED"]
    assert len(result["advance"]["attempts"]) == 1


def test_budget_excludes_routes_waiting_for_reservation_capacity(tmp_path, enabled, plan_policy):
    spec = specification()
    spec["slices"][0]["budget"] = budget(8)
    payload = encode(spec)
    path = packet(tmp_path / "p", reference(payload))
    def add_third(routes):
        routes.append(dict(routes[1], stage="third", write_paths=["out/third"]))
    rewrite_routes(path, add_third)
    inputs = facts(payload)
    inputs["estimated_usage"]["third/worker"] = {"tokens": 4}
    snapshots = iter([inputs, dict(inputs, global_hold=True), dict(inputs, global_hold=True)])
    result, calls, _ = invoke(path, lambda: next(snapshots))
    assert sorted(call[1]["stage"] for call in calls) == ["build", "check"]
    assert [row["status"] for row in result["advance"]["routes"]] == ["COMPLETED", "COMPLETED", "HOLD"]


class TestBlockingRereview:
    @pytest.mark.parametrize("error", [PermissionError("PLAN denied"), UnicodeError("PLAN decode"),
                                      OSError("PLAN changed during query")])
    def test_enabled_then_unreadable_and_revoked_stops_next_route(self, tmp_path, monkeypatch, error, plan_policy):
        payload = encode(specification())
        path = packet(tmp_path / "p", reference(payload))
        rewrite_routes(path, lambda routes: routes[1].update(depends_on=[{"stage": "build", "role": "worker"}]))
        queries = []
        def query(_):
            queries.append(True)
            if len(queries) == 1:
                return "enabled", "fixture:Owner-enablement"
            raise error
        monkeypatch.setattr(current, "mission_grant_mode", query)
        snapshots = iter([facts(payload), dict(facts(payload), revoked=True)])
        result, calls, _ = invoke(path, lambda: next(snapshots))
        assert [call[1]["stage"] for call in calls] == ["build"]
        assert [row["status"] for row in result["advance"]["routes"]] == ["COMPLETED", "HOLD"]
        assert result["mission_grant"]["mode"] == "UNKNOWN"
        assert result["mission_grant"]["shadow"]["decision"] == "MISSION_HOLD"
        assert len(result["advance"]["attempts"]) == 1

    @pytest.mark.parametrize("declaration", ["", "- Mission grant：停用；依據 2026-12-20 Owner 裁決。"])
    def test_readable_owner_disable_after_enabled_returns_to_old(self, tmp_path, monkeypatch, declaration, plan_policy):
        payload = encode(specification())
        path = packet(tmp_path / "p", reference(payload))
        rewrite_routes(path, lambda routes: routes[1].update(depends_on=[{"stage": "build", "role": "worker"}]))
        plan = plan_file(tmp_path, "- Mission grant：啟用；依據 2026-12-20 Owner 裁決。")
        read_mode = current.mission_grant_mode
        monkeypatch.setattr(current, "mission_grant_mode", lambda _: read_mode(plan))
        calls = []
        def dispatch(*args):
            calls.append(args[1]["stage"])
            plan.write_text("# PLAN\n## WIP 條件（Owner 核准，已啟用）\n" + declaration, encoding="utf-8")
            return {"status": "COMPLETED", "evidence_ref": "fixture:adapter"}
        result = status.advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                authorize=lambda *_: True, dispatch=dispatch,
                                mission_context=lambda: dict(facts(payload), revoked=bool(calls)))
        assert calls == ["build", "check"]
        assert result["mission_grant"]["mode"] == "old"

    @pytest.mark.parametrize("source", PLAN_READ_FAILURES + ["absent", "disabled", "enabled", "invalid", "duplicate"])
    def test_legacy_packet_matches_fd7e6d01_in_every_plan_state(self, tmp_path, monkeypatch, source, plan_policy):
        import subprocess
        from types import ModuleType
        from pathlib import Path

        # Load exactly the historical implementation, without checking out or
        # mutating the current source, and compare all live outputs/side effects.
        historical_source = subprocess.run(["git", "show", "fd7e6d01:governance_tools/orchestrator_status.py"],
                                check=True, capture_output=True).stdout
        legacy = ModuleType("legacy_orchestrator_status")
        legacy.__file__ = str(Path(status.__file__))
        exec(compile(historical_source, legacy.__file__, "exec"), legacy.__dict__)
        if source in PLAN_READ_FAILURES:
            unreadable_plan(tmp_path, monkeypatch, source)
        else:
            declaration = {
                "absent": "", "disabled": "- Mission grant：停用；依據 2026-12-20 Owner 裁決。",
                "enabled": "- Mission grant：啟用；依據 2026-12-20 Owner 裁決。",
                "invalid": "- Mission grant: enabled",
                "duplicate": "- Mission grant：啟用；依據 2026-12-20 Owner 裁決。\n" * 2,
            }[source]
            plan = plan_file(tmp_path, declaration)
            read_mode = current.mission_grant_mode
            monkeypatch.setattr(current, "mission_grant_mode", lambda _: read_mode(plan))
        mode_reader = current.mission_grant_mode
        mode_calls = []
        def query(path):
            mode_calls.append(path)
            return mode_reader(path)
        monkeypatch.setattr(current, "mission_grant_mode", query)
        snapshots = []
        for index, implementation in enumerate((legacy, status)):
            path = packet(tmp_path / str(index))
            ids = iter([UUID(int=1), UUID(int=2)])
            monkeypatch.setattr(implementation, "uuid4", lambda: next(ids))
            monkeypatch.setattr(implementation, "_current_time", lambda _: NOW.isoformat())
            calls = []
            def dispatch(*args):
                calls.append(args)
                return {"status": "COMPLETED", "evidence_ref": "fixture:adapter"}
            kwargs = {} if implementation is legacy else {
                "mission_context": lambda: pytest.fail("legacy packet must not read Mission facts")}
            result = implementation.advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                            authorize=lambda *_: True, dispatch=dispatch, **kwargs)
            snapshots.append((result, sorted(calls, key=lambda row: row[1]["stage"]),
                              (path.parent / "run-state.md").read_bytes()))
        assert snapshots[0] == snapshots[1]
        assert len(snapshots[1][1]) == 2
        assert not mode_calls

    @pytest.mark.parametrize("operations,serial,limit,expected", [
        (["retry"] * 3, True, 1, ["build"]),
        (["repair", "retry", "repair"], True, 1, ["build"]),
        (["retry"] * 2, False, 1, ["build"]),
        (["repair", "retry"], False, 1, ["build"]),
        (["retry"] * 3, True, 3, ["build", "check", "third"]),
        (["repair", "retry"], False, 2, ["build", "check"]),
        (["implement_patch", "retry"], True, 1, ["build", "check"]),
    ])
    def test_slice_limit_across_routes_and_reservation_cycles(self, tmp_path, enabled, operations, serial, limit, expected):
        spec = specification()
        spec["slices"][0]["repairs"]["max_retries"] = limit
        payload = encode(spec)
        path = packet(tmp_path / "p", reference(payload))
        def edit(routes):
            if len(operations) == 3:
                routes.append(dict(routes[1], stage="third", write_paths=["out/third"]))
            assert len(routes) == len(operations)
            for index, (route, operation) in enumerate(zip(routes, operations)):
                route.update(operation=operation, retry=0)
                if serial and index:
                    route["depends_on"] = [{"stage": routes[index - 1]["stage"], "role": "worker"}]
        rewrite_routes(path, edit)
        inputs = facts(payload)
        inputs["estimated_usage"]["third/worker"] = {"tokens": 4}
        result, calls, _ = invoke(path, lambda: inputs)
        assert sorted(call[1]["stage"] for call in calls) == sorted(expected)
        assert len(result["advance"]["attempts"]) == len(expected)
        assert [row["status"] for row in result["advance"]["routes"]][:len(expected)] == ["COMPLETED"] * len(expected)
        if len(expected) < len(operations):
            assert result["advance"]["routes"][len(expected)]["status"] == "HOLD"

    @pytest.mark.parametrize("settlement", ["COMPLETED", "FAILED", "HOLD", "RESERVED"])
    @pytest.mark.parametrize("limit", [1, 2])
    def test_all_prior_attempt_statuses_consume_slice_limit(self, tmp_path, enabled, settlement, limit):
        spec = specification()
        spec["slices"][0]["repairs"]["max_retries"] = limit
        payload = encode(spec)
        path = packet(tmp_path / "p", reference(payload))
        rewrite_routes(path, lambda routes: [route.update(operation="retry") for route in routes])
        # Seed a real persisted reservation/outcome. Even failed or held work
        # consumed an attempt; an in-flight reservation must occupy it once.
        def dispatch(*_):
            return {"status": settlement if settlement != "RESERVED" else "HOLD",
                    "evidence_ref": "fixture:adapter", "reason": "fixture:held"}
        status.advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                       authorize=lambda _, route, __: route["stage"] == "build", dispatch=dispatch,
                       mission_context=lambda: facts(payload))
        if settlement == "RESERVED":
            state_path = path.parent / "run-state.md"
            state = status._json_block(status._section(state_path, "routing observations"))
            state["advance"]["attempts"][0]["status"] = "RESERVED"
            state_path.write_text("## routing observations\n" + FENCE + "json\n" + json.dumps(state)
                                  + "\n" + FENCE + "\n", encoding="utf-8")
        result, calls, unchanged = invoke(path, lambda: facts(payload))
        assert [call[1]["stage"] for call in calls] == (["check"] if limit == 2 else [])
        assert unchanged == (limit == 1)
        assert result["advance"]["routes"][1]["status"] == ("COMPLETED" if limit == 2 else "HOLD")

    @pytest.mark.parametrize("record,expected", [
        ("missing", 0), (None, 0), ({"other_packet_attempts": 0, "complete": False, "evidence_ref": "fixture"}, 0),
        ({"other_packet_attempts": None, "complete": True, "evidence_ref": "fixture"}, 0),
        ({"other_packet_attempts": True, "complete": True, "evidence_ref": "fixture"}, 0),
        ({"other_packet_attempts": -1, "complete": True, "evidence_ref": "fixture"}, 0),
        ({"other_packet_attempts": 0, "complete": True}, 0),
        ({"other_packet_attempts": 1, "complete": True, "evidence_ref": "fixture:other-packet"}, 0),
        ({"other_packet_attempts": 0, "complete": True, "evidence_ref": "fixture:only-packet"}, 1),
    ])
    def test_cross_packet_count_requires_complete_controller_fact(self, tmp_path, enabled, record, expected):
        spec = specification()
        spec["slices"][0]["repairs"]["max_retries"] = 1
        payload = encode(spec)
        path = packet(tmp_path / "p", reference(payload))
        rewrite_routes(path, lambda routes: [route.update(operation="retry") for route in routes])
        inputs = facts(payload)
        if record == "missing":
            inputs.pop("slice_retry_usage")
        else:
            inputs["slice_retry_usage"]["a"] = record
        result, calls, _ = invoke(path, lambda: inputs)
        assert [call[1]["stage"] for call in calls] == (["build"] if expected else [])
        if not expected:
            assert result["advance"]["routes"][0]["status"] == "HOLD"

    def test_unknown_declaration_then_unreadable_stays_unknown(self, tmp_path, monkeypatch, plan_policy):
        from threading import Event

        release = Event()
        queries = []
        def query(_):
            queries.append(True)
            if len(queries) == 1:
                return "enabled", "fixture:Owner-enablement"
            if len(queries) == 2:
                raise ValueError("fixture:duplicate Mission declaration")
            raise PermissionError("fixture:PLAN unavailable after UNKNOWN")
        monkeypatch.setattr(current, "mission_grant_mode", query)
        payload = encode(specification())
        path = packet(tmp_path / "p", reference(payload))
        def edit(routes):
            routes.append(dict(routes[1], stage="third", write_paths=["out/third"],
                               depends_on=[{"stage": stage, "role": "worker"} for stage in ("build", "check")]))
        rewrite_routes(path, edit)
        calls = []
        def dispatch(_, route, __, ___):
            calls.append(route["stage"])
            if route["stage"] == "check":
                assert release.wait(5), "second observation must release the running invocation"
            return {"status": "COMPLETED", "evidence_ref": "fixture:adapter"}
        def context():
            if len(queries) >= 2:
                release.set()
            inputs = facts(payload)
            inputs["estimated_usage"]["third/worker"] = {"tokens": 4}
            return dict(inputs, revoked=len(queries) >= 2)
        result = status.advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                                authorize=lambda *_: True, dispatch=dispatch, mission_context=context)
        assert sorted(calls) == ["build", "check"]
        assert result["mission_grant"]["mode"] == "UNKNOWN"
        assert [row["status"] for row in result["advance"]["routes"]] == ["COMPLETED", "COMPLETED", "HOLD"]

    @pytest.mark.parametrize("history", [None, [], [{"stage": "missing", "role": "worker", "status": "COMPLETED",
                                                   "attempt_id": UUID(int=1).hex}],
        [{"stage": "build", "role": "worker", "status": "UNKNOWN", "attempt_id": UUID(int=1).hex}],
        [{"role": "worker", "status": "COMPLETED", "attempt_id": UUID(int=1).hex}]])
    def test_incomplete_history_locally_holds_retry(self, tmp_path, enabled, history):
        payload = encode(specification())
        path = packet(tmp_path / "p", reference(payload))
        rewrite_routes(path, lambda routes: routes[1].update(operation="retry"))
        document = path.read_text(encoding="utf-8")
        _, routing = status._packet(document)
        # Missing advance is unknown, rather than an invented empty history.
        state = {"advance": None} if history == [] else {"advance": {"attempts": history}}
        report = status._mission_grant_report(document, routing, lambda: facts(payload),
                                              {("check", "worker")}, state=state)
        assert report["shadow"]["decision"] == "STOP"
        assert report["shadow"]["slices"][0]["requests"][0]["decision"] == "LOCAL_HOLD"

    def test_correction_lane_history_consumes_retry_quota(self, tmp_path, enabled):
        payload = encode(specification())
        path = packet(tmp_path / "p", reference(payload))
        document = path.read_text(encoding="utf-8")
        _, routing = status._packet(document)
        routing["routes"][0]["repair_for"] = {"stage": "review", "role": "reviewer"}
        routing["routes"][1]["operation"] = "retry"
        state = {"advance": {"attempts": [{"stage": "build", "role": "worker", "status": "HOLD",
                                          "attempt_id": UUID(int=1).hex}]}}
        inputs = facts(payload)
        inputs["slice_retry_usage"]["a"]["other_packet_attempts"] = 1
        report = status._mission_grant_report(document, routing, lambda: inputs,
                                              {("check", "worker")}, state=state)
        assert report["shadow"]["slices"][0]["requests"][0]["decision"] == "LOCAL_HOLD"

    def test_caller_denied_retry_does_not_consume_quota(self, tmp_path, enabled):
        spec = specification()
        spec["slices"][0]["repairs"]["max_retries"] = 1
        payload = encode(spec)
        path = packet(tmp_path / "p", reference(payload))
        rewrite_routes(path, lambda routes: [route.update(operation="retry") for route in routes])
        result, calls, _ = invoke(path, lambda: facts(payload),
                                 authorize=lambda _, route, __: route["stage"] == "check")
        assert [call[1]["stage"] for call in calls] == ["check"]
        assert [row["status"] for row in result["advance"]["routes"]] == ["HOLD", "COMPLETED"]
