"""Evaluate the existing Orchestrator Task Packet and linked Run State."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import errno
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from uuid import uuid4

from governance_tools.orchestrator_native import native_observation


UNKNOWN = "UNKNOWN"
TIERS = ("T0", "T1", "T2", "T3")
RETRY_LIMIT = 2
TARGET = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
SHA256 = re.compile(r"[a-f0-9]{64}")
ADVANCE_RESULTS = {"COMPLETED", "FAILED", "HOLD"}
ADVANCE_PARALLELISM = 2
REVIEW_DECISIONS = {
    "pass": "ACCEPT_FOR_COMMIT",
    "accept": "ACCEPT_FOR_COMMIT",
    "changes requested": "CHANGES_REQUESTED",
    "changes_requested": "CHANGES_REQUESTED",
    "blocked": "BLOCKED",
}


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _units(value):
    return type(value) is int and value >= 0


def choose_route(routing):
    """Use the packet's state-specific allowed candidates and already spent budget."""
    candidates = routing["candidates"]
    tier = TIERS.index(routing["tier"])
    provider = routing["provider"]
    remaining = routing["budget_remaining"]
    required_effort = routing.get("required_effort")
    if not _nonempty(provider) or not _units(remaining):
        raise ValueError("routing provider and non-negative remaining budget are required")
    if required_effort is not None and (not _nonempty(required_effort) or required_effort == UNKNOWN):
        raise ValueError("required effort must name an explicit setting or be omitted")
    eligible = {}
    seen = set()
    for profile in candidates:
        name = profile["id"]
        if not _nonempty(name) or name in seen:
            raise ValueError("candidate ids must be unique")
        seen.add(name)
        estimate = profile.get("estimated_cost")
        effort = profile.get("effort")
        if (
            profile.get("allowed") is True
            and profile.get("available") is True
            and profile.get("provider") == provider
            and _nonempty(profile.get("model"))
            and (effort is None or _nonempty(effort))
            and (required_effort is None or effort == required_effort)
            and _units(estimate)
            and estimate <= remaining
            and profile.get("tier") in TIERS
            and TIERS.index(profile["tier"]) >= tier
        ):
            eligible[name] = profile

    preferred = routing.get("preferred")
    attempts = routing.get("attempts", [])
    if attempts:
        last = attempts[-1]
        current = last.get("profile")
        signature = last.get("failure_id")
        prior_ids = [attempt.get("invocation_id") for attempt in attempts]
        evidence_refs = [attempt.get("evidence_ref") for attempt in attempts]
        if (
            last.get("failure_class") != "capability_mismatch"
            or not _nonempty(signature)
            or not all(_nonempty(identifier) for identifier in prior_ids)
            or len(prior_ids) != len({identifier.strip() for identifier in prior_ids})
            or not all(_nonempty(reference) for reference in evidence_refs)
            or len(evidence_refs) != len({reference.strip() for reference in evidence_refs})
        ):
            return {"status": "HOLD", "reason": "escalation requires distinct evidenced capability failures"}
        matching = all(
            (attempt.get("profile"), attempt.get("failure_class"), attempt.get("failure_id"))
            == (current, "capability_mismatch", signature)
            for attempt in attempts
        )
        if len(attempts) == 1 and current in eligible:
            return {"status": "RETRY", "profile": eligible[current]}
        if len(attempts) != RETRY_LIMIT or not matching:
            return {"status": "HOLD", "reason": "bounded escalation exhausted"}
        previous = next((profile for profile in candidates if profile["id"] == current), None)
        fallback = eligible.get(routing.get("authorized_fallback"))
        if (
            previous and previous.get("provider") == provider
            and previous.get("allowed") is True and previous.get("tier") in TIERS and fallback
            and TIERS.index(fallback["tier"]) > TIERS.index(previous["tier"])
        ):
            return {"status": "ESCALATE", "profile": fallback}
        return {"status": "HOLD", "reason": "no eligible, authorized higher-tier fallback"}

    if preferred is not None:
        if preferred in eligible:
            return {"status": "SELECT", "profile": eligible[preferred]}
        return {"status": "HOLD", "reason": "requested profile is ineligible"}
    if eligible:
        profile = min(eligible.values(), key=lambda candidate: (candidate["estimated_cost"], candidate["id"]))
        return {"status": "SELECT", "profile": profile}
    return {"status": "HOLD", "reason": "no eligible profile within the packet budget"}


def _timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("timestamps must include timezone")
    return parsed


def _dispatch_snapshot(dispatch, main, cutoff):
    child = dispatch.get("thread_id")
    ack = dispatch.get("ack", {})
    accepted = (
        _nonempty(child)
        and child != main["thread_id"]
        and dispatch.get("parent_id") == main["thread_id"]
        and all(_nonempty(dispatch.get(field)) for field in ("dispatch_id", "stage", "role"))
        and ack.get("dispatch_id") == dispatch["dispatch_id"]
        and ack.get("thread_id") == child
        and ack.get("parent_id") == main["thread_id"]
        and _nonempty(ack.get("evidence_ref"))
        and _timestamp(main["started_at"]) <= _timestamp(dispatch["started_at"])
        <= _timestamp(ack["observed_at"]) <= cutoff
    )
    result = dispatch.get("result", {})
    received = (
        accepted
        and result.get("dispatch_id") == dispatch["dispatch_id"]
        and result.get("source_thread_id") == child
        and result.get("parent_id") == main["thread_id"]
        and _nonempty(result.get("evidence_ref"))
        and result["evidence_ref"] != ack["evidence_ref"]
        and _timestamp(ack["observed_at"]) <= _timestamp(result["observed_at"]) <= cutoff
    )
    return accepted, received


def _model_status(task_id, invocation, start, cutoff, report, approved):
    observed = []
    for record in report:
        if (
            record.get("task_id") != task_id
            or record.get("synthetic")
            or record.get("invocation_id") != invocation.get("invocation_id")
            or not _nonempty(invocation.get("invocation_id"))
            or record.get("role") != invocation["role"]
            or record.get("parent_id") != invocation.get("parent_id")
            or not _nonempty(record.get("evidence_ref"))
            or not start <= _timestamp(record["observed_at"]) <= cutoff
        ):
            continue
        model, effort = native_observation(record, invocation)
        if model or effort:
            observed.append({
                "native_model_candidate": model, "native_effort_candidate": effort,
                "evidence_ref": record["evidence_ref"],
            })
    models = {item["native_model_candidate"] for item in observed if item["native_model_candidate"]}
    efforts = {item["native_effort_candidate"] for item in observed if item["native_effort_candidate"]}
    model_verified = approved and len(models) == 1
    effort_verified = approved and len(efforts) == 1 and len(models) <= 1
    return {
        "requested_model": invocation.get("requested_model") or UNKNOWN,
        "requested_effort": invocation.get("requested_effort") or UNKNOWN,
        "effective_model": next(iter(models)) if model_verified else UNKNOWN,
        "effective_model_evidence": "VERIFIED_NATIVE_CAPTURE" if model_verified else UNKNOWN,
        "effective_effort": next(iter(efforts)) if effort_verified else UNKNOWN,
        "effective_effort_evidence": "VERIFIED_NATIVE_CAPTURE" if effort_verified else UNKNOWN,
        "native_candidates": observed,
    }


def _review_input(packet, state, route=None, dispatch_id=None):
    configured = packet.get("review", {})
    source = route.get("freeze_from") if route is not None else None
    if source is None and route is not None and route.get("operation") == "review_candidate":
        source = configured.get("freeze_from")
    if source is None:
        return configured
    key = _route_key(source)
    matches = [
        attempt["review_candidate"] for attempt in state.get("advance", {}).get("attempts", [])
        if _route_key(attempt) == key and attempt["status"] == "COMPLETED"
        and "review_candidate" in attempt
    ]
    if len(matches) != 1:
        return {}
    rule = matches[0]
    staged = next((item.get("review_evidence") for item in state.get("advance", {}).get("attempts", [])
                   if item.get("attempt_id") == dispatch_id), None)
    if staged is not None:
        return {**rule, "evidence_refs": [*rule["evidence_refs"], *staged["refs"]]}
    return rule


def evaluate(task_id, packet, state, report=(), approved=False, *, packet_path=None, review_dispatch_id=None):
    if not _nonempty(task_id) or state["task_id"] != task_id:
        raise ValueError("Task Packet and Run State task_id must match")
    review_input = packet.get("review", {})
    target = review_input.get("target", "")
    if target and not TARGET.fullmatch(target):
        raise ValueError("review target must be an exact Git SHA or SHA-256")
    required = review_input.get("evidence_refs", [])
    if not isinstance(required, list) or not all(_nonempty(ref) for ref in required):
        raise ValueError("review evidence_refs must be a list of named evidence references")
    routes = packet["routes"]
    declarations = {(route["stage"], route["role"]): route for route in routes}
    if len(declarations) != len(routes) or not all(
        _nonempty(stage) and _nonempty(role) for stage, role in declarations
    ):
        raise ValueError("task packet routing entries require distinct stage and role pairs")
    cutoff = _timestamp(state["as_of"])
    main = state["main"]
    if not _nonempty(main.get("thread_id")) or not _nonempty(main.get("invocation_id")):
        raise ValueError("Main thread and invocation identifiers are required")
    if _timestamp(main["started_at"]) > cutoff:
        raise ValueError("Main invocation starts after the status cutoff")
    main = {**main, "role": "main", "parent_id": None}
    table = []
    dispatch_ids = set()
    review = {"status": "NOT_DISPATCHED", "candidate_for_commit": False, "target": target}
    reviewers = []
    authors = {main["thread_id"]}
    for dispatch in state.get("dispatches", []):
        identifier = dispatch["dispatch_id"]
        if identifier in dispatch_ids or identifier == main["invocation_id"]:
            raise ValueError("duplicate invocation identifier")
        dispatch_ids.add(identifier)
        declared = (dispatch.get("stage"), dispatch.get("role")) in declarations
        observed_ack, observed_result = _dispatch_snapshot(dispatch, main, cutoff)
        accepted, received = declared and observed_ack, declared and observed_result
        if dispatch.get("role") != "reviewer" and observed_ack:
            authors.add(dispatch["thread_id"])
        if dispatch.get("role") == "reviewer":
            reviewers.append((dispatch, accepted, received))
        invocation = {**dispatch, "invocation_id": identifier}
        table.append({
            "dispatch_id": identifier, "role": dispatch["role"], "stage": dispatch["stage"],
            "thread_id": dispatch.get("thread_id"), "turn_id": dispatch.get("turn_id"),
            "parent_id": dispatch.get("parent_id"),
            "acknowledged": accepted, "result_received": received,
            "ack_evidence": dispatch["ack"]["evidence_ref"] if accepted else None,
            "result_evidence": dispatch["result"]["evidence_ref"] if received else None,
            **_model_status(
                task_id, invocation, _timestamp(dispatch["started_at"]),
                _timestamp(dispatch["result"]["observed_at"]) if received else cutoff,
                report if accepted else (), approved,
            ),
        })
    if reviewers:
        review["status"] = "UNVERIFIED"
    acknowledged = [
        (_timestamp(dispatch["ack"]["observed_at"]), dispatch, received)
        for dispatch, accepted, received in reviewers if accepted
    ]
    latest = []
    if review_dispatch_id is not None:
        latest = [item for item in acknowledged if item[1]["dispatch_id"] == review_dispatch_id]
    elif acknowledged:
        last_ack = max(item[0] for item in acknowledged)
        latest = [item for item in acknowledged if item[0] == last_ack]
    if len(latest) > 1:
        review["reason"] = "review acknowledgement order is ambiguous"
    if len(latest) == 1:
        _, dispatch, received = latest[0]
        rule = _review_input(packet, state, declarations.get((dispatch["stage"], dispatch["role"])),
                             dispatch["dispatch_id"])
        target = rule.get("target", "")
        required = rule.get("evidence_refs", [])
        if (target and not TARGET.fullmatch(target)) or not isinstance(required, list):
            raise ValueError("frozen review input is malformed")
        result = dispatch.get("result", {})
        inspected = result.get("inspected_evidence_refs", [])
        exact = (
            received and not dispatch.get("synthetic") and target
            and dispatch.get("target") == result.get("target") == target
            and dispatch["thread_id"] not in authors and dispatch.get("fresh_context") is True
            and not any(other is not dispatch and other["thread_id"] == dispatch["thread_id"]
                        for _, other, _ in acknowledged)
            and bool(required)
            and isinstance(inspected, list)
            and all(_nonempty(ref) and ref in inspected for ref in required)
        )
        verdict = result.get("verdict")
        decision = REVIEW_DECISIONS.get(verdict.strip().casefold()) if isinstance(verdict, str) else None
        if exact and decision:
            review = {
                "status": "RECEIVED", "decision": decision,
                "candidate_for_commit": False,
                "target": target, "evidence_ref": result["evidence_ref"],
                "dispatch_id": dispatch["dispatch_id"],
            }
            if decision == "ACCEPT_FOR_COMMIT" or (decision == "CHANGES_REQUESTED" and review_dispatch_id is not None):
                reason = _review_replay_hold(state, dispatch, declarations.get(_route_key(dispatch), {}), packet_path, review)
                if reason:
                    review.update(status="HOLD", candidate_for_commit=False, reason=reason)
                    del review["decision"]
                else:
                    review["candidate_for_commit"] = decision == "ACCEPT_FOR_COMMIT"
            if decision == "BLOCKED":
                reason = result.get("reason")
                review["reason"] = reason.strip() if _nonempty(reason) else "Reviewer reported a blocker."
                from governance_tools.review_evidence import evidence_gap
                missing = evidence_gap(result)
                if missing and _nonempty(reason):
                    review["evidence_gap"] = {"reason_code": "evidence_required", "missing_evidence": missing,
                                              "target": target}
        else:
            review = {"status": "PENDING" if not received else "UNVERIFIED",
                      "candidate_for_commit": False, "target": target}
    return {
        "task_id": task_id,
        "routes": [{**choose_route(route), "stage": route["stage"], "role": route["role"]}
                   for route in routes],
        "main": {"thread_id": main["thread_id"], "turn_id": main.get("turn_id"),
                 "invocation_id": main["invocation_id"],
                 **_model_status(task_id, main, _timestamp(main["started_at"]), cutoff, report, approved)},
        "dispatches": table,
        "review": review,
        "commit_authorized": False,
        "push_authorized": False,
    }


