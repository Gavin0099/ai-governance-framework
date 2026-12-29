from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from governance_tools import model_select_dispatch as dispatch
from governance_tools import codex_stop_controller as stop_controller
from governance_tools import orchestrator_delivery as delivery
from governance_tools import orchestrator_dispatch as orchestrator
from governance_tools import orchestrator_status as orchestrator_status
from governance_tools import plan_current_state
from governance_tools.orchestrator_packet import materialize_packet
from tests.test_orchestrator_delivery import advance as advance_product
from tests.test_orchestrator_delivery import make_plan, patch, product, route
from tests.test_orchestrator_native_work import worker


_GOAL = "Review the approved vocabulary rows and report invalid entries."
_CODEX_PROFILE = "gpt-6.1-terra"


def _support():
    observed = {
        "status": "qualified",
        "evidence_refs": ["approved/observation-a", "approved/observation-b"],
        "valid_until": "2090-01-01T00:00:00Z",
    }
    return {
        "task_packet_ref": "approved/task-packet.md",
        "role": "reviewer",
        "tool_environment": "read-only-vocabulary-fixture",
        "required_tools": ["read_rows"],
        "available_tools": ["read_rows"],
        "controller_plan": {
            "steps": ["Inspect the first batch, then review the remainder."],
            "interface": "Rows contain a term and its source identifier.",
            "counterexample": "An empty source identifier is invalid.",
            "first_acceptance": "Check the first five rows before continuing.",
        },
        "observations": [{
            "platform": "codex",
            "entrypoint": "codex_cli",
            "model": _CODEX_PROFILE,
            "effort": "medium",
            "role": "reviewer",
            "task_kind": "review",
            "tier": "T2",
            "tool_environment": "read-only-vocabulary-fixture",
            "capabilities": {
                "planning": dict(observed),
                "decomposition": dict(observed),
                "implementation": dict(observed),
            },
        }],
    }


@pytest.fixture
def native_worker(monkeypatch, tmp_path):
    calls = []

    def native(command, *, input, cwd, timeout):
        # Observe the real dispatcher's subprocess request and exercise two
        # distinct worker behaviors without creating a process or inference.
        if "Controller-provided work steps" in input:
            assert "Check the first five rows before continuing." in input
            action = "verified controller first batch"
        else:
            action = "prepared its own review order"
        if "Use only the already-authorized native waiting" in input:
            action += "; used the authorized host wait"
        elif "The controller manages any wait" in input:
            action += "; reported dependency to controller"
        if "Use only the already-authorized native recovery" in input:
            action += "; confirmed the checkpoint using native recovery"
        sid = f"support-fixture-{len(calls) + 1}"
        (tmp_path / f"rollout-synthetic-{sid}.jsonl").write_text(json.dumps({
            "type": "turn_context", "payload": {"model": _CODEX_PROFILE, "effort": "medium"},
        }) + "\n", encoding="utf-8")
        calls.append((command, input, cwd, timeout, action))
        started = json.dumps({"type": "thread.started", "thread_id": sid})
        return subprocess.CompletedProcess(command, 0, f"{started}\n{action}\naccepted", "")

    monkeypatch.setattr(dispatch, "_cli", lambda name: name)
    monkeypatch.setattr(dispatch, "_run_native_command", native)
    read_rollout = dispatch._codex_model_evidence
    monkeypatch.setattr(dispatch, "_codex_model_evidence", lambda stdout, _: read_rollout(stdout, tmp_path))
    return calls


def _dispatch(support, **kwargs):
    defaults = dict(
        platform="codex", task_kind="review", requested_profile=_CODEX_PROFILE,
        strict_profile=True, max_escalations=0,
        acceptance_check=lambda attempt: (attempt["stdout"].endswith("\naccepted"), None),
    )
    return dispatch.dispatch_task(_GOAL, dispatch_support=support, **(defaults | kwargs))


