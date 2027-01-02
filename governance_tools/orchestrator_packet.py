"""Materialize a controller's task decomposition in the existing Orchestrator format."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governance_tools.composed_hook import _git_environment
from governance_tools.dispatch_support import compile_implementation_support, implementation_support_by_stage
from governance_tools.orchestrator_status import (
    TARGET,
    TIERS,
    _dependencies,
    _relative_parts,
    _route_key,
    evaluate,
    validate_test_repair_sources,
)


_ROUTE_FIELDS = frozenset({
    "stage", "role", "operation", "tier", "provider", "budget_remaining", "required_effort",
    "candidates", "preferred", "authorized_fallback", "write_paths", "depends_on", "task",
    "risk_level", "attempts", "repair_for", "repair_on_test_failure", "resume_from", "review_evidence",
})
_PROFILE_FIELDS = frozenset({
    "id", "provider", "model", "effort", "tier", "allowed", "available", "estimated_cost",
})
_OPERATIONS = {
    "verify_git_head": ("T0",),
    "read_git_head": ("T1",),
    "implement_patch": ("T2", "T3"),
    "test_candidate": ("T0",),
    "review_candidate": ("T2", "T3"),
}
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_MAX_BYTES = 128 * 1024


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{field} must be a nonempty identifier without spaces")
    return value


def _text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ValueError(f"{field} must be nonempty text of at most {limit} characters")
    return value


def _git(repo: Path, *argv: str) -> list[str]:
    result = subprocess.run(
        ["git", "--no-replace-objects", *argv], cwd=repo, env=_git_environment(),
        check=True, capture_output=True, encoding="utf-8", timeout=15,
    )
    return result.stdout.splitlines()


def _git_identity(repo: Path, expected_head: str | None) -> tuple[str, str]:
    result = _git(repo, "rev-parse", "--show-toplevel", "--verify", "HEAD^{commit}")
    if len(result) != 2 or Path(result[0]).resolve() != repo or not TARGET.fullmatch(result[1]):
        raise ValueError("repo_root must be an exact Git worktree root with a committed HEAD")
    head = result[1]
    if expected_head is not None and head != expected_head:
        raise ValueError("worktree HEAD differs from the controller's expected HEAD")
    branch, = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    return head, branch


def _relative_paths(values: object, repo: Path, field: str) -> list[str]:
    if not isinstance(values, (list, tuple)) or len(values) > 96:
        raise ValueError(f"{field} must declare at most 96 relative paths")
    paths = []
    for value in values:
        parts = _relative_parts(value)
        path = repo.joinpath(*parts)
        if path.resolve() != path:
            raise ValueError(f"{field} refers to a redirected path")
        paths.append("/".join(parts))
    if len(set(map(str.casefold, paths))) != len(paths):
        raise ValueError(f"{field} repeats a path")
    return paths


def _profiles(row: dict, authorized_profiles: set[str]) -> None:
    candidates = row.get("candidates")
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 12:
        raise ValueError("each route must have 1–12 existing model candidates")
    provider = _identifier(row.get("provider"), "provider")
    budget = row.get("budget_remaining")
    if type(budget) is not int or budget < 0:
        raise ValueError("budget_remaining must be a nonnegative integer")
    for candidate in candidates:
        if not isinstance(candidate, dict) or candidate.keys() - _PROFILE_FIELDS:
            raise ValueError("unknown model candidate field")
        _identifier(candidate.get("id"), "candidate id")
        model = _identifier(candidate.get("model"), "candidate model")
        cost = candidate.get("estimated_cost")
        if (candidate.get("provider") != provider or candidate.get("tier") not in TIERS
                or type(cost) is not int or cost < 0
                or any(type(candidate.get(key)) is not bool for key in ("allowed", "available"))):
            raise ValueError("candidate has invalid provider, tier, cost, or eligibility flags")
        if candidate.get("effort") is not None:
            _identifier(candidate["effort"], "candidate effort")
        if row["tier"] == "T0":
            if model != "deterministic" or candidate["tier"] != "T0":
                raise ValueError("T0 may use only the deterministic candidate")
        elif model == "deterministic" or candidate["allowed"] and model not in authorized_profiles:
            raise ValueError("model candidate exceeds the controller's profile allowlist")


def _reference(value: object, field: str) -> dict:
    if not isinstance(value, dict) or set(value) != {"stage", "role"}:
        raise ValueError(f"{field} must name an existing route stage and role")
    return {"stage": _identifier(value["stage"], field), "role": _identifier(value["role"], field)}


def _set_review_dependencies(compiled: list[dict], dependencies: dict) -> dict:
    by_key = {_route_key(row): row for row in compiled}
    reviewers = [row for row in compiled if row["operation"] == "review_candidate"]
    ordinary = [row for row in reviewers if "repair_for" not in row and "resume_from" not in row]
    repairs = [row for row in compiled if "repair_for" in row]
    review = {"target": "", "evidence_refs": []}
    if repairs:
        if (len(ordinary) != 1 or len(repairs) != 3
                or {row["operation"] for row in repairs} != {"implement_patch", "test_candidate", "review_candidate"}):
            raise ValueError("one correction may contain one implementer, candidate test, and independent reviewer")
        primary = _route_key(ordinary[0])
        if any(_route_key(row["repair_for"]) != primary for row in repairs):
            raise ValueError("every correction route must refer to the same primary reviewer")
        ordered = {row["operation"]: _route_key(row) for row in repairs}
        if (primary not in dependencies[ordered["implement_patch"]]
                or ordered["implement_patch"] not in dependencies[ordered["test_candidate"]]
                or ordered["test_candidate"] not in dependencies[ordered["review_candidate"]]):
            raise ValueError("correction dependencies must follow primary review, repair, test, and re-review")
    elif len(ordinary) > 1:
        raise ValueError("a second reviewer must belong to the bounded correction flow")
    for row in reviewers:
        parents = dependencies[_route_key(row)]
        tests = [key for key in parents if by_key[key]["operation"] == "test_candidate"]
        if len(tests) != 1 or by_key[tests[0]].get("repair_for") != row.get("repair_for"):
            raise ValueError("independent review requires a direct dependency on one candidate test in its own flow")
        stage, role = tests[0]
        row["freeze_from"] = {"stage": stage, "role": role}
    if len(reviewers) == 1:
        review["freeze_from"] = reviewers[0]["freeze_from"]
    return review


def _validate_primary_implementations(routes: list[dict], dependencies: dict) -> None:
    primary = [row for row in routes if "repair_for" not in row]
    implementations = {_route_key(row) for row in primary if row["operation"] == "implement_patch"}
    repair_on_test_failure = any(row.get("repair_on_test_failure") for row in routes)
    if len(implementations) <= 1 and not repair_on_test_failure:
        return

    tests = [_route_key(row) for row in primary if row["operation"] == "test_candidate"]
    if not implementations or len(tests) != 1 or not implementations <= dependencies[tests[0]]:
        raise ValueError("the primary candidate test must directly depend on every primary implementation")

    depends_on_implementation = {}
    for key in TopologicalSorter(dependencies).static_order():
        depends_on_implementation[key] = any(
            parent in implementations or depends_on_implementation[parent] for parent in dependencies[key]
        )
    if any(depends_on_implementation[key] for key in implementations):
        raise ValueError("multiple primary implementations must be independent")


def _routing(
    routes: object, repo: Path, output: Path, allowed_paths: set[str], allowed_profiles: set[str],
) -> dict:
    if not isinstance(routes, list) or not 1 <= len(routes) <= 16:
        raise ValueError("plan must declare 1–16 work routes")
    compiled = []
    for raw in routes:
        if not isinstance(raw, dict) or raw.keys() - _ROUTE_FIELDS:
            raise ValueError("unknown routing field in proposed work")
        row = dict(raw)
        _identifier(row.get("stage"), "stage")
        role = _identifier(row.get("role"), "role")
        operation = _identifier(row.get("operation"), "operation")
        if row.get("tier") not in _OPERATIONS.get(operation, ()):
            raise ValueError("unknown work operation or unsupported capability tier")
        paths = _relative_paths(row.get("write_paths"), repo, "route write_paths")
        if set(paths) - allowed_paths:
            raise ValueError("route write_paths exceed the controller's exact path allowlist")
        if any((target := repo / path).is_relative_to(output) or output.is_relative_to(target)
               for path in paths):
            raise ValueError("route cannot write to the controller's Task Packet or Run State")
        if operation == "implement_patch":
            if role != "implementer" or not paths:
                raise ValueError("implementation must declare an implementer and its exact write paths")
        elif paths:
            raise ValueError("only implementation routes may declare write paths")
        if (operation == "review_candidate") != (role == "reviewer"):
            raise ValueError("reviewer role and review_candidate operation must be used together")
        if row.get("attempts", []) != []:
            raise ValueError("a new Task Packet cannot contain claimed attempt history")
        if row.get("risk_level", "L1") not in ("L0", "L1", "L2"):
            raise ValueError("unknown work risk level")
        if row.get("risk_level") == "L2" and row.get("tier") in ("T1", "T2"):
            raise ValueError("L2 model work requires the T3 tier")
        if "task" in row:
            row["task"] = _text(row["task"], "route task", 8000)
        for field in ("preferred", "authorized_fallback", "required_effort"):
            if row.get(field) is not None:
                _identifier(row[field], field)
        depends_on = row.get("depends_on", [])
        if not isinstance(depends_on, list) or len(depends_on) > 16:
            raise ValueError("each route must declare at most 16 dependencies")
        row.update(write_paths=paths, depends_on=[_reference(dep, "dependency") for dep in depends_on])
        if "repair_for" in row:
            row["repair_for"] = _reference(row["repair_for"], "repair_for")
        if "resume_from" in row:
            row["resume_from"] = _reference(row["resume_from"], "resume_from")
        _profiles(row, allowed_profiles)
        compiled.append(row)

    # Derive freeze_from from the checked dependency graph before validating
    # the staged and resume routes against their exact test predecessor.
    dependency_inputs = [{key: value for key, value in row.items() if key not in {"resume_from", "review_evidence"}}
                         for row in compiled]
    dependencies = _dependencies(dependency_inputs)
    review = _set_review_dependencies(compiled, dependencies)
    _dependencies(compiled)
    validate_test_repair_sources(compiled, dependencies)
    _validate_primary_implementations(compiled, dependencies)
    return {"run_state": "run-state.md", "review": review, "routes": compiled}


def _object_block(value: object) -> str:
    return "```json\n" + json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n```\n"


def _encode(text: str) -> bytes:
    try:
        result = text.encode("utf-8")
    except UnicodeError as error:
        raise ValueError("packet inputs must be valid UTF-8 text") from error
    if len(result) > _MAX_BYTES:
        raise ValueError("generated packet exceeds its byte budget")
    return result


def _publish(output: Path, packet: bytes, state: bytes) -> None:
    output.mkdir(mode=0o700)
    files = []
    try:
        # A Packet is discoverable to advance only once its complete Run State exists.
        for name, contents in (("run-state.md", state), ("task-packet.md", packet)):
            path = output / name
            with path.open("xb") as stream:
                files.append(path)
                stream.write(contents)
    except OSError:
        for path in reversed(files):
            if path.parent.resolve() == output and not path.is_symlink():
                path.unlink(missing_ok=True)
        if output.resolve() == output:
            output.rmdir()
        raise


def materialize_packet(
    *, repo_root: Path, output_dir: Path, task_id: str, requirement: str, done: str,
    routes: list[dict], controller_thread_id: str, controller_invocation_id: str,
    allowed_paths: tuple[str, ...] = (), allowed_profiles: tuple[str, ...] = (),
    expected_head: str | None = None, implementation_dispatch_support: dict | None = None,
    controller_capabilities: dict | None = None,
) -> dict:
    """Write a new candidate Packet and Run State from an existing controller's plan.

    The planner provides the decomposition. This local compiler supplies the
    existing document formats and rejects any proposed work outside the caller's
    allowlists. Its digest identifies evidence bytes and grants no execution or
    Git authority. The output's existing parent must be controller-owned.
    """
    repo = Path(repo_root).resolve(strict=True)
    memory = repo / "memory"
    output = Path(output_dir).absolute()
    if (output == memory or not output.is_relative_to(memory) or memory.resolve() != memory
            or output.parent.resolve(strict=True) != output.parent or output != output.resolve()):
        raise ValueError("output_dir must be a new directory below this Git worktree's own memory")
    _relative_parts(output.relative_to(repo).as_posix())
    head, branch = _git_identity(repo, expected_head)
    task_id = _identifier(task_id, "task_id")
    thread = _identifier(controller_thread_id, "controller thread id")
    invocation = _identifier(controller_invocation_id, "controller invocation id")
    requirement = _text(requirement, "product requirement", 16000)
    done = _text(done, "done definition", 1000).strip()
    if len(done.splitlines()) != 1:
        raise ValueError("done definition must fit the Task Packet's single DONE line")
    paths = _relative_paths(allowed_paths, repo, "controller allowlist")
    if not isinstance(allowed_profiles, (list, tuple)) or len(allowed_profiles) > 32:
        raise ValueError("controller allowlist must name no more than 32 profiles")
    profiles = {_identifier(profile, "approved profile") for profile in allowed_profiles}
    routing = _routing(routes, repo, output, set(paths), profiles)
    proposed = routing["routes"]
    lite = (len(proposed) == 1 and not proposed[0]["write_paths"]
            and proposed[0]["tier"] in ("T0", "T1") and proposed[0].get("risk_level") != "L2")
    loop = "lite_loop" if lite else "full_loop"
    created = datetime.now(timezone.utc).isoformat()
    observations = {
        "task_id": task_id, "as_of": created,
        "main": {"thread_id": thread, "invocation_id": invocation, "started_at": created},
        "dispatches": [],
    }
    evaluate(task_id, routing, observations)
    identity = (
        f"## identity\n\n- task_id: {task_id}\n- repo: {json.dumps(repo.name, ensure_ascii=False)}\n"
        f"- worktree: {json.dumps(str(repo), ensure_ascii=False)}\n- branch: {branch}\n- base_commit: {head}\n"
    )
    selected_paths = sorted({path for row in proposed for path in row["write_paths"]})
    support = None
    packet_ref = (output / "task-packet.md").relative_to(repo).as_posix()
    if controller_capabilities is not None:
        if implementation_dispatch_support is not None:
            raise ValueError("dispatch support needs one controller source")
        support = compile_implementation_support(controller_capabilities, packet_ref, proposed)
    elif implementation_dispatch_support is not None:
        stages = {route["stage"] for route in proposed if route["operation"] == "implement_patch"}
        support = implementation_support_by_stage(implementation_dispatch_support, packet_ref, stages)
    support_section = "" if support is None else "\n## dispatch_support\n\n" + _object_block(support)
    task_packet = _encode(
        "# Task Packet\n\n" + identity + "\n## product_requirement\n\n" + _object_block({"requirement": requirement})
        + f"\n## done_definition\n\nDONE = {done}\n\n## write_scope\n\n- loop_mode: {loop}\n- allowed_files: "
        + json.dumps(selected_paths, ensure_ascii=False)
        + "\n\n## forbidden_actions\n\n- commit\n- push\n- authorize or expand scope\n- run destructive actions\n"
        + "\n## routing\n\n" + _object_block(routing) + support_section
    )
    run_state = _encode(
        "# Run State\n\n" + identity + f"- loop_mode: {loop}\n\n## current_stage\n\n"
        + f"- stage: task_created\n- stage_owner: main_thread\n- last_updated_at: {created}\n"
        + "\n## routing observations\n\n" + _object_block(observations)
    )
    _publish(output, task_packet, run_state)
    return {
        "task_packet": str(output / "task-packet.md"), "run_state": str(output / "run-state.md"),
        "packet_sha256": sha256(task_packet).hexdigest(), "base_commit": head, "loop_mode": loop,
        "repair_lane": any("repair_for" in row for row in proposed),
    }


def _read_input(path: Path) -> str:
    if not path.is_file():
        raise ValueError("planner input must be an existing regular file")
    with path.open("rb") as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("planner input exceeds its byte budget")
    return data.decode("utf-8-sig")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field in planner input: {key}")
        result[key] = value
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--requirement-file", required=True, type=Path)
    parser.add_argument("--plan-file", required=True, type=Path, help="JSON object with done and existing routing entries")
    parser.add_argument("--controller-capabilities-file", type=Path,
                        help="Controller-owned observations and per-entrypoint tool inventory for approved dispatch support")
    parser.add_argument("--controller-thread-id", required=True)
    parser.add_argument("--controller-invocation-id", required=True)
    parser.add_argument("--allow-path", action="append", default=[])
    parser.add_argument("--allow-profile", action="append", default=[])
    parser.add_argument("--expected-head", required=True)
    args = parser.parse_args(argv)
    try:
        plan = json.loads(_read_input(args.plan_file), object_pairs_hook=_unique_keys)
        if not isinstance(plan, dict) or plan.keys() != {"done", "routes"}:
            raise ValueError("planner input must supply done and routes")
        capabilities = None
        if args.controller_capabilities_file is not None:
            capabilities = json.loads(_read_input(args.controller_capabilities_file), object_pairs_hook=_unique_keys)
            if not isinstance(capabilities, dict):
                raise ValueError("controller capabilities must contain observations and tool environments")
        result = materialize_packet(
            repo_root=args.repo_root, output_dir=args.output_dir, task_id=args.task_id,
            requirement=_read_input(args.requirement_file), done=plan["done"], routes=plan["routes"],
            controller_thread_id=args.controller_thread_id, controller_invocation_id=args.controller_invocation_id,
            allowed_paths=tuple(args.allow_path), allowed_profiles=tuple(args.allow_profile),
            expected_head=args.expected_head, controller_capabilities=capabilities,
        )
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(2, f"orchestrator packet: {error}\n")
    if not result["repair_lane"] and any(row["operation"] == "implement_patch" for row in plan["routes"]):
        print(
            "no repair lane (repair_for): a changes-requested review or failed test "
            "will stop at HOLD-style waiting for the controller",
            file=sys.stderr,
        )
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
