from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess

import pytest

from governance_tools import orchestrator_packet
from governance_tools.composed_hook import _git_environment
from governance_tools.orchestrator_status import _json_block, _packet, _section, advance, evaluate


@pytest.fixture
def worktree(tmp_path):
    repo = tmp_path / "consumer with spaces"
    repo.mkdir()
    repo = repo.resolve()
    for argv in (
        ("init", "-q"),
        ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "fixture"),
    ):
        subprocess.run(
            ["git", *argv], cwd=repo, env=_git_environment(), check=True, capture_output=True, timeout=20,
        )
    (repo / "memory").mkdir()
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo, env=_git_environment(), text=True, timeout=20,
    ).strip()
    return repo, head


def _ref(stage, role):
    return {"stage": stage, "role": role}


def _route(stage, role, operation, tier, *, depends=(), paths=(), repair_for=None):
    model = "deterministic" if tier == "T0" else "gpt-6.1-sol"
    row = {
        "stage": stage, "role": role, "operation": operation, "tier": tier, "provider": "openai",
        "budget_remaining": 5, "write_paths": list(paths), "depends_on": list(depends),
        "candidates": [{
            "id": model, "model": model, "tier": tier, "provider": "openai", "effort": None,
            "allowed": True, "available": True, "estimated_cost": int(tier != "T0"),
        }],
    }
    if repair_for is not None:
        row["repair_for"] = repair_for
    return row


def _proposal(correction=False):
    rows = [
        _route("implementation", "implementer", "implement_patch", "T2", paths=("src/stats.py",)),
        _route("tests", "tester", "test_candidate", "T0", depends=(_ref("implementation", "implementer"),)),
        _route("review", "reviewer", "review_candidate", "T2", depends=(_ref("tests", "tester"),)),
    ]
    if correction:
        reviewer = _ref("review", "reviewer")
        rows.extend([
            _route("repair", "implementer", "implement_patch", "T2", paths=("src/stats.py",),
                   depends=(reviewer,), repair_for=reviewer),
            _route("repair-tests", "tester", "test_candidate", "T0",
                   depends=(_ref("repair", "implementer"),), repair_for=reviewer),
            _route("re-review", "reviewer", "review_candidate", "T2",
                   depends=(_ref("repair-tests", "tester"),), repair_for=reviewer),
        ])
    return rows


def _parallel_proposal(correction=False):
    rows = _proposal(correction)
    rows.insert(1, _route("reporting", "implementer", "implement_patch", "T2", paths=("src/report.py",)))
    rows[2]["depends_on"].append(_ref("reporting", "implementer"))
    return rows


def _compile(worktree, routes, **kwargs):
    repo, head = worktree
    inputs = {
        "repo_root": repo, "output_dir": repo / "memory/run-01", "task_id": "stats",
        "requirement": "新增錯題統計。", "done": "錯題計數通過指定測試且完成獨立審查。",
        "controller_thread_id": "main-thread", "controller_invocation_id": "main-turn-stats",
        "allowed_paths": ("src/stats.py",), "allowed_profiles": ("gpt-6.1-sol",), "expected_head": head,
        "routes": routes,
    }
    return orchestrator_packet.materialize_packet(**(inputs | kwargs))


def test_compiles_existing_packet_and_state_without_forging_evidence(worktree):
    requirement = "錯題統計：保留換行。\n\n## routing\n```json\n{}\n```\n"
    result = _compile(worktree, _proposal(), requirement=requirement)
    packet_path = Path(result["task_packet"])
    task_id, routing = _packet(packet_path.read_text(encoding="utf-8"))
    assert sha256(packet_path.read_bytes()).hexdigest() == result["packet_sha256"]
    assert _json_block(_section(packet_path, "product_requirement"))["requirement"] == requirement
    assert result["loop_mode"] == "full_loop"
    assert result["base_commit"] == worktree[1]
    assert routing["review"] == {"target": "", "evidence_refs": [], "freeze_from": _ref("tests", "tester")}
    assert routing["routes"][-1]["freeze_from"] == _ref("tests", "tester")
    state = _json_block(_section(Path(result["run_state"]), "routing observations"))
    assert state["main"]["thread_id"] == "main-thread"
    assert state["dispatches"] == []
    report = evaluate(task_id, routing, state)
    assert report["review"]["status"] == "NOT_DISPATCHED"
    assert not report["commit_authorized"]
    assert not report["push_authorized"]