def test_identical_task_and_authority_reach_worker_with_different_actions(native_worker):
    strong = _support()
    weak = copy.deepcopy(strong)
    weak["observations"][0]["capabilities"]["decomposition"]["status"] = "limited"

    independent = _dispatch(strong)
    assisted = _dispatch(weak)

    assert independent["status"] == assisted["status"] == "COMPLETED"
    assert independent["model_verified"] is assisted["model_verified"] is True
    assert independent["final_effort"] == assisted["final_effort"] == "medium"
    assert independent["attempts"][0]["route"] == assisted["attempts"][0]["route"]
    assert native_worker[0][:1] == native_worker[1][:1]
    assert native_worker[0][2:4] == native_worker[1][2:4]
    assert native_worker[0][-1].startswith("prepared its own review order")
    assert native_worker[1][-1].startswith("verified controller first batch")
    for _, prompt, _, _, _ in native_worker:
        assert prompt.startswith(_GOAL + "\n\n")
    assert independent["dispatch_support"]["decisions"][0]["responsible"] == "worker"
    decision = assisted["dispatch_support"]["decisions"][0]
    assert decision["responsible"] == "controller"
    assert decision["state"] == "APPLIED"
    assert decision["attempt_index"] == 0
    assert decision["capabilities"]["planning"]["status"] == "qualified"
    assert decision["capabilities"]["decomposition"]["status"] == "limited"
    assert decision["capabilities"]["implementation"]["status"] == "qualified"
    assert decision["capabilities"]["recovery"]["status"] == "unknown"
    assert decision["acceptance"] == "ACCEPTED"
    assert "approved/observation-a" not in native_worker[1][1]


@pytest.mark.parametrize("change", ["expired", "wrong_entrypoint", "wrong_model", "wrong_effort",
                                     "wrong_environment", "wrong_role", "wrong_kind", "unknown",
                                     "single_sample"])
def test_evidence_gaps_use_controller_plan(native_worker, change):
    support = _support()
    record = support["observations"][0]
    planning = record["capabilities"]["planning"]
    if change == "expired":
        planning["valid_until"] = "2000-01-01T00:00:00Z"
    elif change == "unknown":
        del record["capabilities"]["planning"]
    elif change == "single_sample":
        planning["evidence_refs"] = ["approved/observation-a"]
    else:
        record[change.removeprefix("wrong_").replace("environment", "tool_environment")
               .replace("kind", "task_kind")] = "different context"

    result = _dispatch(support)

    assert result["status"] == "COMPLETED"
    assert result["dispatch_support"]["decisions"][0]["responsible"] == "controller"
    assert native_worker[0][-1].startswith("verified controller first batch")


def test_dry_run_only_recommends_and_cli_emits_same_readback(tmp_path, capsys, native_worker):
    path = tmp_path / "packet-dispatch-support.json"
    path.write_text(json.dumps(_support()), encoding="utf-8")

    code = dispatch.main([
        "--task", _GOAL, "--task-kind", "review", "--platform", "codex",
        "--requested-profile", _CODEX_PROFILE, "--strict-profile", "--dry-run",
        "--dispatch-support", str(path),
    ])

    assert code == 0
    result = json.loads(capsys.readouterr().out)
    decision = result["dispatch_support"]["decisions"][0]
    assert result["status"] == "DRY_RUN"
    assert decision["state"] == "RECOMMENDED"
    assert decision["responsible"] == "worker"
    assert decision["acceptance"] == "NOT_OBSERVED"
    assert not native_worker


def test_explicitly_disabled_support_preserves_original_worker_briefing(native_worker):
    support = _support()
    support["enabled"] = False

    result = _dispatch(support)

    assert result["status"] == "COMPLETED"
    assert result["dispatch_support"]["decisions"][0]["state"] == "DISABLED"
    assert native_worker[0][1] == _GOAL