def _review_replay_hold(state, dispatch, route, packet_path, review):
    from governance_tools.review_evidence import review_acceptance_hold

    ledger = state.get("advance", {})
    bound = [item for item in ledger.get("attempts", [])
             if item.get("attempt_id") == dispatch["dispatch_id"] and _route_key(item) == _route_key(dispatch)]
    if review["decision"] == "ACCEPT_FOR_COMMIT":
        reason = review_acceptance_hold(state, *bound, dispatch, dispatch["result"])
        if reason:
            return reason
        if any(item.get("status") == "COMPLETED" and not _nonempty(item.get("evidence_ref")) for item in bound):
            return "completed review attempt lacks an evidence reference"
    authority = ledger.get("authority") or {}
    if not (any("receipt_sha256" in item for item in bound)
            or route.get("operation") == "review_candidate" and (
                "controller" in authority or "resume_from" in route
                or review["evidence_ref"].endswith("#/native/review"))):
        return None
    if packet_path is None:
        return "native review requires its approved Task Packet"
    from governance_tools.orchestrator_delivery import verify_recorded_review

    try:
        if len(bound) != 1:
            raise ValueError("review does not bind a unique attempt")
        return verify_recorded_review(packet_path, authority, state, dispatch, route, bound[0], review)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return str(error)


def _section(path, heading):
    return _section_match(path.read_text(encoding="utf-8"), heading)[1]


def _section_match(document, heading):
    match = re.search(rf"^## {heading}[^\S\n]*\n(.*?)(?=^## |\Z)", document, re.MULTILINE | re.DOTALL)
    if not match:
        raise ValueError(f"missing ## {heading}")
    return match


def _json_block(section):
    return json.loads(_json_block_match(section)[1])


def _json_block_match(section):
    blocks = list(re.finditer(r"^```json[ \t]*\r?\n(.*?)^```[ \t]*\r?$", section, re.MULTILINE | re.DOTALL))
    if len(blocks) != 1:
        raise ValueError("expected one JSON block")
    return blocks[0]


def _packet(document):
    identity = _section_match(document, "identity")[1]
    task_ids = re.findall(r"^- task_id:[ \t]*(\S+)[ \t]*\r?$", identity, re.MULTILINE)
    if len(task_ids) != 1:
        raise ValueError("Task Packet identity must specify exactly one task_id")
    declarations = {}
    for line in identity.splitlines():
        bullet = re.match(r"[ \t]*[-*+][ \t]+(.*)", line)
        if bullet is None:
            continue
        key = re.split(r"[:\s]", bullet[1], maxsplit=1)[0].strip("`*_")
        key = key.casefold()
        if key not in {"target_repository", "depends_on_merged", "depends_on_reviewed"}:
            continue
        field = re.fullmatch(r"[^:\s]+[ \t]*:[ \t]*(.*)", bullet[1])
        if key == "depends_on_reviewed":
            if key in declarations or field is None:
                raise ValueError("Task Packet must declare depends_on_reviewed at most once")
            value = field[1].strip()
            # Accept the identity section's inline task-ID list without a YAML dependency.
            if re.fullmatch(r"\[\s*[\w.-]+(?:\s*,\s*[\w.-]+)*\s*\]", value):
                parents = [parent.strip() for parent in value[1:-1].split(",")]
            else:
                parents = json.loads(value)
            if (not isinstance(parents, list) or not all(
                    _nonempty(parent) and not any(char.isspace() for char in parent) for parent in parents)
                    or len(set(parents)) != len(parents) or task_ids[0] in parents):
                raise ValueError("depends_on_reviewed must list distinct prerequisite task IDs other than this task")
            declarations[key] = parents
            continue
        pattern = r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+" + (r"#[1-9][0-9]*" if key == "depends_on_merged" else "")
        if key in declarations or field is None or not re.fullmatch(pattern, field[1].strip()):
            raise ValueError(f"Task Packet {key} must be " + ("OWNER/REPO#N" if key == "depends_on_merged" else "OWNER/REPO"))
        declarations[key] = field[1].strip()
    routing = _json_block(_section_match(document, "routing")[1])
    for key in ("target_repository", "depends_on_merged"):
        routing.pop(key, None)
    if "depends_on_reviewed" in routing:
        raise ValueError("depends_on_reviewed must be declared in Task Packet identity")
    routing.update(declarations)
    return task_ids[0], routing


def _merged_dependency(packet):
    """A Ready/open/closed PR cannot substitute for a merged result (T0 only)."""
    dependency = packet.get("depends_on_merged")
    if dependency is None:
        return None
    from governance_tools import t0_delivery_status as t0
    repo, _, number = dependency.casefold().partition("#")
    result = {"pr": dependency, "satisfied": False, "reason": "merged dependency unknown"}
    try:
        row = json.loads(t0._runner(["gh", "api", f"repos/{repo}/pulls/{number}"], timeout=15))
        if (not isinstance(row, dict) or type(row.get("number")) is not int
                or row["number"] != int(number) or row.get("base", {}).get("repo", {}).get("full_name", "").casefold() != repo
                or type(row.get("merged")) is not bool):
            return result
        if row["merged"] is True and row.get("state") == "closed" and _nonempty(row.get("merged_at")):
            result.update(satisfied=True, reason="GitHub confirms merged result")
        elif row["merged"] is False:
            result["reason"] = "dependency has not merged"
    except Exception:
        pass
    return result


def _route_key(route):
    stage, role = route["stage"], route["role"]
    if not _nonempty(stage) or not _nonempty(role):
        raise ValueError("a route must name a stage and role")
    return stage, role


def _relative_parts(value):
    if not _nonempty(value):
        raise ValueError("path must be a nonempty repo-relative string")
    parts = value.replace("\\", "/").split("/")
    if any(part in {"", ".", ".."} or part.casefold() == ".git"
           or re.fullmatch(r"(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?", part, re.IGNORECASE)
           or re.search(r'[<>:"|?*\x00-\x1f]', part) or part.endswith((".", " ")) for part in parts):
        raise ValueError(f"unsafe relative path: {value!r}")
    return tuple(parts)


def _controller_memory(packet_path):
    # Standalone status packets use their own directory as the read boundary.
    return next((parent for parent in packet_path.parents if parent.name.casefold() == "memory"),
                packet_path.parent)


def _read_run_state(packet_path, routing):
    from governance_tools.review_evidence import read_controller_file

    state_path = packet_path.parent.joinpath(*_relative_parts(routing["run_state"]))
    if state_path == packet_path:
        raise ValueError("Run State must be separate from its Task Packet")
    source = read_controller_file(state_path, _controller_memory(packet_path))
    return _json_block(_section_match(source.decode("utf-8"), "routing observations")[1])


def _dependencies(routes):
    direct = {}
    writes = {}
    for route in routes:
        key = _route_key(route)
        if key in direct:
            raise ValueError("duplicate stage and role in route graph")
        depends_on = route.get("depends_on", [])
        write_paths = route.get("write_paths")
        if not isinstance(depends_on, list) or not isinstance(write_paths, list):
            raise ValueError("advance requires declared write_paths and a list of dependencies")
        direct[key] = {_route_key(dependency) for dependency in depends_on}
        if len(direct[key]) != len(depends_on):
            raise ValueError(f"repeated dependency for {key}")
        writes[key] = {tuple(part.casefold() for part in _relative_parts(path)) for path in write_paths}
    if any(dependencies - direct.keys() for dependencies in direct.values()):
        raise ValueError("route graph references an undeclared dependency")
    try:
        order = tuple(TopologicalSorter(direct).static_order())
    except CycleError as error:
        raise ValueError("route graph contains a cycle") from error
    ancestors = {}
    for key in order:
        ancestors[key] = direct[key].union(*(ancestors[parent] for parent in direct[key]))
        for previous in ancestors.keys() - ancestors[key] - {key}:
            if any(one[:len(two)] == two or two[:len(one)] == one
                   for one in writes[key] for two in writes[previous]):
                raise ValueError(f"unordered routes have overlapping write paths: {previous}, {key}")
    declared = {_route_key(route): route for route in routes}
    resumed = set()
    for key, route in declared.items():
        freeze_from = route.get("freeze_from")
        if "review_evidence" in route or "resume_from" in route:
            from governance_tools.review_evidence import evidence_refs
            evidence_refs(route.get("review_evidence", []))
            if (route.get("operation") != "review_candidate" or route["role"] != "reviewer"
                    or freeze_from is None or route["write_paths"] or len(_relative_parts(route["stage"])) != 1):
                raise ValueError("staged review evidence requires an independent read-only frozen review")
        if "resume_from" in route:
            predecessor = _route_key(route["resume_from"])
            original = declared.get(predecessor, {})
            if (predecessor in resumed or original.get("operation") != "review_candidate"
                    or original.get("role") != "reviewer" or "resume_from" in original
                    or "repair_for" in route or "repair_for" in original
                    or freeze_from != original.get("freeze_from")
                    or direct[key] != {predecessor, _route_key(freeze_from)}
                    or not set(original.get("review_evidence", [])) < set(route.get("review_evidence", []))):
                raise ValueError("evidence resume requires one bounded route on the original frozen review")
            resumed.add(predecessor)
        if freeze_from is not None and (
            route.get("operation") != "review_candidate"
            or _route_key(freeze_from) not in direct[key]
            or declared[_route_key(freeze_from)].get("operation") != "test_candidate"
        ):
            raise ValueError("review must bind a declared test dependency")
        repair_for = route.get("repair_for")
        if "repair_on_test_failure" in route and (
                type(route["repair_on_test_failure"]) is not bool or repair_for is None):
            raise ValueError("repair_on_test_failure must be a boolean on a guarded repair route")
        if repair_for is not None and (
            _route_key(repair_for) not in ancestors[key]
            or declared[_route_key(repair_for)].get("operation") != "review_candidate"
        ):
            raise ValueError("repair branch must depend on its declared reviewer")
    return direct


