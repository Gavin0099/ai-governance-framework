"""Inspect native Claude Code transcript linkage and model usage."""
import argparse
import json
import re
import sys
from pathlib import Path

KEYS = ("input_tokens", "cache_creation_input_tokens",
        "cache_read_input_tokens", "output_tokens")


def _lines(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def _calls(lines):
    calls = {}
    for line in lines:
        if line.get("type") != "assistant":
            continue
        message = line.get("message") or {}
        mid = message.get("id")
        if mid is not None and mid not in calls:
            calls[mid] = message
    return list(calls.values())


def _usage(calls):
    result = {}
    for key in KEYS:
        values = [(call.get("usage") or {}).get(key) for call in calls]
        result[key] = (sum(values) if values and all(
            isinstance(v, (int, float)) and not isinstance(v, bool)
            for v in values) else None)
    return result


def _matches(request, models, calls):
    if request is None or not calls:
        return None
    if len(models) != 1:
        return False
    model = models[0]
    family = request.lower()
    if family in ("sonnet", "haiku", "opus"):
        return bool(re.match(r"^claude-(?:" + family +
                             r"-|(?:[0-9]+-)+" + family + r"-)",
                             model, re.IGNORECASE))
    return model == request


def verify_claude_session(transcript_path, subagent_dir=None):
    path = Path(transcript_path)
    parent = _lines(path)
    directory = Path(subagent_dir) if subagent_dir is not None else (
        path.parent / path.stem / "subagents")
    sessions = {line.get("sessionId") for line in parent if line.get("sessionId")}
    main_calls = _calls(parent)
    models = {}
    for model in sorted({c.get("model") for c in main_calls if c.get("model")}):
        models[model] = _usage([c for c in main_calls if c.get("model") == model])

    agents = []
    results = {}
    for line in parent:
        message = line.get("message") or {}
        content = message.get("content") or []
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if line.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("name") in ("Agent", "Task"):
                tool = block.get("id")
                if tool is None or any(a["tool_use_id"] == tool for a in agents):
                    continue
                inputs = block.get("input") or {}
                request = inputs.get("model")
                if not isinstance(request, str) or request.strip().lower() in ("", "auto", "default", "inherit", "unknown", "synthetic"):
                    request = None
                agents.append({"tool_use_id": tool, "agent_id": None,
                               "subagent_type": inputs.get("subagent_type"),
                               "requested_model": request, "effective_models": None,
                               "model_matches_request": None, "usage": None,
                               "calls": None, "linked": False})
            if line.get("type") == "user" and block.get("type") == "tool_result":
                tool = block.get("tool_use_id")
                tool_result = line.get("toolUseResult")
                aid = tool_result.get("agentId") if isinstance(tool_result, dict) else None
                if tool and aid:
                    results.setdefault(tool, set()).add(aid)

    transcripts = []
    if directory.is_dir():
        for file in sorted(directory.glob("agent-*.jsonl")):
            aid = file.name[len("agent-"):-len(".jsonl")]
            try:
                lines = _lines(file)
                meta_path = file.with_name("agent-" + aid + ".meta.json")
                meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
                valid = bool(lines) and all(
                    line.get("agentId") == aid
                    and (line.get("isSidechain") is True or
                         ("isSidechain" not in line and
                          line.get("type") not in ("user", "assistant", "attachment")))
                    and (not line.get("sessionId") or
                         (len(sessions) == 1 and line["sessionId"] in sessions))
                    for line in lines)
                meta_tool = meta.get("toolUseId") if isinstance(meta, dict) else None
                if meta is not None and not meta_tool:
                    valid = False
            except (OSError, ValueError, TypeError, AttributeError):
                lines, meta_tool, valid = [], None, False
            transcripts.append({"id": aid, "lines": lines, "meta": meta_tool,
                                "valid": valid})

    # Consider all claims before checking agreement, so conflicts invalidate both
    # ends instead of allowing one apparently compatible pair to win.
    claims = {}
    for ai, agent in enumerate(agents):
        tool = agent["tool_use_id"]
        stated = results.get(tool, set())
        if len(stated) == 1:
            agent["agent_id"] = next(iter(stated))
        for ti, transcript in enumerate(transcripts):
            if transcript["id"] in stated or transcript["meta"] == tool:
                claims.setdefault(ai, set()).add(ti)
    reverse = {}
    for ai, indices in claims.items():
        for ti in indices:
            reverse.setdefault(ti, set()).add(ai)

    bound = set()
    for ai, agent in enumerate(agents):
        indices = claims.get(ai, set())
        if len(indices) != 1:
            continue
        ti = next(iter(indices))
        transcript = transcripts[ti]
        stated = results.get(agent["tool_use_id"], set())
        if (len(reverse[ti]) != 1 or not transcript["valid"] or
                (stated and stated != {transcript["id"]}) or
                (transcript["meta"] is not None and
                 transcript["meta"] != agent["tool_use_id"])):
            continue
        calls = _calls(transcript["lines"])
        effective = sorted({c.get("model") for c in calls if c.get("model")})
        agent.update(agent_id=transcript["id"], linked=True,
                     effective_models=effective, calls=len(calls), usage=_usage(calls),
                     model_matches_request=_matches(agent["requested_model"], effective, calls))
        bound.add(ti)

    contributors = [_usage(main_calls)] + [a["usage"] for a in agents]
    total_usage = {}
    for key in KEYS:
        values = [u.get(key) if u is not None else None for u in contributors]
        total_usage[key] = sum(values) if all(v is not None for v in values) else None
    total_calls = (len(main_calls) + sum(a["calls"] for a in agents)
                   if all(a["calls"] is not None for a in agents) else None)
    return {"main": {"models": models, "calls": len(main_calls)},
            "agents": agents,
            "unattributed": sorted(t["id"] for i, t in enumerate(transcripts) if i not in bound),
            "totals": {"usage": total_usage, "calls": total_calls},
            "reconciled": True if agents and all(a["linked"] for a in agents) else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript")
    parser.add_argument("--subagent-dir")
    parser.add_argument("--format", choices=("json", "human"), default="json")
    args = parser.parse_args(argv)
    try:
        report = verify_claude_session(args.transcript, args.subagent_dir)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps(report))
    else:
        for agent in report["agents"]:
            print(" ".join("{}={}".format(k, "UNKNOWN" if v is None else v)
                           for k, v in agent.items()))
        value = report["reconciled"]
        print("reconciled={}".format("UNKNOWN" if value is None else value))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