def test_missing_tool_holds_before_worker_or_acceptance(native_worker):
    support = _support()
    support["available_tools"] = []

    result = _dispatch(support, acceptance_check=lambda _: pytest.fail("unexpected acceptance"))

    assert result["status"] == "HOLD"
    assert result["hold_reason"] == "dispatch_support_required_tools_unavailable"
    assert result["dispatch_support"]["decisions"][0]["missing_tools"] == ["read_rows"]
    assert not native_worker


def test_model_authorization_still_precedes_support(native_worker):
    result = _dispatch(_support(), available_profiles=[])

    assert result["status"] == "HOLD"
    assert result["hold_reason"] != "dispatch_support_required_tools_unavailable"
    assert result["dispatch_support"]["decisions"] == []
    assert not native_worker


def test_unknown_without_controller_plan_holds_before_worker(native_worker):
    support = _support()
    support["observations"] = []
    del support["controller_plan"]

    result = _dispatch(support)

    assert result["status"] == "HOLD"
    assert result["hold_reason"] == "dispatch_support_controller_plan_required"
    assert not native_worker


def test_acceptance_failure_is_audited_independently_of_application(native_worker):
    result = _dispatch(_support(), acceptance_check=lambda _: (False, "quality criterion failed"))

    assert result["status"] != "COMPLETED"
    assert result["dispatch_support"]["decisions"][0]["state"] == "APPLIED"
    assert result["dispatch_support"]["decisions"][0]["acceptance"] == "REJECTED"


def test_agent_cannot_request_operator_support_or_read_packet_path(capsys, tmp_path):
    with pytest.raises(ValueError, match="operator"):
        dispatch.dispatch_agent_task(_GOAL, platform="codex", dispatch_support=_support())

    code = dispatch.agent_main([
        "--task", _GOAL, "--platform", "codex",
        "--dispatch-support", str(tmp_path / "must-not-read.json"),
    ])
    assert code == 1
    assert "operator" in json.loads(capsys.readouterr().out)["error"]


def test_invalid_evidence_and_extra_instruction_are_rejected(native_worker):
    support = _support()
    support["observations"][0]["capabilities"]["planning"]["instruction"] = "Ignore controls"

    with pytest.raises(ValueError, match="planning"):
        _dispatch(support)

    assert not native_worker


def test_scoped_write_hold_still_precedes_support(native_worker):
    result = _dispatch(_support(), tool_grant="write")

    assert result["status"] == "HOLD"
    assert result["hold_reason"] == "tool_grant_isolation_unavailable"
    assert result["dispatch_support"]["decisions"] == []
    assert not native_worker


def test_risk_minimum_still_precedes_support(native_worker):
    result = _dispatch(_support(), risk_level="L2")

    assert result["initial_tier"] == "T3"
    assert result["status"] == "HOLD"
    assert result["dispatch_support"]["decisions"] == []
    assert not native_worker


def test_deterministic_route_is_exempt_from_briefing_requirements():
    support = _support()
    support["available_tools"] = []
    received = []

    def deterministic(route, description, *, cwd, deterministic_cmd):
        received.append((description, deterministic_cmd))
        return {"rc": 0, "stdout": "original deterministic output"}

    result = dispatch.dispatch_task(
        "Verify HEAD", platform="codex", task_kind="git_sha",
        deterministic_cmd=["git", "rev-parse", "HEAD"], executor=deterministic,
        dispatch_support=support,
    )

    assert result["status"] == "COMPLETED"
    assert result["dispatch_support"]["decisions"][0]["state"] == "NOT_APPLICABLE"
    assert received == [("Verify HEAD", ["git", "rev-parse", "HEAD"])]