def validate_test_repair_sources(routes, dependencies):
    """Bind opt-in to the existing single correction lane and its original T0 test."""
    if not any(route.get("repair_on_test_failure") is True for route in routes):
        return
    guarded = [route for route in routes if "repair_for" in route]
    by_operation = {route.get("operation"): route for route in guarded}
    if (len(guarded) != 3 or by_operation.keys() != {"implement_patch", "test_candidate", "review_candidate"}
            or any(route.get("repair_on_test_failure") is not True for route in guarded)):
        raise ValueError("test failure repair requires opt-in across one correction lane")
    correction = by_operation["implement_patch"]
    retest = by_operation["test_candidate"]
    rereview = by_operation["review_candidate"]
    primary_key = _route_key(correction["repair_for"])
    if (any(_route_key(route["repair_for"]) != primary_key for route in guarded)
            or dependencies[_route_key(correction)] != {primary_key}
            or dependencies[_route_key(retest)] != {_route_key(correction)}
            or dependencies[_route_key(rereview)] != {_route_key(retest)}
            or not rereview.get("freeze_from") or _route_key(rereview["freeze_from"]) != _route_key(retest)):
        raise ValueError("test failure repair must follow the single reviewer, correction, retest, rereview chain")
    declared = {_route_key(route): route for route in routes}
    primary = declared[primary_key]
    frozen = primary.get("freeze_from")
    test = declared.get(_route_key(frozen)) if frozen is not None else None
    if (primary["role"] != "reviewer" or rereview["role"] != "reviewer" or "repair_for" in primary
            or not test or "repair_for" in test
            or test.get("operation") != "test_candidate" or test.get("tier") != "T0"
            or _route_key(test) not in dependencies[primary_key]):
        raise ValueError("test failure repair requires the primary reviewer's original direct T0 test dependency")


def _has_product_test_failure(attempt):
    digest = attempt.get("receipt_sha256")
    return (attempt.get("status") == "FAILED" and attempt.get("failure_kind") == "product_test_failure"
            and _nonempty(attempt.get("evidence_ref")) and isinstance(digest, str)
            and SHA256.fullmatch(digest) is not None)


def repair_trigger(packet, route, attempts):
    """Return the trigger and its exact predecessor in the trusted advance ledger."""
    if "repair_for" not in route:
        return None
    reviewer_key = _route_key(route["repair_for"])
    reviewer_attempt = attempts.get(reviewer_key, {})
    if (reviewer_attempt.get("status") == "COMPLETED"
            and reviewer_attempt.get("review_decision") == "CHANGES_REQUESTED"):
        return "review_changes_requested", reviewer_key
    if route.get("repair_on_test_failure") is not True or reviewer_attempt:
        return None
    reviewer = next(item for item in packet["routes"] if _route_key(item) == reviewer_key)
    frozen = reviewer.get("freeze_from")
    if frozen is not None:
        test_key = _route_key(frozen)
        if _has_product_test_failure(attempts.get(test_key, {})):
            return "product_test_failure", test_key
    return None


@contextmanager
def _state_lock(state_path):
    # Keep the sidecar inode stable for competing processes. The OS releases
    # the lock when the descriptor closes, including on process termination.
    lock_path = state_path.with_name(f"{state_path.name}.advance.lock")
    if lock_path.resolve() != lock_path:
        raise ValueError("redirected Run State lock")
    deadline = monotonic() + 2
    with lock_path.open("a+b", buffering=0) as handle:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN} or monotonic() >= deadline:
                    raise
                sleep(0.01)
        if lock_path.resolve() != lock_path:
            raise ValueError("Run State lock changed")
        yield


def _current_time(state):
    return max(datetime.now(timezone.utc), _timestamp(state["as_of"])).isoformat()


def _advance_memory(state_path, authority, packet_path):
    return (Path(authority["controller"]) / "memory" if authority and "controller" in authority
            else _controller_memory(packet_path or state_path))


def _advance_state(path, task_id, packet, digest, dependencies, authority_binding, *, packet_path=None):
    from governance_tools.review_evidence import read_controller_file

    source = read_controller_file(path, _advance_memory(path, authority_binding, packet_path))
    document = source.decode("utf-8")
    section = _section_match(document, "routing observations")
    state = _json_block(section[1])
    evaluated = evaluate(task_id, packet, state, packet_path=packet_path)
    accepted_threads = [item["thread_id"] for item in evaluated["dispatches"] if item["acknowledged"]]
    if len(accepted_threads) != len(set(accepted_threads)):
        raise ValueError("Run State has duplicate accepted carrier thread identities")
    binding = {key: state["main"][key] for key in ("thread_id", "invocation_id", "started_at")}
    ledger = state.setdefault("advance", {"packet_sha256": digest, "main": binding,
                                          "authority": authority_binding, "attempts": []})
    if ledger["packet_sha256"] != digest or ledger["main"] != binding:
        raise ValueError("Run State is already bound to a different approved packet or invocation")
    if ledger.get("authority") != authority_binding:
        raise ValueError("Run State is already bound to different dispatch authority")
    attempts = {}
    seen_ids = set()
    test_routes = {_route_key(route) for route in packet["routes"]
                   if route.get("operation") == "test_candidate" and route.get("tier") == "T0"}
    for attempt in ledger["attempts"]:
        route, identifier = _route_key(attempt), attempt["attempt_id"]
        status = attempt["status"]
        missing_review_ref = status == "COMPLETED" and route[1] == "reviewer" and "evidence_ref" not in attempt
        if (route not in dependencies or route in attempts or not isinstance(identifier, str)
                or not re.fullmatch(r"[a-f0-9]{32}", identifier)
                or identifier in seen_ids or not isinstance(status, str)
                or status not in (ADVANCE_RESULTS | {"RESERVED"})
                or (status in {"COMPLETED", "FAILED"} and not missing_review_ref
                    and not _nonempty(attempt.get("evidence_ref")))
                or (status == "HOLD" and not _nonempty(attempt.get("reason")))):
            raise ValueError("malformed or duplicate Run State advance reservation")
        if "failure_kind" in attempt and (route not in test_routes or not _has_product_test_failure(attempt)):
            raise ValueError("Run State has an unqualified product test failure")
        seen_ids.add(identifier)
        attempts[route] = attempt
    return source, section, state, evaluated, attempts


def _save_advance_state(path, source, section, state, packet_path=None):
    from governance_tools.review_evidence import read_controller_file

    state["as_of"] = _current_time(state)
    start, end = _json_block_match(section[1]).span(1)
    offset = section.start(1)
    document = source.decode("utf-8")
    newline = "\r\n" if "\r\n" in section[1] else "\n"
    encoded = json.dumps(state, ensure_ascii=False, indent=2).replace("\n", newline)
    data = (document[:offset + start] + encoded + newline + document[offset + end:]).encode("utf-8")
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        memory = _advance_memory(path, state.get("advance", {}).get("authority"), packet_path)
        if read_controller_file(path, memory) != source:
            raise ValueError("Run State changed during advance; nothing replaced")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _review_attempt_holds(packet, state, attempts, evaluated, packet_path):
    dispatches = {row["dispatch_id"]: row for row in evaluated["dispatches"]}
    held = {}
    for key, attempt in attempts.items():
        if key[1] != "reviewer" or attempt["status"] != "COMPLETED":
            continue
        decision = attempt.get("review_decision")
        dispatch = dispatches.get(attempt["attempt_id"])
        review = {}
        if (decision in ("ACCEPT_FOR_COMMIT", "CHANGES_REQUESTED") and _nonempty(attempt.get("evidence_ref"))
                and dispatch and _route_key(dispatch) == key and dispatch["result_received"]):
            review = evaluate(state["task_id"], packet, state, packet_path=packet_path,
                              review_dispatch_id=attempt["attempt_id"])["review"]
            if review.get("decision") == decision:
                continue
        reason = review.get("reason") or "completed review lacks a qualified dispatch and result"
        held[key] = reason
        for downstream in _downstream(packet["routes"], key):
            held[downstream] = reason
    return held


def _route_status(key, depends_on, attempts, observed, route, packet, selection, held):
    if key in held:
        return "HOLD", held[key]
    if "repair_for" in route:
        decision = attempts.get(_route_key(route["repair_for"]), {}).get("review_decision")
        if decision == "ACCEPT_FOR_COMMIT":
            return "SKIPPED", "first candidate accepted by the independent reviewer"
        if decision == "BLOCKED":
            return "BLOCKED", "reviewer reported a blocker"
        trigger = repair_trigger(packet, route, attempts)
        if trigger is None:
            return "WAITING", "repair requires qualified product test failure or exact-target review changes"
        if trigger[0] == "product_test_failure":
            # The failed test blocks the original reviewer. Only its edge to
            # the correction lane may be bypassed, never any other dependency.
            depends_on = depends_on - {_route_key(route["repair_for"])}
    if key in attempts:
        attempt = attempts[key]
        return attempt["status"], attempt.get("reason", "")
    if key in observed:
        return "HOLD", "existing carrier dispatch needs explicit reconciliation"
    if "resume_from" in route:
        previous = _route_key(route["resume_from"])
        original = attempts.get(previous, {})
        if original.get("review_decision") == "ACCEPT_FOR_COMMIT":
            return "SKIPPED", "original review accepted"
        if original.get("status") == "COMPLETED":
            return "SKIPPED", "original review requires the existing correction route"
        from governance_tools.review_evidence import evidence_only_attempt

        if not evidence_only_attempt(original):
            return ("HOLD", "original review has no controller-qualified evidence-only blocker") if original else (
                "WAITING", "independently verified evidence gap required")
        # Bypass only the explicit BLOCKED review edge. Its tester and all
        # existing authorization and dispatch gates still apply.
        depends_on = depends_on - {previous}
    pending = [parent for parent in depends_on
               if parent in held or attempts.get(parent, {}).get("status") != "COMPLETED"]
    if pending:
        return "WAITING", "dependencies are not completed"
    if selection["status"] != "SELECT":
        return "HOLD", selection.get("reason", "retry requires explicit reconciliation")
    return "READY", ""


