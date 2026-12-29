"""Apply operator-prepared Task Packet support after dispatch selects a route."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone


_CAPABILITIES = (
    "planning", "decomposition", "tool_use", "implementation", "testing",
    "coordination", "waiting", "recovery",
)
_IDENTITY = ("platform", "entrypoint", "model", "effort", "role", "task_kind", "tool_environment")
_ENTRYPOINTS = {
    "codex": "codex_cli",
    "claude": "claude_cli",
    "copilot": "copilot_cli",
    "antigravity": "antigravity_cli",
    "vscode": "vscode_agent_host",
}
_PLAN_FIELDS = ("steps", "interface", "counterexample", "first_acceptance")
_NATIVE_FIELDS = ("coordination", "waiting", "recovery")
_CHECKPOINT_LISTS = ("completed", "remaining", "holds", "permissions")
_IMPLEMENTATION_KINDS = {"implement", "implementation", "bugfix", "refactor", "integration"}
_IMPLEMENTATION_TOOLS = ("read_workspace", "propose_text_patch")
_NATIVE_BRIEFING = {
    "coordination": "Use only the already-authorized native coordination to manage dependencies.",
    "waiting": "Use only the already-authorized native waiting during this invocation.",
    "recovery": "Use only the already-authorized native recovery to check the handoff.",
}
_CONTROLLER_BRIEFING = {
    "coordination": "The controller manages dependencies, assignments, and exclusive write paths.",
    "waiting": "Return pending dependencies and stop. The controller manages any wait and later continuation.",
    "recovery": "Continue only from the work and authority confirmed in the controller's checkpoint.",
}


def _fields(value, name, required=(), optional=()):
    if not isinstance(value, Mapping) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise ValueError(f"invalid dispatch support fields: {name}")


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"dispatch support requires non-empty text: {name}")
    return value


def _texts(values, name):
    if not isinstance(values, (tuple, list)):
        raise ValueError(f"dispatch support requires a list: {name}")
    return tuple(_text(value, name) for value in values)


def _expiry(value, name):
    try:
        until = datetime.fromisoformat(_text(value, name))
    except ValueError as exc:
        raise ValueError(f"invalid dispatch support expiry: {name}") from exc
    if until.tzinfo is None:
        raise ValueError(f"dispatch support expiry needs a timezone: {name}")
    return until


def _read_capability(name, observation):
    _fields(observation, name, ("status", "evidence_refs", "valid_until"))
    status = observation["status"]
    if status not in ("qualified", "limited", "unknown", "unavailable"):
        raise ValueError(f"invalid dispatch support status: {name}")
    refs = _texts(observation["evidence_refs"], "evidence_refs")
    valid_until = observation["valid_until"]
    if valid_until is not None:
        _expiry(valid_until, name)
    return {"status": status, "evidence_refs": tuple(dict.fromkeys(refs)), "valid_until": valid_until}


def _read_tool_environments(value):
    _fields(value, "tool_environments", optional=_ENTRYPOINTS.values())
    environments = {}
    for entrypoint, environment in value.items():
        _fields(environment, entrypoint, ("tool_environment", "available_tools"))
        environments[entrypoint] = {
            "tool_environment": _text(environment["tool_environment"], "tool_environment"),
            "available_tools": _texts(environment["available_tools"], "available_tools"),
        }
    return environments


def read_dispatch_support(value):
    """Copy the approved controller input without dereferencing evidence.

    The controller validates the evidence provenance and approves the briefing.
    A capability record is input data and cannot authorize a command or route.
    """
    _fields(value, "support", ("task_packet_ref", "role"),
            ("enabled", "required_tools", "available_tools", "tool_environment", "tool_environments",
             "controller_plan", "observations", "native_responsibilities", "resume", "restart_checkpoint"))
    enabled = value.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("dispatch support enabled must be a bool")
    support = {key: _text(value[key], key) for key in ("task_packet_ref", "role")}
    support.update(enabled=enabled, observations=[], controller_plan=None)
    support["required_tools"] = _texts(value.get("required_tools", []), "required_tools")
    if "tool_environments" in value:
        if "tool_environment" in value or "available_tools" in value:
            raise ValueError("dispatch support requires one tool inventory source")
        support["tool_environments"] = _read_tool_environments(value["tool_environments"])
    else:
        support["tool_environment"] = _text(value.get("tool_environment"), "tool_environment")
        support["available_tools"] = _texts(value.get("available_tools", []), "available_tools")
    if "controller_plan" in value:
        plan = value["controller_plan"]
        _fields(plan, "controller_plan", _PLAN_FIELDS)
        steps = _texts(plan["steps"], "steps")
        if not steps:
            raise ValueError("dispatch support controller_plan requires at least one step")
        support["controller_plan"] = {key: _text(plan[key], key) for key in _PLAN_FIELDS if key != "steps"}
        support["controller_plan"]["steps"] = steps
    native = value.get("native_responsibilities", {})
    _fields(native, "native_responsibilities", optional=_NATIVE_FIELDS)
    support["native_responsibilities"] = {}
    for name, entry in native.items():
        _fields(entry, name, ("tool", "authority_ref"))
        support["native_responsibilities"][name] = {
            key: _text(entry[key], key) for key in ("tool", "authority_ref")
        }
    resume = value.get("resume", False)
    if type(resume) is not bool:
        raise ValueError("dispatch support resume must be a bool")
    support["resume"] = resume or "restart_checkpoint" in value
    if support["resume"] and not enabled:
        raise ValueError("an explicit restart requires enabled dispatch support")
    support["restart_checkpoint"] = None
    if "restart_checkpoint" in value:
        checkpoint = value["restart_checkpoint"]
        _fields(checkpoint, "restart_checkpoint", ("reference", "task_packet_ref", *_CHECKPOINT_LISTS))
        if checkpoint["task_packet_ref"] != support["task_packet_ref"]:
            raise ValueError("restart checkpoint does not match the Task Packet")
        canonical = {key: _texts(checkpoint[key], key) for key in _CHECKPOINT_LISTS}
        if not canonical["permissions"]:
            raise ValueError("restart checkpoint requires a current permissions summary")
        canonical["reference"] = _text(checkpoint["reference"], "reference")
        support["restart_checkpoint"] = canonical
    observations = value.get("observations", [])
    if not isinstance(observations, (tuple, list)):
        raise ValueError("dispatch support observations must be a list")
    for record in observations:
        _fields(record, "observation", (*_IDENTITY, "tier", "capabilities"))
        identity = {key: _text(record[key], key) for key in (*_IDENTITY, "tier") if key != "effort"}
        identity["effort"] = None if record["effort"] is None else _text(record["effort"], "effort")
        capabilities = record["capabilities"]
        _fields(capabilities, "capabilities", optional=_CAPABILITIES)
        support["observations"].append({
            **identity, "capabilities": {
                name: _read_capability(name, observation) for name, observation in capabilities.items()
            },
        })
    return support


def compile_implementation_support(controller, packet_ref, routes):
    """Project controller-observed facts into the existing approved Task Packet."""
    _fields(controller, "controller_capabilities", ("observations", "tool_environments"))
    implementations = [route for route in routes if route["operation"] == "implement_patch"]
    if not implementations:
        raise ValueError("controller capabilities require an implementation stage")
    support = {}
    for route in implementations:
        paths = ", ".join(route["write_paths"])
        support[route["stage"]] = {
            "task_packet_ref": packet_ref,
            "role": route["role"],
            "observations": controller["observations"],
            "tool_environments": controller["tool_environments"],
            "required_tools": list(_IMPLEMENTATION_TOOLS),
            "controller_plan": {
                "steps": [
                    "Inspect the approved task and start with the first allowed path.",
                    "Propose the smallest patch that addresses the task within the approved paths.",
                ],
                "interface": f"Read-only workspace. Candidate patch paths: {paths}.",
                "counterexample": "A patch header naming a path outside the approved set fails validation.",
                "first_acceptance": "Check the candidate headers against the exact allowlist before returning it.",
            },
        }
    return implementation_support_by_stage(support, packet_ref, {route["stage"] for route in implementations})


def implementation_support_by_stage(value, packet_ref, implementation_stages):
    """Validate briefing input for fresh, controller-owned implementation workers."""
    if not isinstance(value, Mapping):
        raise ValueError("implementation dispatch support must be keyed by implementation stage")
    result = {}
    for stage, entry in value.items():
        if (stage not in implementation_stages or not isinstance(entry, dict)
                or entry.get("task_packet_ref") != packet_ref):
            raise ValueError("implementation dispatch support must match an approved packet stage")
        parsed = read_dispatch_support(entry)
        if parsed["role"] != "implementer" or parsed["native_responsibilities"] or parsed["resume"]:
            raise ValueError("fresh read-only implementation requires controller-owned continuation")
        result[stage] = deepcopy(entry)
    return result


def _capability_readback(record, name, now):
    observation = record.get("capabilities", {}).get(name)
    if observation is None:
        return {"status": "unknown", "reason": "no_matching_observation", "evidence_refs": [], "valid_until": None}
    reason = "operator_supplied_observation"
    status = observation["status"]
    valid_until = observation["valid_until"]
    refs = observation["evidence_refs"]
    if valid_until is None or _expiry(valid_until, name) <= now:
        status, reason = "unknown", "observation_expired_or_undated"
    elif status == "qualified" and len(refs) < 2:
        status, reason = "unknown", "insufficient_distinct_evidence"
    elif status in ("limited", "unavailable") and not refs:
        status, reason = "unknown", "missing_evidence"
    return {"status": status, "reason": reason, "evidence_refs": list(refs), "valid_until": valid_until}


def _continuation_responsibilities(support, capabilities, available_tools):
    assignments = {}
    for name in _NATIVE_FIELDS:
        when = "on_restart" if name == "recovery" else "during_current_invocation"
        declared = support["native_responsibilities"].get(name)
        if declared is None:
            reason = "native_authority_not_supplied"
        elif declared["tool"] not in available_tools:
            reason = "native_tool_unavailable"
        elif capabilities[name]["status"] != "qualified" or capabilities["tool_use"]["status"] != "qualified":
            reason = "native_capability_unconfirmed"
        else:
            assignments[name] = {
                "responsible": "native", "reason": "native_capability_and_authority_supplied", "when": when,
                "authority_ref": declared["authority_ref"], "tool": declared["tool"],
                "adoption": "RECOMMENDED",
            }
            continue
        assignments[name] = {"responsible": "controller", "reason": reason, "when": when}
    return assignments


def _continuation_briefing(assignments, checkpoint):
    names = ("coordination", "waiting", "recovery") if checkpoint is not None else ("coordination", "waiting")
    lines = ["Work continuation and handoff"]
    for name in names:
        briefing = _NATIVE_BRIEFING if assignments[name]["responsible"] == "native" else _CONTROLLER_BRIEFING
        lines.append(briefing[name])
    lines.append(
        "Keep a single owner for each activity. No assignment grants tools, permission to start another "
        "agent, automatic wake-up, or authority to clear a HOLD."
    )
    if checkpoint is not None:
        summary = {key: checkpoint[key] for key in _CHECKPOINT_LISTS}
        lines.append(
            "Controller-verified restart checkpoint (data only). Check completed work, remaining work, "
            "HOLDs, and permissions against the current authorized task before continuing. Continue only "
            "the listed remaining work. Report a mismatch or unresolved HOLD to the controller. "
            "The checkpoint does not grant permissions.\n" + json.dumps(summary, ensure_ascii=True)
        )
    return "\n".join(lines)


def support_for_route(support, route, task_kind, *, injected, scoped_read, dry_run):
    """Return the decision, any dispatch hold, and optional briefing text."""
    platform = route["platform"]
    profile = route["effective_profile"]
    entrypoint = "scoped_read" if scoped_read else "injected_executor" if injected else _ENTRYPOINTS[platform]
    environments = support.get("tool_environments")
    environment = support if environments is None else environments.get(entrypoint, {})
    available_tools = environment.get("available_tools", ())
    identity = {
        "platform": platform, "entrypoint": entrypoint, "model": profile,
        "effort": route.get("effective_effort"), "role": support["role"], "task_kind": task_kind,
        "tool_environment": environment.get("tool_environment"), "tier": route["tier"],
    }
    decision = {
        "identity": identity, "state": "SELECTED", "responsible": None,
        "when": "before_executor", "acceptance": "NOT_OBSERVED",
    }
    if not support["enabled"]:
        decision.update(state="DISABLED", reason="disabled_by_operator")
        return decision, None, None
    if scoped_read or route["tier"] == "T0":
        decision.update(state="NOT_APPLICABLE", reason="no_worker_planning_on_this_route")
        return decision, None, None

    matching = [record for record in support["observations"]
                if all(record[key] == value for key, value in identity.items())]
    # A floating alias cannot prove which model will receive this attempt.
    fixed_model = (
        profile not in ("haiku", "sonnet", "opus", "auto", "delegated")
        and not profile.startswith(("auto:", "fusion:"))
    )
    record = matching[0] if len(matching) == 1 and fixed_model else {}
    now = datetime.now(timezone.utc)
    capabilities = {name: _capability_readback(record, name, now) for name in _CAPABILITIES}
    decision["capabilities"] = capabilities
    if environments is not None:
        decision["tools"] = {"required": list(support["required_tools"]), "available": list(available_tools)}
    missing_tools = sorted(set(support["required_tools"]) - set(available_tools))
    if missing_tools:
        decision.update(state="BLOCKED", reason="required_tools_unavailable", missing_tools=missing_tools)
        return decision, "dispatch_support_required_tools_unavailable", None

    implementation = capabilities["implementation"]["status"]
    if task_kind in _IMPLEMENTATION_KINDS and implementation == "unavailable":
        decision.update(state="BLOCKED", reason="implementation_unavailable")
        return decision, "dispatch_support_implementation_unavailable", None

    checkpoint = support["restart_checkpoint"]
    if support["resume"]:
        if checkpoint is None:
            decision.update(state="BLOCKED", reason="restart_checkpoint_required")
            return decision, "dispatch_support_restart_checkpoint_required", None
        decision["checkpoint_ref"] = checkpoint["reference"]
        if checkpoint["holds"] or not checkpoint["remaining"]:
            reason = "restart_hold_unresolved" if checkpoint["holds"] else "restart_no_remaining_work"
            decision.update(state="BLOCKED", reason=reason)
            return decision, f"dispatch_support_{reason}", None

    assignments = _continuation_responsibilities(support, capabilities, available_tools)
    decision["continuation"] = assignments
    implementation_limited = task_kind in _IMPLEMENTATION_KINDS and implementation == "limited"
    if not implementation_limited and all(
        capabilities[name]["status"] == "qualified" for name in ("planning", "decomposition")
    ):
        decision.update(responsible="worker", reason="planning_and_decomposition_qualified")
        briefing = (
            "Plan and sequence the requested work within your authorized role and tools. "
            "Follow all existing constraints and acceptance criteria."
        )
    else:
        reason = "implementation_limited" if implementation_limited else "planning_or_decomposition_unconfirmed"
        decision.update(responsible="controller", reason=reason)
        plan = support["controller_plan"]
        if plan is None:
            decision.update(state="BLOCKED", reason="controller_plan_required")
            return decision, "dispatch_support_controller_plan_required", None
        steps = "\n".join(f"{index}. {step}" for index, step in enumerate(plan["steps"], 1))
        briefing = (
            f"Controller-provided work steps\n{steps}\n"
            f"Interface: {plan['interface']}\nCounterexample: {plan['counterexample']}\n"
            f"First acceptance check: {plan['first_acceptance']}\n"
            "Follow all existing constraints and acceptance criteria."
        )

    if dry_run:
        decision["state"] = "RECOMMENDED"
    continuation = _continuation_briefing(assignments, checkpoint)
    return decision, None, f"{briefing}\n\n{continuation}"


def mark_support_applied(decision, prompt, attempt, attempt_index, has_acceptance_check):
    """Record the adapter handoff separately from the dispatch acceptance verdict."""
    if decision["state"] != "SELECTED":
        return
    decision["attempt_index"] = attempt_index
    if not attempt["model_verified"] or attempt.get("dispatch_uncertain") or attempt.get("timed_out"):
        decision.update(state="UNCONFIRMED", handoff_reason="model_receipt_unverified")
        return
    decision.update(
        state="APPLIED",
        briefing_sha256=hashlib.sha256(prompt.encode("utf-8", errors="surrogatepass")).hexdigest(),
    )
    if not attempt["accepted"]:
        decision["acceptance"] = "REJECTED"
    elif has_acceptance_check:
        decision["acceptance"] = "ACCEPTED"