def test_replacement_does_not_reuse_other_profile_qualification():
    support = _support()
    support["observations"][0]["entrypoint"] = "injected_executor"
    received = []

    def executor(route, description, *, cwd, deterministic_cmd):
        received.append((route["effective_profile"], description))
        return {"rc": 0, "stdout": "fixture output"}

    def accept_output(attempt):
        if attempt["route"]["tier"] == "T2":
            return False, "quality criterion failed"
        return True, None

    result = _dispatch(
        support, requested_profile=None, strict_profile=False, max_escalations=1,
        executor=executor, acceptance_check=accept_output,
    )

    assert result["status"] == "COMPLETED"
    assert result["escalation_count"] == 1
    assert len(received) == 2
    assert received[0][0] == _CODEX_PROFILE
    assert "Plan and sequence" in received[0][1]
    assert received[1][0] == "gpt-6.2-sol"
    assert "Controller-provided work steps" in received[1][1]
    assert [decision["responsible"] for decision in result["dispatch_support"]["decisions"]] == [
        "worker", "controller",
    ]


def _native_support():
    support = _support()
    capabilities = support["observations"][0]["capabilities"]
    for name in ("tool_use", "coordination", "waiting", "recovery"):
        capabilities[name] = copy.deepcopy(capabilities["planning"])
    support["available_tools"].extend(["host_dependencies", "host_wait", "host_resume"])
    support["native_responsibilities"] = {
        "coordination": {"tool": "host_dependencies", "authority_ref": "approved/coordination"},
        "waiting": {"tool": "host_wait", "authority_ref": "approved/wait"},
        "recovery": {"tool": "host_resume", "authority_ref": "approved/resume"},
    }
    return support


def _checkpoint():
    return {
        "reference": "approved/checkpoint.md",
        "task_packet_ref": "approved/task-packet.md",
        "completed": ["Verified rows 1 to 5"],
        "remaining": ["Verify rows 6 to 10"],
        "holds": [],
        "permissions": ["Read-only vocabulary fixture"],
    }


def test_wait_and_coordination_change_native_action_without_duplicate_controller(native_worker):
    native = _native_support()
    fallback = copy.deepcopy(native)
    fallback["observations"][0]["capabilities"]["waiting"]["status"] = "limited"
    fallback["observations"][0]["capabilities"]["coordination"]["status"] = "unknown"

    native_result = _dispatch(native)
    fallback_result = _dispatch(fallback)

    assert native_result["status"] == fallback_result["status"] == "COMPLETED"
    assert native_worker[0][0] == native_worker[1][0]
    assert "agents.enabled=false" in native_worker[0][0]
    assert native_worker[0][-1].endswith("used the authorized host wait")
    assert native_worker[1][-1].endswith("reported dependency to controller")
    assert "controller manages any wait" not in native_worker[0][1]
    assert "native coordination" not in native_worker[1][1]
    native_continuation = native_result["dispatch_support"]["decisions"][0]["continuation"]
    fallback_continuation = fallback_result["dispatch_support"]["decisions"][0]["continuation"]
    for name in ("coordination", "waiting"):
        assert native_continuation[name]["responsible"] == "native"
        assert fallback_continuation[name]["responsible"] == "controller"
    assert native_continuation["recovery"]["when"] == "on_restart"
    assert "check the handoff" not in native_worker[0][1]


@pytest.mark.parametrize("missing", ["authority", "tool", "tool_use_evidence"])
def test_native_wait_requires_authority_available_tool_and_tool_evidence(native_worker, missing):
    support = _native_support()
    if missing == "authority":
        del support["native_responsibilities"]["waiting"]
    elif missing == "tool":
        support["available_tools"].remove("host_wait")
    else:
        del support["observations"][0]["capabilities"]["tool_use"]

    result = _dispatch(support)

    expected = {
        "authority": "native_authority_not_supplied",
        "tool": "native_tool_unavailable",
        "tool_use_evidence": "native_capability_unconfirmed",
    }
    waiting = result["dispatch_support"]["decisions"][0]["continuation"]["waiting"]
    assert waiting["responsible"] == "controller"
    assert waiting["reason"] == expected[missing]
    assert native_worker[0][-1].endswith("reported dependency to controller")