def _finish_attempt(state, attempt, result, packet, *, packet_path):
    from governance_tools.review_evidence import EVIDENCE_ONLY_BLOCK, authority_hold, recovery_hold, review_acceptance_hold

    route = next(route for route in packet["routes"] if _route_key(route) == _route_key(attempt))
    status, ref = result.get("status"), result.get("evidence_ref")
    if not isinstance(status, str) or status not in ADVANCE_RESULTS or (status != "HOLD" and not _nonempty(ref)):
        status, ref = "HOLD", None
        result = {"reason": "dispatch adapter did not supply a qualified outcome"}
    if "failure_kind" in result and (route.get("operation") != "test_candidate" or route.get("tier") != "T0"
                                    or not _has_product_test_failure(result)):
        status, ref = "HOLD", None
        result = {"reason": "dispatch adapter did not supply a qualified product test failure"}
    frozen = result.get("review_candidate")
    if frozen is not None:
        target = frozen.get("target") if isinstance(frozen, dict) else None
        refs = frozen.get("evidence_refs") if isinstance(frozen, dict) else None
        if (status != "COMPLETED" or route.get("operation") != "test_candidate"
                or not isinstance(target, str) or not re.fullmatch(r"[a-f0-9]{64}", target)
                or not isinstance(refs, list) or not all(_nonempty(item) for item in refs) or ref not in refs):
            status, ref = "HOLD", None
            result = {"reason": "tester did not produce a valid frozen review candidate"}
        else:
            attempt["review_candidate"] = {"target": target, "evidence_refs": list(refs)}
    observation = result.get("observation") if status == "COMPLETED" else None
    proposed_decision = None
    if attempt["role"] == "reviewer" and isinstance(observation, dict):
        review_result = observation.get("result", {})
        verdict = review_result.get("verdict") if isinstance(review_result, dict) else None
        if isinstance(verdict, str):
            proposed_decision = REVIEW_DECISIONS.get(verdict.strip().casefold())
        if proposed_decision == "ACCEPT_FOR_COMMIT":
            hold_reason = review_acceptance_hold(state, attempt, result, observation, review_result)
            if hold_reason:
                status, observation = "HOLD", None
                result = {**result, "reason": hold_reason}
    receipt_digest = result.get("receipt_sha256")
    if isinstance(receipt_digest, str) and SHA256.fullmatch(receipt_digest):
        attempt["receipt_sha256"] = receipt_digest
    accepted = False
    decision = None
    review = {}
    if observation is not None:
        try:
            if (observation.get("synthetic") or _route_key(observation) != _route_key(attempt)
                    or _timestamp(observation["started_at"]) < _timestamp(attempt["reserved_at"])):
                raise ValueError("carrier observation does not bind this reservation")
            candidate = {**state, "as_of": _current_time(state),
                         "dispatches": [*state.get("dispatches", []), observation]}
            if proposed_decision in {"ACCEPT_FOR_COMMIT", "CHANGES_REQUESTED"}:
                if observation.get("dispatch_id") != attempt["attempt_id"]:
                    raise ValueError("review observation does not bind this reservation")
                completed = {**attempt, "status": "COMPLETED", "evidence_ref": ref,
                             "review_decision": proposed_decision}
                candidate["advance"] = {
                    **state["advance"],
                    "attempts": [completed if row is attempt else row for row in state["advance"]["attempts"]],
                }
            evaluated = evaluate(state["task_id"], packet, candidate, packet_path=packet_path,
                                 review_dispatch_id=attempt["attempt_id"])
            last = evaluated["dispatches"][-1]
            if not last["acknowledged"] or (status == "COMPLETED" and not last["result_received"]):
                raise ValueError("carrier evidence lacks an accepted acknowledgement or result")
            if any(item["acknowledged"] and item["thread_id"] == last["thread_id"]
                   for item in evaluated["dispatches"][:-1]):
                raise ValueError("carrier thread identity was already accepted for this Run State")
            state["dispatches"] = candidate["dispatches"]
            review = evaluated["review"]
            decision = review.get("decision") if review.get("dispatch_id") == last["dispatch_id"] else None
            accepted = decision == "ACCEPT_FOR_COMMIT"
            if attempt["role"] == "reviewer" and decision:
                attempt["review_decision"] = decision
                if (decision == "BLOCKED" and "evidence_gap" in review
                        and not recovery_hold(state) and not authority_hold(result, observation)):
                    attempt["block_class"] = EVIDENCE_ONLY_BLOCK
                    attempt["evidence_gap"] = review["evidence_gap"]
                # Receipt completion is separate from acceptance of the patch.
                # Only the declared repair lane can act on a rejected candidate.
                if (route.get("operation") == "review_candidate" and status == "COMPLETED"
                        and decision == "CHANGES_REQUESTED"
                        and any(repair.get("repair_for") == {"stage": attempt["stage"], "role": attempt["role"]}
                                for repair in packet["routes"])):
                    accepted = True
        except (ValueError, KeyError, TypeError, AttributeError):
            status, ref = "HOLD", None
            result, accepted = {"reason": "carrier observation failed Run State validation"}, False
    if attempt["role"] == "reviewer" and status == "COMPLETED" and not accepted:
        status = "HOLD"
        reason = "reviewer outcome does not satisfy the exact-target review contract"
        if "evidence_gap" in attempt:
            result = {**result, "reason": "independent reviewer requires supplemental evidence"}
        else:
            result = {**result, "reason": recovery_hold(state) or authority_hold(result, observation or {})
                      or (review.get("reason") if decision == "BLOCKED" or review.get("status") == "HOLD" else None)
                      or reason}
    attempt.update(status=status, finished_at=_current_time(state))
    if status == "FAILED" and "failure_kind" in result:
        attempt["failure_kind"] = result["failure_kind"]
    if _nonempty(ref):
        attempt["evidence_ref"] = ref
    if _nonempty(result.get("reason")):
        attempt["reason"] = result["reason"]
    elif status == "HOLD":
        attempt["reason"] = "dispatch adapter held the route without a qualified reason"
    if status == "HOLD" and attempt["role"] == "reviewer" and attempt.get("block_class") != EVIDENCE_ONLY_BLOCK:
        attempt.update(block_class="non_recoverable", hold_reason=attempt["reason"])


def _authorization_status(authorize, task_id, route, profile):
    try:
        if authorize(task_id, deepcopy(route), deepcopy(profile)) is True:
            return "READY", ""
    except Exception as error:
        return "HOLD", f"caller policy raised {type(error).__name__}"
    return "HOLD", "caller has not authorized this route and profile"


def _advance_summary(evaluated, outputs, attempts, dependencies):
    for key in TopologicalSorter(dependencies).static_order():
        route = outputs[key]
        if route["status"] == "RESERVED":
            route.update(status="HOLD", reason="existing reservation requires reconciliation")
        if route["status"] == "WAITING" and any(
            outputs[parent]["status"] in {"FAILED", "BLOCKED", "HOLD"} for parent in dependencies[key]
        ):
            route.update(status="BLOCKED", reason="a dependency did not complete")
    return {**evaluated, "advance": {"routes": list(outputs.values()), "attempts": list(attempts.values())}}


def _downstream(routes, key):
    """Route keys, in packet order, that directly or transitively depend on ``key``."""
    blocked = {key}
    changed = True
    while changed:
        changed = False
        for route in routes:
            if _route_key(route) not in blocked and any(_route_key(dep) in blocked for dep in route.get("depends_on", [])):
                blocked.add(_route_key(route))
                changed = True
    return [_route_key(route) for route in routes if _route_key(route) in blocked - {key}]


def _reconcile_receipt(packet_path, attempt_id):
    receipt_path = packet_path.parent / f"dispatch-{attempt_id}.json"
    receipt = {"path": receipt_path.name, "state": "absent"}
    if receipt_path.is_symlink() or receipt_path.exists():
        receipt["state"] = "unreadable"
        try:
            if not receipt_path.is_symlink() and receipt_path.is_file():
                receipt_bytes = receipt_path.read_bytes()
                data = json.loads(receipt_bytes.decode("utf-8"))
                if isinstance(data, dict) and data.get("attempt_id") == attempt_id:
                    receipt.update(state="present", sha256=hashlib.sha256(receipt_bytes).hexdigest(),
                                   status=data.get("status") if isinstance(data.get("status"), str) else None)
        except (OSError, UnicodeError, ValueError, RecursionError):
            pass
    return receipt


def reconcile_report(task_packet):
    """Inspect held reservations without changing the packet, state, or receipts."""
    packet_path = Path(task_packet).absolute()
    payload = packet_path.read_bytes()
    task_id, packet = _packet(payload.decode("utf-8"))
    state = _read_run_state(packet_path, packet)
    ledger = state.get("advance")
    routes = {_route_key(route): route for route in packet["routes"]}
    reserved = []
    held = []
    for attempt in ledger.get("attempts", []) if ledger is not None else []:
        if attempt["status"] not in {"RESERVED", "HOLD"}:
            continue
        attempt_id = attempt.get("attempt_id")
        key = (attempt.get("stage"), attempt.get("role"))
        if not isinstance(attempt_id, str) or not re.fullmatch(r"[a-f0-9]{32}", attempt_id):
            raise ValueError("malformed Run State advance reservation")
        receipt = _reconcile_receipt(packet_path, attempt_id)
        if attempt["status"] == "HOLD":
            # A held attempt needs no route data; keep reporting it after a packet change.
            fields = ("stage", "role", "attempt_id", "profile", "reserved_at",
                      "finished_at", "reason", "evidence_ref")
            held.append({**{field: attempt[field] for field in fields if field in attempt}, "receipt": receipt})
            continue
        if key not in routes:
            raise ValueError("malformed Run State advance reservation")
        route = routes[key]
        operation = route.get("operation")
        requires = ["confirm_no_live_advance", "owner_approved_new_task_packet"]
        if operation == "test_candidate":
            requires.append("worktree_without_candidate_changes")
        reserved.append({**{field: attempt[field] for field in ("stage", "role", "attempt_id", "profile", "reserved_at")},
                         "operation": operation, "receipt": receipt,
                         "dependents_blocked": [stage for stage, _ in _downstream(packet["routes"], key)],
                         "next_step": "inspect_worktree" if operation == "test_candidate" else "relaunch_with_new_run_state",
                         "requires": requires})
    return {"task_id": task_id,
            "packet_matches_ledger": None if ledger is None else hashlib.sha256(payload).hexdigest() == ledger["packet_sha256"],
            "liveness": "UNKNOWN",
            "liveness_note": "adapters run outside the Run State lock; confirm no advance invocation is still running",
            "reserved_count": len(reserved), "capacity_blocked": len(reserved) >= ADVANCE_PARALLELISM,
            "reserved": reserved, "held_count": len(held), "held": held}


_GITHUB_REMOTE = re.compile(r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?",
                            re.IGNORECASE)
_GITHUB_SSH_REMOTE = re.compile(r"ssh://git@github\.com(?::[0-9]+)?/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?",
                                re.IGNORECASE)
# Files that identify a Framework checkout whatever its remotes say.
_FRAMEWORK_MARKERS = ("governance/SYSTEM_PROMPT.md", "governance_tools/plan_current_state.py")


def _worktree_identities(worktree, *, declared=False):
    """Collect URL identities and content; preserve legacy inference by default."""
    from governance_tools.composed_hook import _git_environment

    def git(*args, ok=(0,)):
        result = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True,
                                timeout=15, env=_git_environment())
        # Decide by exit code only: Git messages are localized.
        if result.returncode not in ok:
            raise ValueError("unverifiable repository identity")
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    root = Path(git("rev-parse", "--show-toplevel")[0])
    content = all((root / marker).is_file() for marker in _FRAMEWORK_MARKERS)
    urls = []
    for name in git("remote"):
        configured = {key: git("config", "--get-all", f"remote.{name}.{key}", ok=(0, 1))
                      for key in ("url", "pushurl")}
        urls += configured["url"] + configured["pushurl"]
        for args in (("remote", "get-url", "--all", name), ("remote", "get-url", "--push", "--all", name)):
            try:
                effective = git(*args)
                # Without a configured URL, Git may echo the remote name.
                if not declared or configured["url"] or ("--push" in args and configured["pushurl"]):
                    urls += effective
            except (OSError, subprocess.SubprocessError, ValueError):
                if not declared:
                    raise
                # Missing fetch/push URLs are no evidence either way. Continue
                # checking all other readable URLs.
    matches = [(_GITHUB_REMOTE.fullmatch(url) or (_GITHUB_SSH_REMOTE.fullmatch(url) if declared else None))
               for url in urls]
    return {match.group(1).casefold() for match in matches if match}, content, bool(urls), any(match is None for match in matches)


def _governed_worktree(worktree):
    """Infer admission conservatively from content and every configured URL."""
    from governance_tools.plan_current_state import FRAMEWORK, wip_scope
    try:
        scope, _ = wip_scope(Path(__file__).resolve().parents[1] / "PLAN.md")
    except (OSError, ValueError):
        scope = None
    try:
        identities, content, has_urls, unknown = _worktree_identities(worktree)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return True
    return bool((content and (scope is None or FRAMEWORK.casefold() in scope))
                or (has_urls and (scope is None or unknown or bool(identities.intersection(scope)))))