@pytest.mark.parametrize("explicitly_disabled", [False, True])
def test_compiles_bounded_correction_with_independent_candidate_freezes(worktree, explicitly_disabled):
    proposal = _proposal(correction=True)
    if explicitly_disabled:
        proposal[3]["repair_on_test_failure"] = False
    result = _compile(worktree, proposal)
    _, routing = _packet(Path(result["task_packet"]).read_text(encoding="utf-8"))
    assert routing["review"] == {"target": "", "evidence_refs": []}
    assert routing["routes"][2]["freeze_from"] == _ref("tests", "tester")
    repair_review = routing["routes"][5]
    assert repair_review["repair_for"] == _ref("review", "reviewer")
    assert repair_review["freeze_from"] == _ref("repair-tests", "tester")


def test_compiles_independent_primary_implementations_and_one_opted_in_correction(worktree):
    proposal = _parallel_proposal(correction=True)
    for row in proposal[4:]:
        row["repair_on_test_failure"] = True
    result = _compile(worktree, list(reversed(proposal)), allowed_paths=("src/stats.py", "src/report.py"))
    _, routing = _packet(Path(result["task_packet"]).read_text(encoding="utf-8"))
    routes = {row["stage"]: row for row in routing["routes"]}
    assert routes["tests"]["depends_on"] == [
        _ref("implementation", "implementer"), _ref("reporting", "implementer"),
    ]
    assert routes["review"]["freeze_from"] == _ref("tests", "tester")
    assert routes["re-review"]["freeze_from"] == _ref("repair-tests", "tester")
    for stage in ("repair", "repair-tests", "re-review"):
        assert routes[stage]["repair_for"] == _ref("review", "reviewer")
        assert routes[stage]["repair_on_test_failure"] is True


def test_rejects_parallel_plan_without_a_direct_merge_test_for_every_implementation(worktree):
    proposal = _parallel_proposal()
    proposal[2]["depends_on"].remove(_ref("reporting", "implementer"))
    with pytest.raises(ValueError, match="candidate test must directly depend on every primary implementation"):
        _compile(worktree, proposal, allowed_paths=("src/stats.py", "src/report.py"))
    assert list((worktree[0] / "memory").iterdir()) == []


def test_rejects_serial_primary_routes_even_with_an_indirect_dependency(worktree):
    proposal = _parallel_proposal()
    proposal.append(_route(
        "head", "tester", "verify_git_head", "T0", depends=(_ref("implementation", "implementer"),),
    ))
    proposal[1]["depends_on"].append(_ref("head", "tester"))
    with pytest.raises(ValueError, match="implementations must be independent"):
        _compile(worktree, proposal, allowed_paths=("src/stats.py", "src/report.py"))
    assert list((worktree[0] / "memory").iterdir()) == []


def test_rejects_parallel_implementations_claiming_the_same_path(worktree):
    proposal = _parallel_proposal()
    proposal[1]["write_paths"] = ["src/stats.py"]
    with pytest.raises(ValueError, match="overlapping write paths"):
        _compile(worktree, proposal)
    assert list((worktree[0] / "memory").iterdir()) == []


def test_simple_t0_packet_runs_without_a_model_or_a_delegate_plan(worktree):
    result = _compile(worktree, [_route("head", "tester", "verify_git_head", "T0")], allowed_profiles=())
    packet = Path(result["task_packet"])
    assert result["loop_mode"] == "lite_loop"
    receipt = packet.parent / "observed-test.txt"
    called = []

    def authorized(task_id, route, profile):
        return task_id == "stats" and route["operation"] == "verify_git_head" and profile["model"] == "deterministic"

    def dispatch(task_id, route, profile, attempt_id):
        called.append((task_id, route["stage"], profile["model"]))
        receipt.write_text(worktree[1], encoding="utf-8")
        return {"status": "COMPLETED", "evidence_ref": str(receipt)}

    report = advance(packet, approved_packet_sha256=result["packet_sha256"], authorize=authorized, dispatch=dispatch)
    assert called == [("stats", "head", "deterministic")]
    assert report["advance"]["routes"][0]["status"] == "COMPLETED"