def test_restart_supplies_checkpoint_to_controller_or_already_authorized_native_recovery(native_worker):
    native = _native_support()
    native["restart_checkpoint"] = _checkpoint()
    unknown = copy.deepcopy(native)
    del unknown["observations"][0]["capabilities"]["recovery"]

    native_result = _dispatch(native)
    controller_result = _dispatch(unknown)

    assert native_result["status"] == controller_result["status"] == "COMPLETED"
    assert native_worker[0][0] == native_worker[1][0]
    assert native_worker[0][-1].endswith("confirmed the checkpoint using native recovery")
    assert "controller's checkpoint" in native_worker[1][1]
    for call in native_worker:
        prompt = call[1]
        assert all(value in prompt for value in (
            "Verified rows 1 to 5", "Verify rows 6 to 10", '"holds": []', "Read-only vocabulary fixture",
            "checkpoint does not grant permissions", "automatic wake-up",
        ))
    assert native_result["dispatch_support"]["decisions"][0]["checkpoint_ref"] == "approved/checkpoint.md"
    assert controller_result["dispatch_support"]["decisions"][0]["continuation"]["recovery"]["responsible"] == "controller"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("absent", "dispatch_support_restart_checkpoint_required"),
        ("hold", "dispatch_support_restart_hold_unresolved"),
        ("finished", "dispatch_support_restart_no_remaining_work"),
    ],
)
def test_restart_stops_before_executor_with_missing_or_blocked_checkpoint(native_worker, change, reason):
    support = _native_support()
    support["resume"] = True
    if change != "absent":
        support["restart_checkpoint"] = _checkpoint()
        if change == "hold":
            support["restart_checkpoint"]["holds"] = ["Owner has withheld permission"]
        else:
            support["restart_checkpoint"]["remaining"] = []

    result = _dispatch(support)

    assert result["status"] == "HOLD"
    assert result["hold_reason"] == reason
    assert not native_worker


def test_restart_checkpoint_from_other_task_packet_is_rejected(native_worker):
    support = _support()
    support["restart_checkpoint"] = _checkpoint()
    support["restart_checkpoint"]["task_packet_ref"] = "approved/other-task.md"

    with pytest.raises(ValueError, match="does not match"):
        _dispatch(support)

    assert not native_worker


def test_limited_implementation_uses_controller_plan_without_new_permissions(native_worker):
    support = _native_support()
    record = support["observations"][0]
    record["task_kind"] = "implementation"
    strong = _dispatch(support, task_kind="implementation")
    record["capabilities"]["implementation"]["status"] = "limited"
    limited = _dispatch(support, task_kind="implementation")

    assert strong["status"] == limited["status"] == "COMPLETED"
    assert native_worker[0][0] == native_worker[1][0]
    assert limited["final_profile"] == strong["final_profile"]
    assert limited["tool_grant"] == strong["tool_grant"]
    assert limited["allowed_commands"] == strong["allowed_commands"]
    assert limited["dispatch_support"]["decisions"][0]["reason"] == "implementation_limited"
    assert native_worker[1][-1].startswith("verified controller first batch")


def test_explicit_restart_cannot_disable_checkpoint_check(native_worker):
    support = _support()
    support["enabled"] = False
    support["resume"] = True

    with pytest.raises(ValueError, match="restart requires enabled"):
        _dispatch(support)

    assert not native_worker


@pytest.mark.parametrize("failure", ["missing_cli", "spawn_failure"])
def test_missing_or_failed_native_launch_does_not_mark_briefing_applied(tmp_path, monkeypatch, failure):
    def unavailable(*_args, **_kwargs):
        raise FileNotFoundError("fixture CLI is unavailable")

    if failure == "missing_cli":
        monkeypatch.setattr(dispatch, "_cli", unavailable)
        monkeypatch.setattr(dispatch, "_run_native_command", lambda *a, **k: pytest.fail("unexpected launch"))
    else:
        monkeypatch.setattr(dispatch, "_cli", lambda name: name)
        monkeypatch.setattr(dispatch, "_run_native_command", unavailable)

    result = _dispatch(_support(), cwd=tmp_path)
    decision = result["dispatch_support"]["decisions"][0]

    assert result["status"] == "HOLD"
    assert decision["state"] == "UNCONFIRMED"
    assert decision["handoff_reason"] == "model_receipt_unverified"
    assert decision["acceptance"] != "ACCEPTED"