def _mission_grant_mode(document):
    from governance_tools import mission_grant as grant
    from governance_tools.plan_current_state import mission_grant_mode
    try:
        if grant.packet_section(document) is None:
            return None
    except ValueError:
        pass  # A malformed packet section still needs its own shadow report.
    try:
        return mission_grant_mode(Path(__file__).resolve().parents[1] / "PLAN.md")
    except (OSError, UnicodeError) as error:
        return UNKNOWN, f"Mission grant mode source unavailable: {error}"
    except ValueError as error:
        return UNKNOWN, str(error)


def _mission_retry_count(packet, state, facts, slice_id):
    """Count every retry/repair reservation once across this slice's packets.

    Current-packet history comes only from the trusted Run State. The Controller
    attests complete other-packet history, including an explicit zero when this
    is the only packet. An in-flight reservation already occupies one attempt;
    settlement changes its status, without adding another count.
    """
    ledger = state.get("advance") if isinstance(state, dict) else None
    history = ledger.get("attempts") if isinstance(ledger, dict) else None
    usage = facts.get("slice_retry_usage")
    usage = usage.get(slice_id) if isinstance(usage, dict) else None
    if (not isinstance(history, list) or not isinstance(usage, dict)
            or usage.get("complete") is not True or not _nonempty(usage.get("evidence_ref"))
            or not _units(usage.get("other_packet_attempts"))):
        return None
    routes = {_route_key(route): route for route in packet["routes"]}
    seen_ids, seen_routes = set(), set()
    count = usage["other_packet_attempts"]
    for attempt in history:
        if (not isinstance(attempt, dict) or not _nonempty(attempt.get("stage"))
                or not _nonempty(attempt.get("role"))):
            return None
        key, identifier = _route_key(attempt), attempt.get("attempt_id")
        if (key not in routes or key in seen_routes or not _nonempty(identifier) or identifier in seen_ids
                or attempt.get("status") not in (ADVANCE_RESULTS | {"RESERVED"})):
            return None
        seen_ids.add(identifier)
        seen_routes.add(key)
        route = routes[key]
        if route.get("operation") in {"retry", "repair"} or "repair_for" in route or "resume_from" in route:
            count += 1
    return count


def _mission_grant_report(document, packet, mission_context, eligible=None, *, state=None, mode=None):
    """Read fresh Controller facts, without deriving authority from packet prose."""
    from governance_tools import mission_grant as grant
    try:
        section = grant.packet_section(document)
        if section is None:
            return None
        section_error = None
    except ValueError as error:
        section, section_error = "", str(error)
    mode, basis = mode if mode is not None else _mission_grant_mode(document)
    facts = {}
    try:
        # Only a trusted Controller may provide this callback. Refresh on each
        # reservation cycle, including after settlement of an earlier route.
        if mission_context is not None:
            facts = mission_context()
        if not isinstance(facts, dict):
            raise ValueError("Controller Mission facts unavailable")
        reference = grant.parse_reference(section)
        requests = []
        estimates = facts.get("estimated_usage")
        for route in packet["routes"]:
            if eligible is not None and _route_key(route) not in eligible:
                continue
            selected = choose_route(route)
            profile = selected.get("profile", {})
            request_id = f"{route['stage']}/{route['role']}"
            request = {
                "slice_id": reference["slice_id"], "request_id": request_id,
                "repository": packet.get("target_repository"), "paths": route.get("write_paths"),
                "model": profile.get("model"), "tools": route.get("tools"),
                "capabilities": route.get("required_capabilities"), "operation": route.get("operation"),
                "dependencies": [packet["depends_on_merged"]] if "depends_on_merged" in packet else [],
                "fallback": profile.get("id") == route.get("authorized_fallback"),
                "repair": "repair_for" in route or "resume_from" in route,
                "own_branch": facts.get("own_branch") is True,
                "conditions_satisfied": facts.get("conditions_satisfied", {}).get(reference["slice_id"]) is True,
                "estimated_usage": estimates.get(request_id) if isinstance(estimates, dict) else None,
            }
            requests.append(request)
        retry_requests = [request for request in requests if request["repair"] or request["operation"] in {"retry", "repair"}]
        deferred = []
        if retry_requests:
            count = _mission_retry_count(packet, state, facts, reference["slice_id"])
            approved = grant.parse_grant(facts.get("grant_bytes"))
            limit = next(item["repairs"]["max_retries"] for item in approved["slices"]
                         if item["slice_id"] == reference["slice_id"])
            selected_retry = False
            for request in retry_requests:
                request["retry"] = count
                if count is not None:
                    if count >= limit and selected_retry:
                        deferred.append({"request_id": request["request_id"], "decision": "LOCAL_HOLD",
                                         "reason": "slice retry/repair limit reached"})
                    elif count < limit:
                        count += 1
                        selected_retry = True
            # Capacity deferral selects the reservation cohort in packet order.
            # The pure checker still validates that cohort atomically per slice;
            # an unknown count or any invalid selected request holds the cohort.
            deferred_ids = {row["request_id"] for row in deferred}
            requests = [request for request in requests if request["request_id"] not in deferred_ids]
        shadow = grant.evaluate_grant(
            facts.get("grant_bytes"), section, now=datetime.now(timezone.utc), requests=requests,
            **{key: facts.get(key) for key in ("approved_grant_sha256", "approved_owner_source", "revoked",
               "global_hold", "slice_usage", "mission_usage", "dependencies_merged")},
        )
        if deferred and shadow["slices"]:
            item = shadow["slices"][0]
            if not item["requests"]:
                item["reason"] = deferred[0]["reason"]
            outcomes = {row["request_id"]: row for row in item["requests"] + deferred}
            item["requests"] = [outcomes[f"{route['stage']}/{route['role']}"] for route in packet["routes"]
                                if f"{route['stage']}/{route['role']}" in outcomes]
    except Exception as error:
        shadow = {"decision": "MISSION_HOLD", "reason": section_error or str(error),
                  "slices": [], "merge_authorized": False}
    return {"mode": mode, "mode_basis": basis, "shadow": shadow}