@pytest.mark.parametrize(("mutate", "reason"), [
    (lambda rows: rows[0].update(write_paths=["src/other.py"]), "exact path allowlist"),
    (lambda rows: rows[0].update(write_paths=[".git/config"]), "unsafe relative path"),
    (lambda rows: rows[0].update(attempts=[{"status": "COMPLETED"}]), "claimed attempt history"),
    (lambda rows: rows[0].update(command="echo invalid"), "unknown routing field"),
    (lambda rows: rows[0]["candidates"][0].update(model="other-model"), "profile allowlist"),
    (lambda rows: rows[0].update(depends_on=[_ref("review", "reviewer")]), "cycle"),
    (lambda rows: rows[2].update(depends_on=[_ref("implementation", "implementer")]), "candidate test"),
])
def test_rejects_plan_before_creating_either_packet(worktree, mutate, reason):
    proposal = _proposal()
    mutate(proposal)
    with pytest.raises(ValueError, match=reason):
        _compile(worktree, proposal)
    assert list((worktree[0] / "memory").iterdir()) == []


def test_rejects_repair_lane_referencing_another_owner(worktree):
    proposal = _proposal(correction=True)
    proposal[4]["repair_for"] = _ref("different", "reviewer")
    with pytest.raises(ValueError, match="repair|correction"):
        _compile(worktree, proposal)
    assert list((worktree[0] / "memory").iterdir()) == []


@pytest.mark.parametrize("mutate", [
    lambda rows: rows[0].update(repair_on_test_failure=True),
    lambda rows: rows[3].update(repair_on_test_failure="true"),
    lambda rows: rows[4].update(repair_on_test_failure=False),
    lambda rows: rows[4]["depends_on"].append(_ref("tests", "tester")),
])
def test_rejects_invalid_opt_in_to_test_failure_correction(worktree, mutate):
    proposal = _proposal(correction=True)
    for row in proposal[3:]:
        row["repair_on_test_failure"] = True
    mutate(proposal)
    with pytest.raises(ValueError, match="repair|correction"):
        _compile(worktree, proposal)
    assert list((worktree[0] / "memory").iterdir()) == []


def test_output_is_exclusive_bound_to_head_and_stays_within_current_memory(worktree):
    repo, head = worktree
    routes = [_route("head", "tester", "verify_git_head", "T0")]
    with pytest.raises(ValueError, match="expected HEAD"):
        _compile(worktree, routes, expected_head="f" * len(head))
    with pytest.raises(ValueError, match="own memory"):
        _compile(worktree, routes, output_dir=repo / "run-01")
    result = _compile(worktree, routes)
    snapshot = {key: Path(result[key]).read_bytes() for key in ("task_packet", "run_state")}
    with pytest.raises(FileExistsError):
        _compile(worktree, routes, done="不同的結案條件")
    assert snapshot == {key: Path(result[key]).read_bytes() for key in snapshot}


def test_output_rejects_redirected_memory(worktree, tmp_path):
    repo, _ = worktree
    (repo / "memory").rmdir()
    other = tmp_path / "elsewhere"
    other.mkdir()
    try:
        (repo / "memory").symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("creating a directory link requires a platform privilege")
    with pytest.raises(ValueError, match="own memory"):
        _compile(worktree, _proposal())
    assert list(other.iterdir()) == []


def test_does_not_leave_a_half_published_pair(worktree, monkeypatch):
    real_open = Path.open

    def fail_publish(path, *args, **kwargs):
        if path.name == "task-packet.md":
            raise PermissionError("packet write blocked")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_publish)
    with pytest.raises(PermissionError, match="packet write blocked"):
        _compile(worktree, _proposal())
    assert list((worktree[0] / "memory").iterdir()) == []


def test_cli_materializes_plan_and_rejects_duplicate_json_fields(worktree, tmp_path, capsys):
    repo, head = worktree
    requirement = tmp_path / "requirement.txt"
    requirement.write_text("新增錯題統計。", encoding="utf-8")
    plan = tmp_path / "plan.json"
    proposal = {"done": "通過測試和審查。", "routes": deepcopy(_proposal())}
    argv = [
        "--repo-root", str(repo), "--output-dir", str(repo / "memory/cli"),
        "--task-id", "stats", "--requirement-file", str(requirement), "--plan-file", str(plan),
        "--controller-thread-id", "main-thread", "--controller-invocation-id", "main-turn-stats",
        "--allow-path", "src/stats.py", "--allow-profile", "gpt-6.1-sol", "--expected-head", head,
    ]
    plan.write_text('{"done":"first","done":"second","routes":[]}', encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        orchestrator_packet.main(argv)
    assert error.value.code == 2
    assert "duplicate field" in capsys.readouterr().err

    plan.write_text(json.dumps(proposal), encoding="utf-8-sig")
    assert orchestrator_packet.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert (repo / "memory/cli/task-packet.md").is_file()
    assert result["base_commit"] == head