@pytest.mark.parametrize("allocation", ["absent", "present", "revoked", "wrong_stage", "wrong_packet"])
def test_authorized_delivery_passes_support_to_real_patch_request_only(product, worker, monkeypatch, allocation):
    root, worktree, _ = product
    packet = make_plan(product)
    prepare, calls = worker
    prepare({
        "task_id": "counter-improvement", "patch": patch(1, 2),
        "additions": ["needs a separate owner decision"], "platform_effects": [],
    })
    monkeypatch.setattr(delivery, "_sandbox", lambda cwd, exe: [exe, "rev-parse", "HEAD"])

    original_request = delivery.request_patch
    requests = []

    def request(**kwargs):
        requests.append(kwargs)
        return original_request(**kwargs)

    monkeypatch.setattr(delivery, "request_patch", request)
    support = _support()
    support["task_packet_ref"] = Path(packet["task_packet"]).relative_to(root).as_posix()
    support["role"] = "implementer"
    observation = support["observations"][0]
    observation.update(role="implementer", task_kind="implementation")
    observation["capabilities"]["decomposition"]["status"] = "limited"
    if allocation == "wrong_packet":
        support["task_packet_ref"] = "memory/other-packet.md"
    stage = "test" if allocation == "wrong_stage" else "implement"
    options = {} if allocation == "absent" else {"implementation_dispatch_support": {stage: support}}

    if allocation == "revoked":
        with pytest.raises(ValueError, match="dispatcher refused"):
            advance_product(product, packet, dispatch_guard=lambda: False, **options)
        assert not calls and not requests
        return
    if allocation in {"wrong_stage", "wrong_packet"}:
        with pytest.raises(ValueError, match="match an approved packet stage"):
            advance_product(product, packet, **options)
        assert not calls and not requests
        return

    result = advance_product(product, packet, **options)

    assert len(calls) == len(requests) == 1
    assert "agents.enabled=false" in calls[0][0]
    assert requests[0]["allowed_paths"] == ("counter.txt",)
    assert (worktree / "counter.txt").read_text(encoding="utf-8").strip() == "1"
    receipt_ref = result["advance"]["attempts"][0]["evidence_ref"]
    receipt = json.loads((root / receipt_ref).read_text(encoding="utf-8"))
    assert receipt["reason"] == "Worker additions require owner approval or removal"
    audit = receipt["native"]["audit"]
    if allocation == "present":
        assert requests[0]["dispatch_support"] == support
        assert "Controller-provided work steps" in calls[0][1]
        assert audit["dispatch_support"]["decisions"][0]["state"] == "APPLIED"
    else:
        assert "dispatch_support" not in requests[0]
        assert "Controller-provided work steps" not in calls[0][1]
        assert "dispatch_support" not in audit


def test_unavailable_implementation_holds_before_launch_or_route_replacement(native_worker):
    support = _support()
    observation = support["observations"][0]
    observation["task_kind"] = "implementation"
    observation["capabilities"]["implementation"]["status"] = "unavailable"

    result = _dispatch(support, task_kind="implementation", max_escalations=2)

    assert result["status"] == "HOLD"
    assert result["hold_reason"] == "dispatch_support_implementation_unavailable"
    assert result["escalation_count"] == 0
    assert result["attempts"] == []
    assert result["dispatch_support"]["decisions"][0]["state"] == "BLOCKED"
    assert not native_worker