def advance(task_packet, *, approved_packet_sha256, authorize, dispatch, authority_binding: dict | None = None,
            o300=None, mission_context=None, require_mission_grant=False, prepare_review=None,
            reviewed_dependencies=None, before_reserve=None):
    """Advance an approved packet in the foreground, with two workers per Run State.

    The caller owns the trusted Run State directory and authority for every
    route and adapter. Workers must lack write access to the Run State.
    Supply the worktree, expected HEAD, and externally approved execution
    context in ``authority_binding`` so a different context cannot reuse it.
    ``authorize(task_id, route, profile)`` is a local policy
    check. ``dispatch(task_id, route, profile, attempt_id)`` returns status and
    adapter-qualified evidence, with native observations only when available.
    A reservation is recorded before an adapter starts. An ambiguous attempt
    is kept for reconciliation without automatically starting a replacement.
    Declared targets require admission when in scope, even without a worktree;
    otherwise repository applicability is inferred from the bound worktree.
    ``mission_context()`` supplies fresh, trusted grant and existing budget
    facts (see mission_grant). With a readable default-old PLAN it affects shadow only.
    Event-driven continuation requires enabled mode at every reservation cycle.
    A trusted Controller must verify any reviewed prerequisites. The optional
    reservation guard records continuation admission after route and grant checks.
    The delivery adapter preflights any staged review evidence before reservation
    and carries the verified snapshot to the reviewer.
    """
    from governance_tools.review_evidence import recovery_hold

    if authority_binding is not None:
        if not isinstance(authority_binding, dict):
            raise ValueError("dispatch authority binding must be a JSON object")
        authority_binding = json.loads(json.dumps(authority_binding, sort_keys=True, allow_nan=False))
    packet_path = Path(task_packet).resolve(strict=True)
    payload = packet_path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != approved_packet_sha256:
        raise ValueError("Task Packet differs from the independently approved bytes")
    task_id, packet = _packet(payload.decode("utf-8"))
    document = payload.decode("utf-8")

    def annotate(result, report=None):
        report = report if report is not None else _mission_grant_report(document, packet, mission_context)
        if report is not None:
            result["mission_grant"] = report
        return result

    state_path = packet_path.parent.joinpath(*_relative_parts(packet["run_state"]))
    if state_path == packet_path or state_path.resolve(strict=True) != state_path:
        raise ValueError("invalid linked Run State path")
    dependencies = _dependencies(packet["routes"])
    validate_test_repair_sources(packet["routes"], dependencies)
    route_inputs = {_route_key(route): route for route in packet["routes"]}
    dependency = _merged_dependency(packet)
    if dependency is not None and not dependency["satisfied"]:
        return annotate({"task_id": task_id, "status": "HOLD", "reason": dependency["reason"],
                         "dependency": dependency, "commit_authorized": False, "push_authorized": False})
    reviewed = packet.get("depends_on_reviewed")
    if reviewed and (reviewed_dependencies is None or reviewed_dependencies(reviewed) is not True):
        return annotate({"task_id": task_id, "status": "HOLD",
                         "reason": "reviewed prerequisite lacks verified acceptance",
                         "commit_authorized": False, "push_authorized": False})
    # Both dispatch adapters converge here. Check once per approved candidate,
    # before the first reservation, never once per worker or retry.
    admission = None
    target = packet.get("target_repository")
    worktree = authority_binding.get("worktree") if authority_binding is not None else None
    declared_governed = False
    if target:
        from governance_tools.plan_current_state import FRAMEWORK, wip_scope
        try:
            scope, _ = wip_scope(Path(__file__).resolve().parents[1] / "PLAN.md")
            declared_governed = target.casefold() in {repo.casefold() for repo in scope}
        except (OSError, ValueError):
            declared_governed = True
        if authority_binding is not None and "worktree" in authority_binding:
            try:
                identities, content, *_ = _worktree_identities(worktree, declared=True)
                expected = target.casefold()
                matched = expected in identities or (expected == FRAMEWORK.casefold() and content)
            except (OSError, subprocess.SubprocessError, ValueError, IndexError, TypeError):
                matched = False
            if not matched:
                return annotate({"task_id": task_id, "status": "HOLD",
                        "reason": "worktree does not match declared target repository",
                        "commit_authorized": False, "push_authorized": False})
    governed = declared_governed or (authority_binding is not None and "worktree" in authority_binding and _governed_worktree(worktree))
    if o300 is not None or task_id.casefold().startswith("o300") or governed or require_mission_grant:
        if o300 is None:
            admission = {"global": UNKNOWN, "allowed": False, "reason":
                         "missing WIP admission inventory" if require_mission_grant else
                         "missing WIP admission inventory for governed repository" if governed else
                         "missing O300 inventory"}
        else:
            admission = o300.admit(task_id, packet_path)
        if admission["allowed"] is not True:
            return annotate({"task_id": task_id, "status": "HOLD", "wip": admission,
                             "commit_authorized": False, "push_authorized": False})
    jobs = {}
    entered = False
    with ThreadPoolExecutor(max_workers=ADVANCE_PARALLELISM) as executor:
        while True:
            scheduled, outputs = [], {}
            with _state_lock(state_path):
                source, section, state, evaluated, attempts = _advance_state(
                    state_path, task_id, packet, approved_packet_sha256, dependencies, authority_binding, packet_path=packet_path,
                )
                if not entered and before_reserve is not None and (attempts or state["dispatches"]):
                    return annotate({"task_id": task_id, "status": "HOLD",
                                     "reason": "continuation already has dispatch evidence",
                                     "commit_authorized": False, "push_authorized": False})
                if (not entered and attempts and admission is not None and admission.get("mode") == "dual"
                        and admission.get("decision") == "start"):
                    return annotate({"task_id": task_id, "status": "HOLD", "wip": {
                        **admission, "allowed": False, "decision": "already admitted; use exact packet finish"},
                        "commit_authorized": False, "push_authorized": False})
                entered = True
                observed = {_route_key(item) for item in evaluated["dispatches"]}
                reserved = sum(attempt["status"] == "RESERVED" for attempt in attempts.values())
                grant_mode = _mission_grant_mode(document)
                live_grant = grant_mode is not None and grant_mode[0] == "enabled"
                preflight = {}
                staged_reviews = {}
                slots = ADVANCE_PARALLELISM - reserved
                if len(packet["routes"]) != len(evaluated["routes"]):
                    raise ValueError("route selections do not match the approved route count")
                route_selections = list(zip(packet["routes"], evaluated["routes"]))
                held = _review_attempt_holds(packet, state, attempts, evaluated, packet_path)
                # Product continuation uses the successor's state from this
                # locked cycle, including HOLDs recorded after a prior route.
                continuation_hold = recovery_hold(state) if before_reserve is not None else None
                for route, selected in route_selections:
                    key = _route_key(route)
                    status, reason = _route_status(key, dependencies[key], attempts, observed, route, packet, selected, held)
                    if status == "READY" and continuation_hold:
                        status, reason = "HOLD", continuation_hold
                    if status == "READY" and not live_grant and ("resume_from" in route or require_mission_grant):
                        status, reason = "HOLD", "Mission grant must be enabled for continuation"
                    if status == "READY" and live_grant:
                        status, reason = _authorization_status(authorize, task_id, route, selected.get("profile"))
                        if status == "READY" and slots <= 0:
                            status, reason = "HOLD", "Run State capacity is occupied by reserved attempts"
                    if status == "READY" and ("review_evidence" in route or any(
                            candidate.get("resume_from") == {"stage": key[0], "role": key[1]}
                            for candidate in packet["routes"])):
                        try:
                            if prepare_review is None:
                                raise ValueError("review evidence preflight is unavailable")
                            staged_reviews[key] = prepare_review(route, attempts, evaluated, state)
                        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
                            status, reason = "HOLD", f"review evidence preflight: {error}"
                    if status == "READY" and live_grant:
                        slots -= 1
                    preflight[key] = (status, reason)
                eligible = {key for key, (status, _) in preflight.items() if status == "READY"}
                grant_report = _mission_grant_report(document, packet, mission_context, eligible, state=state, mode=grant_mode)
                grant_outcomes = {}
                if grant_report is not None:
                    grant_outcomes = {row["request_id"]: row for item in grant_report["shadow"]["slices"]
                                      for row in item["requests"]}
                for route, selected in route_selections:
                    key = _route_key(route)
                    status, reason = preflight[key]
                    profile = selected.get("profile")
                    if status == "READY" and grant_report is not None and grant_report["mode"] != "old":
                        outcome = grant_outcomes.get(f"{key[0]}/{key[1]}", {})
                        if grant_report["mode"] == UNKNOWN or outcome.get("decision") != "START":
                            status = "HOLD"
                            reason = "Mission grant: " + (grant_report["mode_basis"] if grant_report["mode"] == UNKNOWN
                                     else outcome.get("reason", grant_report["shadow"]["reason"]))
                    if status == "READY" and not live_grant:
                        status, reason = _authorization_status(authorize, task_id, route, profile)
                    if status == "READY" and before_reserve is not None and before_reserve() is not True:
                        status, reason = "HOLD", "continuation WIP reservation admission unavailable"
                    if status == "READY" and reserved < ADVANCE_PARALLELISM:
                        reservation = {"stage": key[0], "role": key[1], "status": "RESERVED",
                                       "attempt_id": uuid4().hex, "profile": profile["id"],
                                       "reserved_at": _current_time(state)}
                        staged = staged_reviews.get(key)
                        if staged is not None:
                            reservation["review_evidence"] = {**staged["binding"], "refs": list(staged["text"])}
                        if live_grant and "observed_usage" in grant_report["shadow"]:
                            reservation["observed_usage"] = grant_report["shadow"]["observed_usage"]
                        state["advance"]["attempts"].append(reservation)
                        scheduled.append((key, profile, reservation["attempt_id"], staged))
                        reserved += 1
                        status = "RESERVED"
                    if status == "READY" and reserved >= ADVANCE_PARALLELISM:
                        status, reason = "HOLD", "Run State capacity is occupied by reserved attempts"
                    outputs[key] = {"stage": key[0], "role": key[1], "status": status, "reason": reason}
                if scheduled:
                    if packet_path.read_bytes() != payload:
                        raise ValueError("approved Task Packet changed during advance")
                    _save_advance_state(state_path, source, section, state, packet_path)
            for key, profile, attempt_id, staged in scheduled:
                route = deepcopy(route_inputs[key])
                if staged is not None:
                    route["_staged_review_evidence"] = staged
                future = executor.submit(dispatch, task_id, route, deepcopy(profile), attempt_id)
                jobs[future] = (key, attempt_id)
            if not jobs:
                result = _advance_summary(evaluated, outputs, attempts, dependencies)
                if continuation_hold:
                    result.update(status="HOLD", reason=continuation_hold)
                if admission is not None:
                    result["wip"] = admission
                return annotate(result, grant_report)
            completed, _ = wait(jobs, return_when=FIRST_COMPLETED)
            results = []
            for future in completed:
                key, attempt_id = jobs.pop(future)
                try:
                    outcome = future.result()
                except Exception as error:
                    outcome = {"status": "HOLD", "reason": f"dispatch adapter raised {type(error).__name__}"}
                if not isinstance(outcome, dict):
                    outcome = {"status": "HOLD", "reason": "dispatch adapter returned an invalid outcome"}
                results.append((key, attempt_id, outcome))
            with _state_lock(state_path):
                source, section, state, _, attempts = _advance_state(
                    state_path, task_id, packet, approved_packet_sha256, dependencies, authority_binding, packet_path=packet_path,
                )
                for key, attempt_id, outcome in results:
                    attempt = attempts.get(key, {})
                    if attempt.get("attempt_id") != attempt_id or attempt["status"] != "RESERVED":
                        raise ValueError("durable Run State reservation changed during dispatch")
                    _finish_attempt(state, attempt, outcome, packet, packet_path=packet_path)
                _save_advance_state(state_path, source, section, state, packet_path)


def _batch_progress(routing, state, evaluated, packet_path):
    from governance_tools.review_evidence import recovery_hold

    if evaluated["review"]["status"] == "HOLD" or recovery_hold(state):
        return "HOLD", False
    routes = routing["routes"]
    # Manual status packets may omit write_paths. Reading them grants no write authority.
    dependencies = _dependencies([{"write_paths": [], **route} for route in routes])
    validate_test_repair_sources(routes, dependencies)
    attempts = state.get("advance", {}).get("attempts", [])
    by_route = {_route_key(attempt): attempt for attempt in attempts}
    if len(by_route) != len(attempts):
        raise ValueError("Run State advance ledger has duplicate route attempts")
    held = _review_attempt_holds(routing, state, by_route, evaluated, packet_path)
    if held:
        return "HOLD", False
    if any(key not in dependencies or attempt["status"] not in (ADVANCE_RESULTS | {"RESERVED"})
           for key, attempt in by_route.items()):
        raise ValueError("unrecognized Run State advance attempt")

    observed = {_route_key(dispatch) for dispatch in evaluated["dispatches"]}
    statuses = []
    if len(routes) != len(evaluated["routes"]):
        raise ValueError("route selections do not match the approved route count")
    for route, selection in zip(routes, evaluated["routes"]):
        key = _route_key(route)
        status, _ = _route_status(key, dependencies[key], by_route, observed, route, routing, selection, held)
        # A read-only dashboard cannot reserve or preflight newly staged
        # material. Keep the original HOLD visible until review actually runs.
        statuses.append("HOLD" if "resume_from" in route and status == "READY" else status)

    # Keep the failed test and the bypassed first review in history. Only a
    # fully accepted, receipt-backed correction resolves this work item.
    if evaluated["review"].get("decision") == "ACCEPT_FOR_COMMIT":
        for index, route in enumerate(routes):
            if "resume_from" not in route or statuses[index] != "COMPLETED":
                continue
            if not all(phase in {"COMPLETED", "SKIPPED"} or route["resume_from"] == {
                    "stage": row["stage"], "role": row["role"]}
                    or row.get("repair_for") == route["resume_from"]
                    for row, phase in zip(routes, statuses)):
                continue
            from governance_tools.orchestrator_delivery import verify_evidence_review

            binding = state["advance"]["authority"]
            if verify_evidence_review(packet_path, Path(binding["controller"]), evaluated["task_id"],
                                      binding["head"], route, by_route, evaluated, state=state):
                return "COMPLETED", True
        for route in routes:
            if route.get("operation") != "implement_patch" or not route.get("repair_on_test_failure"):
                continue
            trigger = repair_trigger(routing, route, by_route)
            if trigger and trigger[0] == "product_test_failure":
                from governance_tools.orchestrator_delivery import _verify_test_repair

                _verify_test_repair(packet_path, routing, state, evaluated, route, trigger[1])
                return "COMPLETED", True

    reserved = sum(attempt["status"] == "RESERVED" for attempt in attempts)
    if "READY" in statuses and reserved < ADVANCE_PARALLELISM:
        return "READY", False
    if "FAILED" in statuses:
        return "FAILED", reserved == 0
    if "HOLD" in statuses or "BLOCKED" in statuses:
        return "HOLD", False
    if reserved:
        return "RUNNING", False
    if all(status in {"COMPLETED", "SKIPPED"} for status in statuses):
        return "COMPLETED", True
    return "WAITING", False


def verified_review_completion(packet_path, routing, state, evaluated, *, snapshot=None):
    """Return a controller receipt only for a settled, tested Delivery acceptance."""
    from governance_tools.orchestrator_delivery import _bound_receipt, _frozen_test_receipt, _receipt_path
    from governance_tools.review_evidence import review_acceptance_hold

    review = evaluated["review"]
    if (review.get("decision") != "ACCEPT_FOR_COMMIT" or not review.get("candidate_for_commit")
            or not re.fullmatch(r"[a-f0-9]{64}", review.get("target", ""))):
        raise ValueError("independent ACCEPT_FOR_COMMIT receipt required")
    ledger = state["advance"]
    authority = ledger["authority"]
    root = Path(authority["controller"])
    if root / "memory" != _controller_memory(packet_path):
        raise ValueError("acceptance is outside its controller memory")
    attempts = {_route_key(item): item for item in ledger["attempts"]}
    accepted, = (item for item in attempts.values() if item["attempt_id"] == review["dispatch_id"])
    route, = (route for route in routing["routes"] if _route_key(route) == _route_key(accepted))
    if route.get("operation") != "review_candidate" or _batch_progress(
            routing, state, evaluated, packet_path) != ("COMPLETED", True):
        raise ValueError("Delivery has unresolved routes or HOLDs")
    receipt = _bound_receipt(packet_path, evaluated["task_id"], accepted, "review_candidate")
    frozen_snapshot = (review["target"], receipt["scoped_files_sha256"])
    if snapshot is not None and snapshot != frozen_snapshot:
        raise ValueError("Delivery worktree differs from the accepted candidate and tests")
    test, _, test_receipt = _frozen_test_receipt(
        packet_path, evaluated["task_id"], route, attempts, frozen_snapshot, authority["test_files"],
    )
    if test["evidence_ref"] != _receipt_path(packet_path, test["attempt_id"]).relative_to(root).as_posix():
        raise ValueError("frozen test receipt differs from the controller reference")
    if reason := review_acceptance_hold(state, test_receipt, test_receipt["checks"]):
        raise ValueError(f"frozen test receipt contradicts a hold: {reason}")
    return accepted["evidence_ref"]


