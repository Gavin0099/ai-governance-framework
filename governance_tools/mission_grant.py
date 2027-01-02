"""Pure AUTO-02b checks. Controller facts are inputs, never a new budget ledger.

The trusted Controller verifies Owner provenance, current budget attribution,
conditions and lifecycle facts. A digest in a worker packet is not approval.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
from math import isfinite
from pathlib import Path
import re
import stat
import subprocess
import sys
import unicodedata


OPERATIONS = frozenset({
    "implement_patch", "test_candidate", "review_candidate", "read_git_head",
    "repair", "retry", "commit", "push_own_branch", "create_pr", "move_to_ready",
})
IDENTIFIER = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
REPOSITORY = r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+"


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _strings(value, *, empty=True):
    return (isinstance(value, list) and (empty or bool(value))
            and all(_text(item) for item in value) and len(value) == len(set(value)))


def _number(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _amount(value):
    return Decimal(str(value))


def _time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("grant timestamps require a timezone")
    return parsed


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate grant key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def _document_section(document, heading):
    headings = []
    fenced = False
    offset = 0
    for line in document.splitlines(keepends=True):
        if re.match(r"\s*(`{3,}|~{3,})", line):
            fenced = not fenced
        match = None if fenced else re.match(r"\s*#{1,6}\s*(.+?)\s*$", line)
        if match and re.match(heading.replace(" ", r"[\s_-]+") + r"\b", match[1].strip("`*_ #\t"), re.IGNORECASE):
            headings.append((offset, line))
        offset += len(line)
    if not headings:
        return None
    if len(headings) != 1 or headings[0][1].rstrip("\r\n") != "## " + heading:
        raise ValueError(f"duplicate or malformed {heading} heading")
    from governance_tools.orchestrator_status import _section_match
    return _section_match(document[headings[0][0]:], heading)[1]


def packet_section(document):
    """Return the section or None; heading variants/duplicates cannot hide it.

    Called by advance, not by the legacy packet parser: malformed grant text
    must remain shadow-only when the PLAN switch is absent.
    """
    return _document_section(document, "mission authorization")


def parse_reference(section):
    """Identity-style bullets only. Normalize key markup before duplicate checks."""
    values = {}
    patterns = {"mission_id": IDENTIFIER, "grant_sha256": r"[a-f0-9]{64}", "slice_id": IDENTIFIER}
    for line in section.splitlines():
        bullet = re.match(r"[ \t]*[-*+][ \t]+(.*)", line)
        if bullet is None:
            continue
        key = re.split(r"[:\s]", bullet[1], maxsplit=1)[0].strip("`*_").casefold()
        if key not in patterns:
            continue
        field = re.fullmatch(r"[^:\s]+[ \t]*:[ \t]*(.*)", bullet[1])
        if key in values or field is None or re.fullmatch(patterns[key], field[1].strip()) is None:
            raise ValueError(f"duplicate or malformed mission {key}")
        values[key] = field[1].strip()
    if values.keys() != patterns.keys():
        raise ValueError("mission authorization requires mission_id, grant_sha256 and slice_id")
    return values


def _path(value, *, directory=False):
    # Reuse the dispatcher's relative-path safety rules; no filesystem access.
    from governance_tools.orchestrator_status import _relative_parts
    if directory and isinstance(value, str) and value.endswith("/"):
        value = value[:-1]
    return _relative_parts(value)


def _budget(value):
    if (not isinstance(value, dict) or value.get("unit") not in {"tokens", "credits", "usd"}
            or not _number(value.get("limit")) or value.get("unknown") != "hold"):
        raise ValueError("budget requires unit, non-negative limit and unknown=hold")


def _load_grant(payload, *, parse_constant=None):
    from governance_tools.orchestrator_status import _json_block_match
    document = payload.decode("utf-8")
    section = _document_section(document, "mission grant")
    if section is None:
        raise ValueError("missing ## mission grant")
    block = _json_block_match(section)[1]
    return json.loads(block, object_pairs_hook=_unique_json, parse_constant=parse_constant)


def parse_grant(payload):
    return _validate_grant(_load_grant(payload))


def _validate_grant(grant):
    if not isinstance(grant, dict):
        raise ValueError("grant must be an object")
    if not re.fullmatch(IDENTIFIER, grant.get("mission_id", "")) or not _text(grant.get("owner_statement")):
        raise ValueError("grant requires mission identity and Owner statement source")
    if _time(grant["issued_at"]) >= _time(grant["expires_at"]):
        raise ValueError("grant expiry must follow issue time")
    if not _strings(grant["tools"], empty=False):
        raise ValueError("grant tools must be explicit")
    models = grant["models"]
    if (not isinstance(models, list) or not models
            or any(not isinstance(model, dict) or not _text(model.get("model"))
                   or not _strings(model.get("capabilities"), empty=False) for model in models)
            or len({model["model"] for model in models}) != len(models)):
        raise ValueError("grant models require unique names and capabilities")
    fallback = grant["fallback"]
    if (not isinstance(fallback, dict) or not _strings(fallback.get("models"))
            or not _strings(fallback.get("tools"))
            or not set(fallback["models"]) <= {model["model"] for model in models}
            or not set(fallback["tools"]) <= set(grant["tools"])):
        raise ValueError("fallback must explicitly list subsets of allowed models and tools")
    _budget(grant["mission_budget"])
    if grant.get("budget_mode", "hard") not in ("hard", "monitor"):
        raise ValueError("budget_mode must be hard or monitor")
    if type(grant.get("allow_product_continuation", False)) is not bool:
        raise ValueError("allow_product_continuation must be a boolean")
    lifecycle = grant["lifecycle"]
    if not isinstance(lifecycle, dict) or any(
            not _strings(lifecycle.get(key), empty=False) for key in ("stop", "revocation", "resume", "local_hold")):
        raise ValueError("stop, revocation, resume and local HOLD conditions are required")
    slices = grant["slices"]
    if not isinstance(slices, list) or not slices:
        raise ValueError("grant requires approved slices")
    identifiers = set()
    for item in slices:
        if (not isinstance(item, dict) or not re.fullmatch(IDENTIFIER, item.get("slice_id", ""))
                or item["slice_id"] in identifiers or type(item.get("priority")) is not int
                or item["priority"] < 0 or not re.fullmatch(REPOSITORY, item.get("repository", ""))):
            raise ValueError("slices require unique identity, priority and repository")
        identifiers.add(item["slice_id"])
        if not _strings(item["dependencies"]) or any(
                re.fullmatch(REPOSITORY + r"#[1-9][0-9]*|" + IDENTIFIER, dep) is None for dep in item["dependencies"]):
            raise ValueError("slice dependencies must name approved slices or exact merged PRs")
        if not _strings(item["allowed_paths"], empty=False):
            raise ValueError("slice allowed_paths must be explicit")
        for path in item["allowed_paths"]:
            _path(path, directory=True)
        if not _strings(item["forbidden_operations"]) or not _strings(item["allowed_operations"]):
            raise ValueError("slice operation boundaries must be explicit")
        conditions = item["conditions"]
        if not isinstance(conditions, dict) or any(not _strings(conditions.get(key), empty=False)
                for key in ("implementation", "test", "independent_review", "acceptance")):
            raise ValueError("implementation, test, independent review and acceptance conditions are required")
        repairs = item["repairs"]
        if (not isinstance(repairs, dict) or type(repairs.get("allowed")) is not bool
                or type(repairs.get("max_retries")) is not int or repairs["max_retries"] < 0):
            raise ValueError("repairs require allowed and max_retries")
        permissions = item["permissions"]
        if not isinstance(permissions, dict) or any(type(permissions.get(key)) is not bool
                for key in ("commit", "push_own_branch", "create_pr")):
            raise ValueError("commit, own-branch push and PR permissions must be explicit")
        _budget(item["budget"])
    graph = {item["slice_id"]: {dep for dep in item["dependencies"] if "#" not in dep} for item in slices}
    if any(deps - identifiers for deps in graph.values()):
        raise ValueError("unapproved slice dependency")
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        raise ValueError("cyclic slice dependencies") from error
    return grant


def _observed_usage(cap, usage):
    if (isinstance(usage, dict) and usage.get("unit") == cap["unit"]
            and _number(usage.get("used")) and _text(usage.get("evidence_ref"))
            and usage.get("complete") is True):
        return usage["used"]
    return "UNKNOWN"


def _budget_reason(cap, usage):
    if _observed_usage(cap, usage) == "UNKNOWN":
        return "budget usage unknown (no complete attributable existing record)"
    if _amount(usage["used"]) >= _amount(cap["limit"]):
        return "budget exhausted"
    return None


def _request_reason(grant, item, request, dependencies_merged, usage):
    operation = request.get("operation")
    # Closed vocabulary: grant prose, merge=true or allowed_operations=[merge]
    # can never expand general Mission authority to §2.6 actions.
    if operation not in OPERATIONS:
        return "operation never covered by a general Mission grant"
    if operation not in item["allowed_operations"] or operation in item["forbidden_operations"]:
        return "operation outside grant"
    if operation in {"commit", "push_own_branch", "create_pr"} and item["permissions"][operation] is not True:
        return "operation permission not granted"
    if operation == "push_own_branch" and request.get("own_branch") is not True:
        return "push requires the slice's own branch"
    if request.get("repository", "").casefold() != item["repository"].casefold():
        return "repository outside grant"
    paths = request.get("paths")
    if not _strings(paths):
        return "requested paths unknown"
    for path in paths:
        parts = _path(path)
        if not any(parts == _path(allowed, directory=True) or
                   (allowed.endswith("/") and parts[:len(_path(allowed, directory=True))] == _path(allowed, directory=True))
                   for allowed in item["allowed_paths"]):
            return "path outside grant"
    tools = request.get("tools")
    if not _strings(tools) or not set(tools) <= set(grant["tools"]):
        return "tool outside grant or unknown"
    models = {model["model"]: model["capabilities"] for model in grant["models"]}
    model = request.get("model")
    capabilities = request.get("capabilities")
    if model not in models or not _strings(capabilities, empty=False) or not set(capabilities) <= set(models[model]):
        return "model or capability outside grant"
    if request.get("fallback") is True and (model not in grant["fallback"]["models"]
            or not set(tools) <= set(grant["fallback"]["tools"])):
        return "fallback outside grant"
    requested_deps = request.get("dependencies", [])
    if not _strings(requested_deps) or not set(requested_deps) <= set(item["dependencies"]):
        return "unapproved dependency"
    if any(dependencies_merged.get(dep) is not True for dep in item["dependencies"]):
        return "approved dependency has not verifiably merged"
    retry = request.get("retry")
    retrying = request.get("repair") is True or operation in {"repair", "retry"} or bool(retry)
    if (("retry" in request and (type(retry) is not int or retry < 0))
            or (retrying and (type(retry) is not int or retry >= item["repairs"]["max_retries"]
                             or item["repairs"]["allowed"] is not True))):
        return "repair or retry outside grant"
    if request.get("conditions_satisfied") is not True:
        return "slice conditions or lifecycle not verified by Controller"
    if _monitors_tokens(grant, item["budget"]):
        return None
    reason = _budget_reason(item["budget"], usage)
    if reason:
        return reason
    estimates = request.get("estimated_usage")
    estimate = estimates.get(item["budget"]["unit"]) if isinstance(estimates, dict) else None
    if not _number(estimate):
        return "requested budget usage unknown"
    if _amount(usage["used"]) + _amount(estimate) > _amount(item["budget"]["limit"]):
        return "slice budget would be exceeded"
    return None


def _monitors_tokens(grant, cap):
    return grant.get("budget_mode") == "monitor" and cap["unit"] == "tokens"


def evaluate_grant(grant_bytes, packet_missions, *, now, approved_grant_sha256=None,
                   approved_owner_source=None, revoked=None, global_hold=None,
                   slice_usage=None, mission_usage=None, dependencies_merged=None, requests=()):
    """Evaluate supplied packet slices, preserving independent local HOLDs.

    packet_missions is one section body or a list of bodies for a Mission.
    Usage is a read-only Controller snapshot: unit, used, complete, evidence_ref.
    Caller serializes decisions/settlement and refreshes facts before each start.
    """
    result = {"decision": "MISSION_HOLD", "reason": "", "slices": [], "merge_authorized": False}
    try:
        sections = [packet_missions] if isinstance(packet_missions, str) else packet_missions
        references = [parse_reference(section) for section in sections]
        if not references or len({ref["slice_id"] for ref in references}) != len(references):
            raise ValueError("missing or duplicate packet slice references")
        if not isinstance(grant_bytes, bytes):
            raise ValueError("grant bytes unavailable")
        digest = hashlib.sha256(grant_bytes).hexdigest()
        if digest != approved_grant_sha256 or any(ref["grant_sha256"] != digest for ref in references):
            raise ValueError("grant digest differs from independently Owner-approved bytes or packet")
        grant = parse_grant(grant_bytes)
        if approved_owner_source != grant["owner_statement"]:
            raise ValueError("Owner statement provenance not verified")
        if any(ref["mission_id"] != grant["mission_id"] for ref in references):
            raise ValueError("packet Mission identity differs from grant")
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("current time unknown")
        if not _time(grant["issued_at"]) <= now < _time(grant["expires_at"]):
            raise ValueError("grant expired or not yet issued")
        if revoked is not False:
            raise ValueError("grant revoked or revocation status unknown")
        if global_hold is not False:
            raise ValueError("global HOLD or global HOLD status unknown")
        mission_cap = grant["mission_budget"]
        monitor_shared = _monitors_tokens(grant, mission_cap)
        reason = None if monitor_shared else _budget_reason(mission_cap, mission_usage)
        if reason:
            raise ValueError("shared Mission " + reason)
        approved = {item["slice_id"]: item for item in grant["slices"]}
        bound = {ref["slice_id"] for ref in references}
        if not bound <= approved.keys() or any(request["slice_id"] not in bound for request in requests):
            raise ValueError("packet names an unapproved or unbound slice")
        if grant.get("budget_mode") == "monitor":
            caps = {key: approved[key]["budget"] for key in sorted(bound)}
            result["budget_mode"] = "monitor"
            result["observed_usage"] = {
                "mission": {"unit": mission_cap["unit"], "used": _observed_usage(mission_cap, mission_usage)},
                "slices": {key: {"unit": cap["unit"], "used": _observed_usage(cap, (slice_usage or {}).get(key))}
                           for key, cap in caps.items()},
            }
        request_ids = [request["request_id"] for request in requests]
        if not all(_text(value) for value in request_ids) or len(set(request_ids)) != len(request_ids):
            raise ValueError("duplicate or malformed request identity")
        shared_estimate = 0
        for slice_id in sorted(bound, key=lambda key: (approved[key]["priority"], key)):
            item = approved[slice_id]
            monitor_local = _monitors_tokens(grant, item["budget"])
            outcomes = []
            slice_estimate = 0
            slice_shared_estimate = 0
            for request in (row for row in requests if row["slice_id"] == slice_id):
                try:
                    reason = _request_reason(grant, item, request, dependencies_merged or {}, (slice_usage or {}).get(slice_id))
                except (ValueError, TypeError, AttributeError, OverflowError) as error:
                    reason = "invalid slice request: " + str(error)
                estimates = request.get("estimated_usage", {})
                shared = estimates.get(grant["mission_budget"]["unit"]) if isinstance(estimates, dict) else None
                local = estimates.get(item["budget"]["unit"]) if isinstance(estimates, dict) else None
                if not reason and not monitor_shared and not _number(shared):
                    reason = "requested shared budget usage unknown"
                if not reason and not monitor_local and (
                        _amount(slice_usage[slice_id]["used"]) + slice_estimate + _amount(local) > _amount(item["budget"]["limit"])):
                    reason = "slice budget would be exceeded by simultaneous requests"
                if not reason and not monitor_shared and (_amount(mission_usage["used"]) + shared_estimate + slice_shared_estimate
                                   + _amount(shared) > _amount(grant["mission_budget"]["limit"])):
                    reason = "shared Mission budget would be exceeded"
                if not reason:
                    if not monitor_shared:
                        slice_shared_estimate += _amount(shared)
                    if not monitor_local:
                        slice_estimate += _amount(local)
                outcomes.append({"request_id": request["request_id"], "decision": "LOCAL_HOLD" if reason else "START",
                                 "reason": reason or "within current grant"})
            held = next((row["reason"] for row in outcomes if row["decision"] == "LOCAL_HOLD"), None)
            eligible = bool(outcomes) and held is None
            if eligible:
                shared_estimate += slice_shared_estimate
            elif held:
                for row in outcomes:
                    if row["decision"] == "START":
                        row.update(decision="LOCAL_HOLD", reason="slice held: " + held)
            result["slices"].append({"slice_id": slice_id, "decision": "START" if eligible else "LOCAL_HOLD",
                                     "reason": "eligible requests" if eligible else held or "no eligible request", "requests": outcomes})
        result.update(decision="START" if any(row["decision"] == "START" for row in result["slices"]) else "STOP",
                      reason="eligible slice available" if any(row["decision"] == "START" for row in result["slices"]) else "no eligible slice; stop")
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, OverflowError, RecursionError) as error:
        result.update(decision="MISSION_HOLD", reason=str(error), slices=[])
    return result



_MAX_DRAFT_MINUTES = 720
_REVOCATION_MARKER = Path("memory/codex-mission.revoked")


def verify_no_revocation_marker(repo):
    """Presence revokes dispatch, including an empty marker or dangling link."""
    marker = repo / _REVOCATION_MARKER
    try:
        marker.lstat()
    except FileNotFoundError:
        if marker.parent.resolve(strict=True) == marker.parent and marker.parent.is_dir():
            return
        raise ValueError("cannot verify the repository revocation marker")
    raise ValueError("Codex Mission revoked by repository marker")
_PENDING_OWNER = "pending-owner-confirmation:"


def _escape_output(text, stream):
    escaped = "".join(
        ("\\u%04x" if ord(ch) <= 0xFFFF else "\\U%08x") % ord(ch)
        if unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"} else ch
        for ch in text
    )
    encoding = stream.encoding or "ascii"
    return escaped.encode(encoding, errors="backslashreplace").decode(encoding)


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        super().error(_escape_output(message, sys.stderr))


def _readiness(repo):
    from governance_tools.plan_current_state import mission_grant_mode
    from runtime_hooks.core._bound_session_start import git_toplevel

    blockers = []
    report = {
        "plan_path": None,
        "plan_mission_grant_mode": "UNKNOWN",
        "plan_mode_basis": "",
        "revoked_marker_present": None,
        "ready_for_bounded_execution": False,
        "blockers": blockers,
        "readiness_scope": "Local PLAN and revocation prerequisites only, when dispatch runs from the same checkout. "
                           "The Controller still requires independent "
                           "Owner approval, bound Packets, and current budget, lifecycle and admission facts.",
    }
    try:
        repo = repo.resolve(strict=True)
        if git_toplevel(str(repo)) != repo:
            raise ValueError("Git top-level directory does not match --repo")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        basis = f"Use the canonical Git worktree root for --repo: {error}"
        blockers.append(basis)
        report["plan_mode_basis"] = basis
        return report

    try:
        plan = repo / "PLAN.md"
        if not stat.S_ISREG(plan.lstat().st_mode):
            raise ValueError("PLAN.md must be a regular non-symlink file")
        resolved_plan = plan.resolve(strict=True)
        if repo not in resolved_plan.parents:
            raise ValueError("PLAN.md must resolve inside the Git worktree root")
        report["plan_path"] = str(resolved_plan)
        mode, basis = mission_grant_mode(resolved_plan)
    except (OSError, ValueError, RuntimeError) as error:
        mode, basis = "UNKNOWN", str(error)
        blockers.append(f"Restore a readable, unambiguous PLAN.md: {basis}")
    if mode == "old":
        blockers.append("Obtain explicit Owner enablement for the isolated execution PLAN.md; keep main default-old.")

    marker = repo / _REVOCATION_MARKER
    revoked = None
    try:
        marker.lstat()
    except FileNotFoundError:
        # Match the Stop controller: absence in missing or redirected memory is unknown.
        memory = marker.parent
        try:
            if memory.resolve(strict=True) == memory and memory.is_dir():
                revoked = False
        except (OSError, RuntimeError):
            pass
        if revoked is None:
            blockers.append("Use the execution worktree's existing local memory/ directory to verify revocation.")
    except OSError as error:
        blockers.append(f"Restore access to {_REVOCATION_MARKER.as_posix()} to verify revocation: {error}")
    else:
        revoked = True
        blockers.append(f"Mission revoked by {_REVOCATION_MARKER.as_posix()}; obtain an Owner revocation decision.")

    report.update(plan_mission_grant_mode=mode, plan_mode_basis=basis,
                  revoked_marker_present=revoked, ready_for_bounded_execution=not blockers)
    return report


def _csv(value):
    items = [item.strip() for item in value.split(",")]
    if not all(items) or len(items) != len(set(items)):
        raise argparse.ArgumentTypeError("supply a non-empty comma-separated list of unique values")
    return items


def _draft_output_path(output):
    def name(part):
        value = part.casefold()
        return value.partition(":")[0].rstrip(" .") if sys.platform == "win32" else value

    destination = output.parent.resolve(strict=True) / output.name
    for path in (output.absolute(), destination, destination.resolve()):
        for root in path.parents:
            if not (root / ".git").exists():
                continue
            parts = path.relative_to(root).parts
            # Only the worktree root's PLAN.md and memory/ (itself included) control dispatch.
            if name(parts[0]) == "memory" or (len(parts) == 1 and name(parts[0]) == "plan.md"):
                raise ValueError(f"--output must not target a control path: {output}")
    return destination


def _draft(args):
    if not 1 <= args.duration_minutes <= _MAX_DRAFT_MINUTES:
        raise ValueError(f"--duration-minutes must be in 1..{_MAX_DRAFT_MINUTES}")
    if args.max_rework < 0 or args.token_budget < 0:
        raise ValueError("--max-rework and --token-budget must be non-negative")
    now = datetime.now(timezone.utc)
    budget = {"unit": "tokens", "limit": args.token_budget, "unknown": "hold"}
    operations = ["read_git_head", "implement_patch", "test_candidate", "review_candidate"]
    if args.max_rework:
        operations += ["repair", "retry"]
    grant = {
        "mission_id": args.mission_id,
        "owner_statement": args.owner_statement or f"{_PENDING_OWNER}{args.mission_id}",
        "not_auto_approved": True,
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=args.duration_minutes)).isoformat(),
        "tools": args.tools,
        "models": [{"model": args.model, "capabilities": args.capabilities}],
        "fallback": {"models": [], "tools": []},
        "mission_budget": budget,
        "lifecycle": {
            "stop": ["Stop at expiry, budget exhaustion, or when no eligible slice remains."],
            "revocation": ["Stop when revoked or revocation status is unknown."],
            "resume": ["Refresh Owner approval, dependencies, usage and lifecycle facts before starting."],
            "local_hold": ["Hold each slice whose conditions cannot be verified."],
        },
        "slices": [
            {
                "slice_id": slice_id,
                "priority": priority,
                "repository": args.repo,
                "dependencies": [],
                "allowed_paths": args.allowed_paths,
                "allowed_operations": operations,
                "forbidden_operations": ["commit", "push_own_branch", "create_pr", "move_to_ready"],
                "conditions": {
                    "implementation": ["Follow the bound Packet within the allowed paths."],
                    "test": ["Run the scoped checks specified by the bound Packet."],
                    "independent_review": ["Obtain independent review of the exact candidate."],
                    "acceptance": ["Meet the bound Packet's acceptance criteria."],
                },
                "repairs": {"allowed": args.max_rework > 0, "max_retries": args.max_rework},
                "permissions": {"commit": False, "push_own_branch": False, "create_pr": False},
                "budget": budget,
            }
            for priority, slice_id in enumerate(args.slices, start=1)
        ],
    }
    if args.budget_mode == "monitor":
        grant["budget_mode"] = "monitor"
        grant["lifecycle"]["stop"] = ["Stop at expiry or when no eligible slice remains."]
    budget_label = "monitoring reference" if args.budget_mode == "monitor" else "cap"
    payload = ("## mission grant\n\n```json\n" + json.dumps(grant, ensure_ascii=False, indent=2) + "\n```\n").encode("utf-8")
    parse_grant(payload)
    digest = hashlib.sha256(payload).hexdigest()
    if args.output is None:
        sys.stdout.buffer.write(payload)
    else:
        with _draft_output_path(args.output).open("xb") as output:
            output.write(payload)

    lines = (
        "Owner confirmation requested (not_auto_approved=true)",
        f"Mission {args.mission_id} in {args.repo} | slices: {', '.join(args.slices)}",
        f"Paths: {', '.join(args.allowed_paths)} | max rework per slice: {args.max_rework}",
        f"Operations: {', '.join(operations)} | model: {args.model} ({', '.join(args.capabilities)})",
        f"Tools: {', '.join(args.tools)} | shared and per-slice {budget_label}: {args.token_budget} tokens | no fallback",
        f"Expires: {grant['expires_at']} | Owner source reference: {grant['owner_statement']}",
        f"Confirm once, after reviewing the exact document: I approve mission_id={args.mission_id} "
        f"grant_sha256={digest}.",
        "The Controller must obtain that confirmation independently. If isolated PLAN enablement is required, "
        "include that explicit decision in the same response.",
    )
    for line in lines:
        print(_escape_output(line, sys.stderr), file=sys.stderr)


def _verify(args):
    payload = args.grant.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    expected = args.expected_sha256
    if expected is not None and (not re.fullmatch(r"[0-9a-fA-F]{64}", expected) or expected.lower() != digest):
        raise ValueError(f"expected SHA-256 is invalid or mismatched (actual grant_sha256={digest})")
    grant = _load_grant(payload, parse_constant=_reject_json_constant)
    if isinstance(grant, dict):
        owner = grant.get("owner_statement")
        if owner is None or isinstance(owner, str) and (not owner.strip() or owner.strip().startswith(_PENDING_OWNER)):
            raise ValueError("Owner approval is pending")
    _validate_grant(grant)
    if not _time(grant["issued_at"]) <= datetime.now(timezone.utc) < _time(grant["expires_at"]):
        raise ValueError("grant expired or not yet issued")
    readiness = _readiness(args.repo)
    if readiness["blockers"]:
        raise ValueError(" ".join(readiness["blockers"]))
    print(_escape_output(
        f"Checked grant format, time window and local prerequisites for mission_id={grant['mission_id']} "
        f"grant_sha256={digest}", sys.stdout,
    ))
    print("Expected digest matched." if expected is not None else "No expected digest supplied.")
    print("Owner approval: NOT CHECKED")


def main(argv=None):
    parser = _ArgumentParser(description="Inspect Mission Grant prerequisites and prepare or verify candidate bytes.")
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="Report local PLAN and revocation prerequisites")
    status.add_argument("--repo", type=Path, required=True, help="Execution worktree root")
    status.add_argument("--format", choices=("text", "json"), default="text")

    draft = commands.add_parser("draft", help="Draft the canonical UTF-8 document and print confirmation to stderr")
    draft.add_argument("--mission-id", required=True)
    draft.add_argument("--repo", required=True, help="Target owner/repo")
    draft.add_argument("--slices", type=_csv, required=True)
    draft.add_argument("--duration-minutes", type=int, required=True)
    draft.add_argument("--allowed-paths", type=_csv, required=True, help="Repo-relative paths; use / suffix for directories")
    draft.add_argument("--max-rework", type=int, default=2)
    draft.add_argument("--output", type=Path, help="New file for exact bytes; defaults to stdout")
    draft.add_argument("--owner-statement", help="Reference for the Controller to resolve to independent Owner approval")
    draft.add_argument("--token-budget", type=int, default=0, help="Shared and per-slice token cap (default: 0, holds execution)")
    draft.add_argument("--budget-mode", choices=("hard", "monitor"), default="hard",
                       help="Enforce or monitor token budgets (default: hard)")
    draft.add_argument("--model", default="pending-owner-model", help="Exact Controller model name")
    draft.add_argument("--capabilities", type=_csv, default=["code"])
    draft.add_argument("--tools", type=_csv, default=["git", "python"])

    verify = commands.add_parser("verify", help="Verify a canonical grant file and local prerequisites; does not authorize dispatch")
    verify.add_argument("--grant", type=Path, required=True)
    verify.add_argument("--expected-sha256")
    verify.add_argument("--repo", type=Path, help="Execution worktree root (default: current directory)")

    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            report = _readiness(args.repo)
            if args.format == "json":
                for line in json.dumps(report, indent=2).split("\n"):
                    print(_escape_output(line, sys.stdout))
            else:
                for field, value in report.items():
                    print(_escape_output(f"{field}: {value}", sys.stdout))
        elif args.command == "draft":
            _draft(args)
        else:
            if args.repo is None:
                args.repo = Path.cwd()
            _verify(args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RuntimeError) as error:
        print(_escape_output(f"Mission Grant {args.command} failed: {error}", sys.stderr), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