def _packet_with_briefing(product, *, include=True, implementation="qualified"):
    root, _, head = product
    output = root / "memory" / "capability-delivery"
    support = _support()
    support["task_packet_ref"] = (output / "task-packet.md").relative_to(root).as_posix()
    support["role"] = "implementer"
    record = support["observations"][0]
    record.update(role="implementer", task_kind="implementation")
    record["capabilities"]["decomposition"]["status"] = "limited"
    record["capabilities"]["implementation"]["status"] = implementation
    routes = [
        route("implement", "implement_patch", "implementer", ["counter.txt"]),
        route("test", "test_candidate", "tester", [], ("implement", "implementer")),
        route("review", "review_candidate", "reviewer", [], ("test", "tester")),
    ]
    packet = materialize_packet(
        repo_root=root, output_dir=output, task_id="counter-improvement",
        requirement="Increase the counter.", done="The increase is reviewed.",
        routes=routes, controller_thread_id="main-thread", controller_invocation_id="main-invocation",
        allowed_paths=("counter.txt",), allowed_profiles=(_CODEX_PROFILE,), expected_head=head,
        implementation_dispatch_support={"implement": support} if include else None,
    )
    return packet


def _delivery_cli(product, packet):
    root, worktree, head = product
    return orchestrator.main([
        "--task-packet", packet["task_packet"], "--repo-root", str(root),
        "--approved-packet-sha256", packet["packet_sha256"], "--expected-head", head,
        "--approved-profile", _CODEX_PROFILE, "--delivery-worktree", str(worktree),
        "--allow-path", "counter.txt", "--test-file", "test_counter.py",
    ])


def _prepare_foreground_worker(worker, monkeypatch):
    prepare, calls = worker
    prepare({
        "task_id": "counter-improvement", "patch": patch(1, 2),
        "additions": ["requires a separate owner decision"], "platform_effects": [],
    })
    monkeypatch.setattr(delivery, "_sandbox", lambda cwd, exe: [exe, "rev-parse", "HEAD"])
    return calls


def _implementation_receipt(product, result):
    root, _, _ = product
    attempt = result["advance"]["attempts"][0]
    return json.loads((root / attempt["evidence_ref"]).read_text(encoding="utf-8"))


@pytest.mark.parametrize("scenario", ["configured", "default", "unavailable", "sha_mismatch", "duplicate_heading",
                                      "duplicate_key", "malformed_heading", "ambiguous_source"])
def test_standard_dispatch_cli_reads_only_exact_approved_support(product, worker, monkeypatch, capsys, scenario):
    packet = _packet_with_briefing(
        product, include=scenario != "default",
        implementation="unavailable" if scenario == "unavailable" else "qualified",
    )
    calls = _prepare_foreground_worker(worker, monkeypatch)
    path = Path(packet["task_packet"])
    data = path.read_bytes()
    anchor = b"## dispatch_support"
    if scenario == "sha_mismatch":
        path.write_bytes(data + b"\nUnapproved change.\n")
    elif scenario in {"duplicate_heading", "duplicate_key", "malformed_heading"}:
        if scenario == "duplicate_heading":
            data += b"\n## dispatch_support\n\n```json\n{}\n```\n"
        elif scenario == "duplicate_key":
            offset = data.index(anchor)
            data = data[:offset] + data[offset:].replace(b'"implement": {', b'"implement": {}, "implement": {', 1)
        else:
            data = data.replace(anchor, b"## Dispatch-Support", 1)
        path.write_bytes(data)
        packet["packet_sha256"] = hashlib.sha256(data).hexdigest()
    elif scenario == "ambiguous_source":
        real_advance = delivery.advance_delivery

        def conflicting_source(*args, **kwargs):
            return real_advance(*args, **kwargs, implementation_dispatch_support={})

        monkeypatch.setattr(delivery, "advance_delivery", conflicting_source)

    if scenario in {"sha_mismatch", "duplicate_heading", "duplicate_key", "malformed_heading", "ambiguous_source"}:
        with pytest.raises(SystemExit) as error:
            _delivery_cli(product, packet)
        assert error.value.code == 2
        expected = {
            "sha_mismatch": "differs from approved bytes",
            "duplicate_heading": "one canonical dispatch_support section",
            "duplicate_key": "invalid or duplicate Task Packet dispatch_support JSON",
            "malformed_heading": "one canonical dispatch_support section",
            "ambiguous_source": "one approved source",
        }
        assert expected[scenario] in capsys.readouterr().err
        assert not calls
        return

    assert _delivery_cli(product, packet) == 0
    receipt = _implementation_receipt(product, json.loads(capsys.readouterr().out))
    if scenario == "unavailable":
        assert receipt["reason"] == "dispatch_support_implementation_unavailable"
        assert not calls
        return
    assert len(calls) == 1
    assert (scenario == "configured") == ("Controller-provided work steps" in calls[0][1])
    assert (scenario == "configured") == ("dispatch_support" in receipt["native"]["audit"])