def evaluate_many(paths, *, expected_ids=None):
    """Evaluate packet statuses without changing their linked Run States."""
    packets = []
    summary = {"total": 0, "by_status": {}, "next": [], "terminal": [], "errors": []}
    observations = {}
    for path in paths:
        path_text = str(path)
        summary["total"] += 1
        try:
            packet_path = Path(path).absolute()
            task_id, routing = _packet(packet_path.read_text(encoding="utf-8"))
            if expected_ids is not None and task_id not in expected_ids[path_text]:
                raise ValueError(f"packet identifies {task_id}")
            state = _read_run_state(packet_path, routing)
            result = evaluate(task_id, routing, state, packet_path=packet_path)
            status, terminal = _batch_progress(routing, state, result, packet_path)
            row = {**result, "task_packet": path_text, "status": status}
            packets.append(row)
            observations.setdefault(task_id, []).append((row, packet_path, routing, state, terminal))
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            packets.append({"task_packet": path_text, "error": str(error)})
            summary["errors"].append(path_text)

    def accepted(task, ancestry):
        matches = observations.get(task, ())
        if task in ancestry or len(matches) != 1:
            return False
        row, path, routing, state, _ = matches[0]
        try:
            if not verified_review_completion(path, routing, state, row):
                return False
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            return False
        return not blocked_dependency(task, routing, ancestry)

    def blocked_dependency(task, routing, ancestry):
        for parent in routing.get("depends_on_reviewed", ()):
            if not accepted(parent, ancestry | {task}):
                return f"reviewed prerequisite {parent} lacks verified acceptance"
        merged = _merged_dependency(routing)
        if merged is not None and not merged["satisfied"]:
            return merged["reason"]
        return None

    for group in observations.values():
        for row, _, routing, _, terminal in group:
            reason = blocked_dependency(row["task_id"], routing, set())
            if reason:
                row.update(status="HOLD", dependency_reason=reason)
                terminal = False
            status = row["status"]
            counts = summary["by_status"]
            counts[status] = counts.get(status, 0) + 1
            if status == "READY":
                summary["next"].append(row["task_id"])
            if terminal:
                summary["terminal"].append(row["task_id"])
    return {"packets": packets, "summary": summary}


def unit_inventory(values):
    """Parse the controller's existing ID[=PATH] inventory."""
    expected = {}
    for value in values:
        task_id, sep, path = value.partition("=")
        if not _nonempty(task_id) or task_id in expected or (sep and not _nonempty(path)):
            raise ValueError("use a unique ID or ID=PATH for each --unit")
        expected[task_id] = path or None
    return expected


def inspect_inventory(expected):
    """Report each approved ID once, without inferring scope from packet paths."""
    paths = {}
    for task, path in expected.items():
        if path is not None:
            paths.setdefault(str(path), set()).add(task)
    batch = evaluate_many(paths, expected_ids=paths)
    packets = {row["task_packet"]: row for row in batch["packets"]}
    for task_id, path in expected.items():
        if path is None:
            yield task_id, "UNKNOWN", "no packet assigned"
            continue
        row = packets[str(path)]
        if "error" in row:
            yield task_id, "UNKNOWN", row["error"]
        elif row["task_id"] != task_id:
            yield task_id, "UNKNOWN", f"packet identifies {row['task_id']}"
        else:
            reason = row.get("dependency_reason") or (
                row["review"]["reason"] if row["review"]["status"] == "HOLD" else "")
            yield task_id, row["status"], reason


def _handoff_identity(document):
    section = _section_match(document, "identity")[1]
    fields = re.findall(r"^- (worktree|branch|base_commit):[ \t]*(.+?)[ \t]*\r?$", section, re.MULTILINE)
    if len(fields) != 3 or len(identity := dict(fields)) != 3:
        raise ValueError("missing or duplicate worktree, branch or base in identity")
    worktree = identity["worktree"]
    identity["worktree"] = json.loads(worktree) if worktree.startswith('"') else worktree
    if not Path(identity["worktree"]).is_absolute() or not TARGET.fullmatch(identity["base_commit"]):
        raise ValueError("identity requires an absolute worktree and an exact base commit")
    return identity


def _handoff_git(row):
    from governance_tools.orchestrator_native_work import _read_only_git

    def identity(repo):
        result = _read_only_git(repo, "rev-parse", "--path-format=absolute", "--show-toplevel",
                                "HEAD^{commit}", "--abbrev-ref", "HEAD", "--git-common-dir")
        result.check_returncode()
        root, head, branch, common = result.stdout.decode("utf-8").splitlines()
        if Path(root).resolve() != repo:
            raise ValueError("recorded worktree must be an exact Git root with a committed HEAD")
        return head, branch, common

    packet, worktree = row["packet"], Path(row["worktree"])
    if not worktree.exists():
        return row.update(worktree_exists=False, git_reason="recorded worktree is missing")
    head, branch, common = identity(worktree)
    row.update(worktree_exists=True, head=head, branch=branch)
    controller_head, controller_branch, controller_common = (head, branch, common) if (
        controller := Path(packet["worktree"])) == worktree else identity(controller)
    if common != controller_common:
        raise ValueError("current checkout is unrelated to the Packet controller")
    row.update(controller_head=controller_head, controller_branch=controller_branch)
    base = packet["base_commit"]
    row["git_drift"] = (head, controller_head, controller_branch) != (base, base, packet["branch"])
    row["git_reason"] = f"HEAD or branch differs from the Packet, controller {controller_branch} @ {controller_head}" if row["git_drift"] else ""
    ancestry = _read_only_git(worktree, "merge-base", base, head)
    if ancestry.returncode not in {0, 1}:
        raise ValueError("Git could not determine ancestry from the Packet base")
    row["head_descends_from_base"] = ancestry.stdout.strip() == base.encode("ascii")


_HANDOFF_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError)


def _handoff_receipt(receipt, item, route, row, sessions, pairs):
    bound, settled = "receipt_sha256" in item, item["status"] in {"COMPLETED", "FAILED"}
    try:
        info = receipt.lstat()
    except FileNotFoundError:
        item["receipt"]["state"] = "absent"
        if settled or bound:
            raise ValueError("receipt is missing for the recorded outcome") from None
        return {}
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or receipt.resolve(strict=True) != receipt:
        raise ValueError("receipt is redirected or linked")
    digest = hashlib.sha256(raw := receipt.read_bytes()).hexdigest()
    if bound and digest != item["receipt_sha256"]:
        raise ValueError("receipt bytes differ from Run State")
    data = json.loads(raw, object_pairs_hook=pairs)
    expected = {**item, "task_id": row["task_id"]}
    if mismatches := [field for field in ("task_id", "attempt_id", "stage", "role") if data.get(field) != expected[field]]:
        raise ValueError(f"receipt has a different {', '.join(mismatches)}")
    legacy = "operation" not in data and ("preflight" in data or "dispatch" in data)
    if legacy:
        preflight = (data.get("preflight") or {}).get("status")
        host = (data.get("codex_sandbox_preflight") or {}).get("status")
        if (preflight in {"FAILED", "HOLD"} or (route["tier"] == "T1" and host in {"FAILED", "HOLD"})
                or (preflight == "COMPLETED" and route["tier"] == "T1" and item["status"] == "HOLD"
                    and all(data.get(key, False) is None for key in ("codex_sandbox_preflight", "dispatch")))):
            outcome = "HOLD"
        elif preflight == "COMPLETED" and route["tier"] == "T0":
            outcome = "COMPLETED"
        else:
            outcome = (data.get("dispatch") or {}).get("status") if preflight == host == "COMPLETED" and route["tier"] == "T1" else None
    else:
        if data.get("operation") != route.get("operation"):
            raise ValueError("receipt has a different operation")
        outcome = data["status"]
    if Path(data["worktree"] if legacy else data.get("worktree", row["worktree"])) != Path(row["worktree"]):
        raise ValueError("receipt belongs to another worktree")
    if data.get("base_commit", data.get("expected_head", row["base_commit"])) != row["base_commit"]:
        raise ValueError("receipt belongs to another base")
    session = data.get("native", {}).get("session_id")
    if session != sessions.get(item["attempt_id"], session) or (
            item["attempt_id"] not in sessions and session is not None and session in sessions.values()):
        raise ValueError("receipt belongs to another session")
    ref = receipt.relative_to(row["packet"]["worktree"]).as_posix()
    if (recorded_ref := item.get("evidence_ref", ref)) != ref:
        raise ValueError(f"recorded receipt reference {recorded_ref!r} differs from current path {ref!r}")
    item["receipt"].update(state="present", sha256=digest, outcome=outcome or UNKNOWN)
    if outcome not in ADVANCE_RESULTS or settled and (outcome != item["status"] or not legacy and not bound):
        raise ValueError(f"{'legacy preflight or dispatch' if legacy else 'receipt'} outcome is missing or differs from the Run State")
    return data


