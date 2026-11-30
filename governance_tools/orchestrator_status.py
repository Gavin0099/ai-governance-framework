"""Evaluate the existing Orchestrator Task Packet and linked Run State."""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

from governance_tools.orchestrator_native import native_observation


UNKNOWN = "UNKNOWN"
TIERS = ("T0", "T1", "T2", "T3")
RETRY_LIMIT = 2
TARGET = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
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


def evaluate(task_id, packet, state, report=(), approved=False):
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
    declarations = {(route["stage"], route["role"]) for route in routes}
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
    if acknowledged:
        last_ack = max(item[0] for item in acknowledged)
        latest = [item for item in acknowledged if item[0] == last_ack]
    if len(latest) > 1:
        review["reason"] = "review acknowledgement order is ambiguous"
    if len(latest) == 1:
        _, dispatch, received = latest[0]
        result = dispatch.get("result", {})
        inspected = result.get("inspected_evidence_refs", [])
        exact = (
            received and target and dispatch.get("target") == result.get("target") == target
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
                "candidate_for_commit": decision == "ACCEPT_FOR_COMMIT",
                "target": target, "evidence_ref": result["evidence_ref"],
            }
            if decision == "BLOCKED":
                reason = result.get("reason")
                review["reason"] = reason.strip() if _nonempty(reason) else "Reviewer reported a blocker."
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


def _section(path, heading):
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^## {heading}\s*\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        raise ValueError(f"{path} lacks ## {heading}")
    return match.group(1)


def _json_block(section):
    blocks = re.findall(r"^\x60\x60\x60json\s*\n(.*?)^\x60\x60\x60\s*$", section, re.MULTILINE | re.DOTALL)
    if len(blocks) != 1:
        raise ValueError("expected one JSON block")
    return json.loads(blocks[0])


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
    parser.add_argument("--task-packet", required=True, type=Path)
    parser.add_argument("--native-events", type=Path, help="Optional, separately collected native event candidates")
    parser.add_argument("--approved-native-sha256", help="Exact digest checked by the controller")
    parser.add_argument("--approved-native-provenance", help="Original native capture independently checked by the controller")
    args = parser.parse_args(argv)
    try:
        identity = _section(args.task_packet, "identity")
        task_id = re.search(r"^- task_id:[ \t]*(\S+)[ \t]*$", identity, re.MULTILINE)
        if not task_id:
            raise ValueError("Task Packet identity must specify task_id")
        routing = _json_block(_section(args.task_packet, "routing"))
        run_state = args.task_packet.parent / routing["run_state"]
        state = _json_block(_section(run_state, "routing observations"))
        report, provenance = _read_native_events(
            args.native_events, args.approved_native_sha256, args.approved_native_provenance,
        )
        status = evaluate(task_id.group(1), routing, state, report, provenance is not None)
        if provenance is not None:
            status["controller_approved_native_provenance"] = provenance
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        parser.exit(2, f"orchestrator status: {error}\n")
    print(json.dumps(status, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