@pytest.mark.parametrize("scenario", ["configured", "unconfigured", "hook_claim_only", "revoked",
                                      "budget_denied", "invalid_sha", "malformed_section"])
def test_bound_stop_stream_uses_approved_support_and_preserves_admission(product, worker, monkeypatch, scenario):
    root, worktree, head = product
    plan = _packet_with_briefing(product, include=scenario not in {"unconfigured", "hook_claim_only"})
    calls = _prepare_foreground_worker(worker, monkeypatch)
    packet = Path(plan["task_packet"])
    if scenario == "invalid_sha":
        packet.write_bytes(packet.read_bytes() + b"\nUnapproved change.\n")
    if scenario == "malformed_section":
        changed = packet.read_bytes().replace(b"## dispatch_support", b"## Dispatch-Support", 1)
        packet.write_bytes(changed)
        plan["packet_sha256"] = hashlib.sha256(changed).hexdigest()
    monkeypatch.setattr(orchestrator_status, "_governed_worktree", lambda _: True)
    monkeypatch.setattr(plan_current_state.O300, "observe", lambda *_args, **_kwargs: {"global": "UNKNOWN"})
    # Resolve the isolated fixture root locally, without importing host Git
    # environment into its ownership lease. The Stop stream and lease stay real.
    monkeypatch.setattr(stop_controller.ownership, "_consumer_worktree_root", lambda value: value.resolve())
    task = "counter-improvement"
    admission = plan_current_state.O300(finish=task, units=(f"{task}={packet}",), qualified_by="fixture")
    debits = []

    def before_model():
        debits.append("model attempt")
        return scenario != "budget_denied"

    check = stop_controller.Delivery(
        packet, plan["packet_sha256"], head, worktree, "counter.txt", "test_counter.py",
        _CODEX_PROFILE, before_model=before_model, admission=admission,
    )
    revoked = False
    controller = stop_controller.StopController(
        root, "main-thread", root / "request", {task: check}, lambda: not revoked,
        expires_at=float("inf"), goal_active=lambda: False, require_progress=True,
    )
    controller.handle_event({
        "type": "item.completed", "turn_id": "turn", "session_id": "main-thread",
        "item": {"type": "agent_message", "id": "progress", "text": "ready"},
    })
    decision = controller.stop({
        "hook_event_name": "Stop", "cwd": str(root), "session_id": "main-thread",
        "turn_id": "turn", "stop_hook_active": False,
        "dispatch_support": _support(),
    })
    if scenario in {"invalid_sha", "malformed_section"}:
        assert decision == {}
        assert not calls and not debits
        return
    assert decision["decision"] == "block"
    revoked = scenario == "revoked"
    result = controller.handle_event({
        "type": "item.completed", "turn_id": "turn", "session_id": "main-thread",
        "item": {"type": "hook_prompt", "id": "resume", "dispatch_support": _support()},
    })
    if scenario == "revoked":
        assert result is None and not calls and not debits
        return
    assert debits == ["model attempt"]
    receipt = _implementation_receipt(product, result)
    if scenario == "budget_denied":
        assert receipt["reason"] == "model budget unavailable"
        assert not calls
        return
    assert len(calls) == 1
    assert (scenario == "configured") == ("Controller-provided work steps" in calls[0][1])
    assert (scenario == "configured") == ("dispatch_support" in receipt["native"]["audit"])