def _handoff_row(row, path):
    from governance_tools.mission_grant import packet_section, parse_reference
    from governance_tools.orchestrator_packet import _unique_keys
    from governance_tools.review_evidence import read_controller_file

    document = (raw := (path := Path(path).absolute()).read_bytes()).decode("utf-8")
    json.loads(_json_block_match(_section_match(document, "routing")[1])[1], object_pairs_hook=_unique_keys)
    task, packet = _packet(document)
    identity = _handoff_identity(document)
    controller = Path(identity["worktree"])
    row.update(packet=identity, packet_sha256=hashlib.sha256(raw).hexdigest(), depends_on_merged=packet.get("depends_on_merged"),
               base_commit=identity["base_commit"], worktree=str(controller))
    state_path = path.parent.joinpath(*_relative_parts(packet["run_state"]))
    if state_path == path or state_path.resolve(strict=True) != state_path or state_path.stat().st_nlink != 1:
        raise ValueError("invalid linked Run State path")
    state_document = (source := read_controller_file(state_path, _controller_memory(path))).decode("utf-8")
    state = json.loads(_json_block_match(_section_match(state_document, "routing observations")[1])[1], object_pairs_hook=_unique_keys)
    recorded = (ledger := state.get("advance", {})).get("attempts", [])
    if not isinstance(recorded, list):
        raise ValueError("Run State attempts must be a list")
    attempts = row["attempts"] = [dict(item) if isinstance(item, dict) else {"record": item} for item in recorded]
    row.update(invocation=state.get("main", UNKNOWN),
               packet_matches_ledger=ledger.get("packet_sha256") == row["packet_sha256"] if ledger else UNKNOWN)
    authority = ledger.get("authority") or {}
    worktree = Path(authority.get("worktree", controller))
    if (not path.is_relative_to(controller) or Path(authority.get("controller", worktree)) != controller
            or not worktree.is_absolute() or ".." in worktree.parts
            or recorded and (authority.get("head") != identity["base_commit"] or "worktree" not in authority)
            or re.search(r"^## identity\s*$", state_document, re.MULTILINE) and _handoff_identity(state_document) != identity):
        raise ValueError("Packet, Run State or dispatch authority names another worktree or base/branch identity")
    row.update(worktree=str(worktree), roles=sorted({route["role"] for route in packet["routes"]}))
    row["mission"] = parse_reference(section) if (section := packet_section(document)) else UNKNOWN
    routes = {_route_key(route): route for route in packet["routes"]}
    dependencies = _dependencies([{"write_paths": [], **route} for route in packet["routes"]])
    conflicts, evaluated = [], {"review": {}}
    try:
        verified, _, state, evaluated, _ = _advance_state(
            state_path, task, packet, row["packet_sha256"], dependencies, ledger.get("authority"), packet_path=path)
    except _HANDOFF_ERRORS as error:
        conflicts.append(str(error))
    decision = (review := evaluated["review"]).get("decision")
    dispatches = {item["dispatch_id"]: item for item in state.get("dispatches", [])
                  if isinstance(item, dict) and isinstance(item.get("dispatch_id"), str)}
    if dispatches.keys() - {item.get("attempt_id") for item in attempts if isinstance(item.get("attempt_id"), str)}:
        conflicts.append("Run State has dispatch observations without bound attempts")
    sessions = {None: state["main"]["thread_id"], **{key: item.get("thread_id") for key, item in dispatches.items()}}
    pending, passed, frozen = [], {}, None
    fields = {"stage", "role", "attempt_id", "status", "reserved_at"}
    for item in attempts:
        attempt_id, ref = item.get("attempt_id", UNKNOWN), item.get("evidence_ref")
        name = f"dispatch-{attempt_id}.json" if isinstance(attempt_id, str) and re.fullmatch(r"[a-f0-9]{32}", attempt_id) else UNKNOWN
        item["receipt"] = {"path": name, "state": UNKNOWN}
        try:
            required = fields if item.get("status") == "RESERVED" else fields | {"finished_at"}
            if missing := sorted(required - item.keys()):
                raise ValueError(f"Run State {state_path.name} attempt {attempt_id} missing {', '.join(missing)}")
            if name == UNKNOWN:
                raise ValueError("invalid Run State attempt identifier")
            key, receipt = _route_key(item), path.with_name(name)
            reserved = _timestamp(item["reserved_at"])
            finished = _timestamp(item["finished_at"]) if "finished_at" in item else None
            cutoff = _timestamp(state["as_of"])
            if (item["status"] == "RESERVED") != (finished is None) or not (
                    _timestamp(state["main"]["started_at"]) <= reserved <= (finished or reserved) <= cutoff):
                raise ValueError("Run State has inconsistent reservation or settlement timestamps")
            native = dispatches.get(attempt_id)
            if native and (native.get("synthetic") or not finished or _route_key(native) != key
                    or not _dispatch_snapshot(native, state["main"], cutoff)[1]
                    or not reserved <= _timestamp(native["started_at"]) <= _timestamp(native["result"]["observed_at"]) <= finished):
                raise ValueError("synthetic or conflicting carrier observation")
            data = _handoff_receipt(receipt, item, routes[key], row, sessions, _unique_keys)
            if not finished:
                item.update(finished_at=UNKNOWN,
                            dependents_blocked=[stage for stage, _ in _downstream(packet["routes"], key)])
                pending.append(item)
            target = data.get("candidate_sha256")
            if "review_candidate" in item and (not target or item["review_candidate"] != {"target": target, "evidence_refs": [ref]}):
                raise ValueError("frozen patch candidate differs from its test receipt")
            if target is not None:
                if routes[key].get("operation") != "test_candidate" or not SHA256.fullmatch(target):
                    raise ValueError("test receipt has an invalid patch candidate digest")
                row["candidate"] = {"kind": "uncommitted patch", "sha256": target, "evidence_ref": ref or receipt.name}
                checks = data.get("checks") or {}
                runs = checks.get("attempts") or []
                if ("review_candidate" in item and item["status"] == "COMPLETED" and checks.get("status") == "COMPLETED"
                        and checks.get("executed") is True and len(runs) == 1 and runs[0].get("accepted") is True
                        and runs[0].get("rc") == 0 and runs[0].get("dispatch_uncertain", False) is False):
                    passed[key] = row["candidate"]
            if ref and review.get("evidence_ref") == ref + "#/native/review":
                verdict, native_result = data["native"]["review"], native["result"]
                if (any(verdict[field] != native_result[field] for field in ("target", "verdict", "inspected_evidence_refs"))
                        or item.get("review_decision") != decision):
                    raise ValueError("review receipt differs from the recorded non-author review")
                frozen = routes[key].get("freeze_from") or packet.get("review", {}).get("freeze_from")
                row["review"] = review
        except _HANDOFF_ERRORS as error:
            read = item["receipt"]
            read.update(state="absent" if read["state"] == "absent" else UNKNOWN, reason=str(error))
            conflicts.append(f"{name}: {error}")
    if conflicts:
        raise ValueError(" | ".join(conflicts))
    if decision == "ACCEPT_FOR_COMMIT":
        candidate = passed.get(_route_key(frozen)) if frozen else None
        if not candidate or candidate["sha256"] != review["target"]:
            raise ValueError("recorded review lacks a passed, executed test for its frozen candidate")
        row["candidate"] = candidate
    elif decision and ("review" not in row or row["candidate"] == UNKNOWN or row["candidate"]["sha256"] != review["target"]):
        raise ValueError("recorded non-author review lacks a matching receipt or frozen patch")
    elif not decision and any("review_decision" in item for item in attempts):
        raise ValueError("recorded verdict lacks a qualifying non-author review")
    batch, _ = _batch_progress(packet, state, evaluated, path)
    if (task != row["task_id"] or verified != source or path.read_bytes() != raw
            or read_controller_file(state_path, _controller_memory(path)) != source):
        raise ValueError("Task Packet identifies another task or the Packet or Run State changed during handover read")
    reasons = [item["reason"] for item in (attempts or evaluated["routes"]) if item.get("reason")]
    if pending:
        receipt_state = "present" if all(item["receipt"]["state"] == "present" for item in pending) else "absent"
        detail = "finished, result not yet recorded" if receipt_state == "present" else "liveness UNKNOWN"
        row["reason"] = " | ".join([detail, *(f"{item['stage']} receipt {item['receipt']['state']}" for item in pending), *reasons])
        return f"reserved with receipt {receipt_state}", "reconcile existing reservations", "confirm no live advance before recovery"
    row["reason"] = " | ".join(reasons)
    if any(item["status"] == "HOLD" for item in attempts):
        return "held", "resolve recorded hold", "owner decision or reconcile"
    repair = decision == "CHANGES_REQUESTED" or any(item.get("failure_kind") for item in attempts)
    if decision == "ACCEPT_FOR_COMMIT" and batch == "COMPLETED":
        return "accepted by a non-author review", "consider accepting a Git checkpoint", "separate Git evidence and owner decision"
    status = "needs repair" if repair else "settled" if attempts else "not started"
    if batch == "READY":
        action = f"confirm merge of {prerequisite}" if (prerequisite := row["depends_on_merged"]) else (
            "consider the declared repair route" if repair else "consider next route")
        return status, action, "fresh WIP observation and applicable grant"
    action = ("resolve recorded prerequisites", "owner decision or reconcile") if repair or not attempts else (
        "read recorded outcomes", "owner decision for further work")
    return status, *action


def handoff_inventory(expected):
    for task_id, path in expected.items():
        row = dict.fromkeys(("roles worktree branch base_commit head mission invocation candidate accepted_git_checkpoint "
                             "liveness worktree_exists head_descends_from_base git_drift controller_head controller_branch").split(), UNKNOWN)
        row.update(task_id=task_id, task_packet=path, attempts=[], reason="",
                   do_not_repeat="recorded attempts", git_reason="recorded Git identity unavailable")
        try:
            status, action, needs = _handoff_row(row, path)
        except _HANDOFF_ERRORS as error:
            row["reason"] = str(error) if path is not None else "no Task Packet assigned"
            status, action, needs = UNKNOWN, "resolve missing or conflicting evidence", "reconcile or owner decision"
        if "packet" in row:
            try:
                _handoff_git(row)
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                row["git_reason"] = str(error)
        if row["git_drift"] is not False or status == UNKNOWN:
            row["do_not_repeat"] += " or start a route from this Packet"
            if status == "accepted by a non-author review" and row["head"] != UNKNOWN:
                action, needs = "compare the present commit with the accepted candidate", "separate Git evidence"
            elif status in {"not started", "settled", "needs repair", "accepted by a non-author review"}:
                action, needs = "resolve current Git state", "fresh Packet and authorization before any new start"
        yield dict(row, state=status, next_action=action, requires=needs)


def _handoff_output(rows, plain):
    notice = "This view grants no authority."
    if not plain:
        return print(json.dumps({"notice": notice, "tasks": rows}, indent=2))
    print(notice)
    encoding = sys.stdout.encoding or "utf-8"
    for row in rows:
        reason = f" | {row['reason']}" if row["reason"] else ""
        line = (f"{row['task_id']} | recorded: {row['state']} ({len(row['attempts'])} attempts){reason}"
                f" | Git: {row['branch']} @ {row['head']} ({row['git_reason'] or 'matches recorded base and controller branch'})"
                f" | next: {row['next_action']} ({row['requires']}) | do not repeat: {row['do_not_repeat']}")
        print(" ".join(line.splitlines()).encode(encoding, "backslashreplace").decode(encoding))

def _read_native_events(path, approved_digest, provenance):
    if path is None:
        if approved_digest is not None or provenance is not None:
            raise ValueError("approved capture provenance requires native events")
        return [], None
    payload = path.read_bytes()
    if approved_digest is None and provenance is None:
        return json.loads(payload), None
    if not _nonempty(provenance) or not re.fullmatch(r"[a-f0-9]{64}", approved_digest or ""):
        raise ValueError("provide the independently approved capture SHA-256 and original provenance together")
    if hashlib.sha256(payload).hexdigest() != approved_digest:
        raise ValueError("native capture differs from the independently approved bytes")
    return json.loads(payload), provenance


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--task-packet", action="append")
    source.add_argument("--unit", action="append", metavar="ID[=PATH]",
                        help="Compare each expected task with its packet, or give just its ID if absent")
    parser.add_argument("--native-events", type=Path, help="Optional, separately collected native event candidates")
    parser.add_argument("--approved-native-sha256", help="Exact digest checked by the controller")
    parser.add_argument("--approved-native-provenance", help="Original native capture independently checked by the controller")
    parser.add_argument("--reconcile", action="store_true")
    parser.add_argument("--handoff", action="store_true", help="Read a controller handover from the supplied units")
    parser.add_argument("--text", action="store_true", help="Show a short handover summary")
    args = parser.parse_args(argv)
    if args.handoff and (not args.unit or args.reconcile) or args.text and not args.handoff:
        parser.error("--handoff requires --unit without --reconcile; --text requires --handoff")
    if args.reconcile:
        if args.unit or len(args.task_packet) != 1 or any(value is not None for value in (
                args.native_events, args.approved_native_sha256, args.approved_native_provenance)):
            parser.error("--reconcile requires one task packet and no native event options")
        try:
            report = reconcile_report(args.task_packet[0])
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as error:
            parser.exit(2, f"orchestrator status: {type(error).__name__}: {error}\n")
        print(json.dumps(report, indent=2))
        return 0
    if args.unit or len(args.task_packet) > 1:
        if any(value is not None for value in (
                args.native_events, args.approved_native_sha256, args.approved_native_provenance)):
            parser.error("native event options require a single task packet")
        if args.unit:
            try:
                expected = unit_inventory(args.unit)
            except ValueError as exc:
                parser.error(str(exc))
            if args.handoff:
                rows = list(handoff_inventory(expected))
                _handoff_output(rows, args.text)
                return 2 if any(row["state"] == UNKNOWN for row in rows) else 0
            rows = list(inspect_inventory(expected))
            print(json.dumps(rows, separators=(",", ":")))
            return 2 if any(status == "UNKNOWN" for _, status, _ in rows) else 0
        status = evaluate_many(args.task_packet)
        print(json.dumps(status, indent=2))
        return 2 if status["summary"]["errors"] else 0
    packet_path = Path(args.task_packet[0]).absolute()
    try:
        task_id, routing = _packet(packet_path.read_text(encoding="utf-8"))
        state = _read_run_state(packet_path, routing)
        report, provenance = _read_native_events(
            args.native_events, args.approved_native_sha256, args.approved_native_provenance,
        )
        status = evaluate(task_id, routing, state, report, provenance is not None, packet_path=packet_path)
        if provenance is not None:
            status["controller_approved_native_provenance"] = provenance
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        parser.exit(2, f"orchestrator status: {error}\n")
    print(json.dumps(status, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
