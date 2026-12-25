"""Compare a worker patch with its order and apply a bound decision.

This tool cannot judge meaning. An equal-length replacement can hide a
deletion. Comparison and independent review stay necessary.
A new order with `previous: null` for the same work goes undetected, so
exclusions can be lost that way.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from itertools import groupby

from governance_tools.model_select_dispatch import _unique_fields
from governance_tools.orchestrator_delivery import _apply
from governance_tools.orchestrator_dispatch import _git_root
from governance_tools.orchestrator_native_work import _proposal, request_patch
from governance_tools.orchestrator_status import _relative_parts


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _strings(value, distinct=False):
    return (isinstance(value, list) and all(_text(item) for item in value)
            and (not distinct or len(set(value)) == len(value)))


def _fields(data, fields):
    return isinstance(data, dict) and data.keys() == set(fields.split())


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _json(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)


def _load(path, raw, seen, shared_history):
    if path in seen:
        raise ValueError("work order continuation contains a cycle")
    data = _json(raw)
    if not _fields(data, "task_id requirement exclusions allowed_paths shared_paths owner_words owner_ref previous amendments"):
        raise ValueError("invalid work order fields")
    if not all(_text(data[key]) for key in ("task_id", "requirement", "owner_words", "owner_ref")):
        raise ValueError("work order text is required")
    for key in ("exclusions", "allowed_paths"):
        if not data[key] or not _strings(data[key], distinct=True):
            raise ValueError(f"invalid {key}")
    paths = data["allowed_paths"]
    if (any("/".join(_relative_parts(name)) != name for name in paths)
            or len({name.casefold() for name in paths}) != len(paths)):
        raise ValueError("allowed paths must be distinct normalized Git paths")
    shared = data["shared_paths"]
    if not isinstance(shared, dict) or any(
        name not in paths or not values or not _strings(values) for name, values in shared.items()
    ):
        raise ValueError("invalid shared paths")
    previous = data["previous"]
    effects = set()
    if previous is not None:
        if not _fields(previous, "path sha256") or not _text(previous["path"]):
            raise ValueError("invalid previous order reference")
        prior_path = (path.parent / previous["path"]).resolve(strict=True)
        prior_raw = prior_path.read_bytes()
        if _digest(prior_raw) != previous["sha256"]:
            raise ValueError("previous order digest mismatch")
        prior = _load(prior_path, prior_raw, seen | {path}, shared_history)
        effects.update(("removes_exclusion", value) for value in set(prior["exclusions"]) - set(data["exclusions"]))
        effects.update(("adds_path", name) for name in set(paths) - set(prior["allowed_paths"]))
        for name in paths:
            if shared_history.get(name, set()) - set(shared.get(name, [])):
                raise ValueError("allowed paths must preserve their shared platforms")
    if not isinstance(data["amendments"], list):
        raise ValueError("invalid amendments")
    for amendment in data["amendments"]:
        key = next((key for key in ("removes_exclusion", "adds_path")
                    if _fields(amendment, f"{key} owner_words owner_ref")), None)
        if key is None or not all(_text(value) for value in amendment.values()):
            raise ValueError("invalid owner amendment")
        effect = (key, amendment[key])
        if effect not in effects:
            raise ValueError("owner amendment has no exact effect")
        effects.remove(effect)
    if effects:
        raise ValueError("continuation changes need exact owner amendments")
    shared_history.update((name, set(platforms)) for name, platforms in shared.items())
    return data


def _read_order(path):
    try:
        path = Path(path).resolve(strict=True)
        raw = path.read_bytes()
        return _load(path, raw, set(), {}), _digest(raw)
    except (OSError, RuntimeError, TypeError) as exc:
        raise ValueError(f"unusable work order: {exc}") from exc


def load_order(path):
    return _read_order(path)[0]


_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@(?: .*)?")


def _file_removals(path, lines):
    if lines and re.fullmatch(r"new file mode 100644", lines[0]):
        lines = lines[1:]
        source = "--- /dev/null"
    else:
        source = f"--- a/{path}"
    if lines and re.fullmatch(r"index [0-9a-f]+\.\.[0-9a-f]+(?: 100644| 100755)?", lines[0]):
        lines = lines[1:]
    if len(lines) < 3 or lines[0].rstrip("\t") != source or lines[1].rstrip("\t") != f"+++ b/{path}":
        raise ValueError("malformed patch file headers")
    removals = []
    expected = None
    for is_header, chunk in groupby(lines[2:], lambda line: line.startswith("@@ ")):
        if is_header:
            headers = list(chunk)
            match = _HUNK.fullmatch(headers[0])
            if not match or len(headers) != 1:
                raise ValueError("malformed patch hunk header")
            expected = tuple(int(count) if count is not None else 1 for count in match.groups())
            if expected == (0, 0):
                raise ValueError("empty patch hunk")
            continue
        if expected is None:
            raise ValueError("missing patch hunk header")
        hunk = []
        previous = ""
        for line in chunk:
            if line == "":
                line = " "
            if line == r"\ No newline at end of file" and previous[:1] in (" ", "+", "-"):
                previous = ""
                continue
            if line[0] not in " +-":
                raise ValueError("malformed patch hunk line")
            hunk.append(line)
            previous = line
        if (not any(line[0] != " " for line in hunk)
                or expected != (sum(line[0] != "+" for line in hunk), sum(line[0] != "-" for line in hunk))):
            raise ValueError("patch hunk length mismatch")
        for changed, block in groupby(hunk, lambda line: line[0] != " "):
            if changed:
                removed, added = [], []
                for line in block:
                    (removed if line[0] == "-" else added).append(line[1:])
                if sum(bool(line.strip()) for line in removed) > sum(bool(line.strip()) for line in added):
                    removals.append({"id": f"{path}#{len(removals) + 1}", "path": path, "lines": removed})
        expected = None
    if expected is not None:
        raise ValueError("missing patch hunk body")
    return removals


def inspect_patch(order, proposal):
    if not isinstance(proposal, dict):
        raise ValueError("invalid proposal")
    payload = {key: value for key, value in proposal.items() if key != "session_id"}
    paths = tuple(order["allowed_paths"])
    patch = _proposal(payload, order["task_id"], paths)["patch"]
    headers = {f"diff --git a/{path} b/{path}": path for path in paths}
    files, removals, platforms = [], [], {}
    lines = patch.replace("\r\n", "\n").split("\n")[:-1]
    start = None
    for index, line in enumerate(lines):
        if line.startswith("diff --git "):
            if start is not None:
                removals.extend(_file_removals(files[-1], lines[start:index]))
            path = headers[line]
            files.append(path)
            start = index + 1
            for platform in order["shared_paths"].get(path, []):
                platforms.setdefault(platform.casefold(), platform)
    removals.extend(_file_removals(files[-1], lines[start:]))
    declared = [effect.casefold() for effect in payload["platform_effects"]]
    return {"files": files, "removals": removals, "platforms": list(platforms.values()),
            "undeclared_platforms": [name for key, name in platforms.items() if not any(
                re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", effect, re.ASCII)
                for effect in declared)]}


def _approval(rows, key, field, expected, valid):
    if not isinstance(rows, list):
        raise ValueError(f"invalid decision {key} list")
    covered = set()
    for row in rows:
        if (not _fields(row, f"{key} {field}") or not _text(row[key])
                or row[key] not in expected or row[key] in covered or not valid(row[field])):
            raise ValueError(f"invalid decision for {key}")
        covered.add(row[key])
    if covered != set(expected):
        raise ValueError(f"missing decision for {key}")


def apply_proposal(worktree, order_path, proposal_path, decision_path):
    order, sha = _read_order(order_path)
    try:
        proposal = _json(Path(proposal_path).read_bytes())
        decision = _json(Path(decision_path).read_bytes())
        root = Path(worktree).resolve(strict=True)
    except (OSError, RuntimeError, TypeError) as exc:
        raise ValueError(f"unusable apply input: {exc}") from exc
    seen = inspect_patch(order, proposal)
    patch = proposal["patch"]
    if (not _fields(decision, "order_sha256 patch_sha256 checked_by additions removals platforms")
            or not _text(decision["checked_by"]) or decision["order_sha256"] != sha
            or decision["patch_sha256"] != _digest(patch.encode("utf-8"))):
        raise ValueError("decision must bind the exact order and patch")
    if seen["undeclared_platforms"]:
        raise ValueError("worker must declare all affected shared platforms")

    def quote(value):
        return _text(value) and len(value.strip()) >= 8 and value in order["requirement"]

    _approval(decision["additions"], "item", "owner_words", proposal["additions"], _text)
    _approval(decision["removals"], "id", "order_quote", [item["id"] for item in seen["removals"]], quote)
    _approval(decision["platforms"], "platform", "order_quote", seen["platforms"], quote)
    try:
        if _git_root(root) != root:
            raise ValueError("worktree must be the root of its Git worktree")
        _apply(root, patch, set(order["allowed_paths"]))
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Git timed out; check the worktree for changes before retrying") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"cannot apply proposal: {exc}") from exc
    return seen


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("check", "propose", "inspect", "apply"):
        sub = commands.add_parser(action)
        sub.add_argument("--order", required=True, type=Path)
        if action in ("propose", "apply"):
            sub.add_argument("--worktree", required=True, type=Path)
        if action in ("inspect", "apply"):
            sub.add_argument("--proposal", required=True, type=Path)
        if action == "apply":
            sub.add_argument("--decision", required=True, type=Path)
        if action == "propose":
            sub.add_argument("--out", required=True, type=Path)
            sub.add_argument("--tier", required=True, choices=("T2", "T3"))
            sub.add_argument("--profile", required=True)
            sub.add_argument("--exclude-session", required=True, action="append")
            sub.add_argument("--timeout", type=int)
    try:
        args = parser.parse_args(argv)
        order = load_order(args.order)
        for key in ("proposal", "decision"):
            if hasattr(args, key):
                _json(getattr(args, key).read_bytes())
        if hasattr(args, "worktree") and not args.worktree.is_dir():
            raise ValueError("worktree must be a directory")
        if args.action == "propose" and args.timeout is not None and args.timeout <= 0:
            raise ValueError("timeout must be positive")
    except SystemExit as exc:
        return exc.code
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        if args.action == "apply":
            result = apply_proposal(args.worktree, args.order, args.proposal, args.decision)
        elif args.action == "inspect":
            result = inspect_patch(order, _json(args.proposal.read_bytes()))
        elif args.action == "propose":
            root = args.worktree.resolve(strict=True)
            out = args.out.parent.resolve(strict=True) / args.out.name
            if out.is_relative_to(root) or out.exists() or out.is_symlink():
                raise ValueError("proposal output must be a new file outside the worktree")
            outcome = request_patch(cwd=root, task_id=order["task_id"], task=order["requirement"],
                                    exclusions=order["exclusions"], allowed_paths=order["allowed_paths"],
                                    tier=args.tier, profile=args.profile, excluded_sessions=args.exclude_session,
                                    **({"timeout": args.timeout} if args.timeout is not None else {}))
            if outcome["status"] != "COMPLETED":
                raise ValueError(outcome["reason"])
            result = {"task_id": order["task_id"], **{key: outcome[key] for key in
                      ("patch", "additions", "platform_effects", "session_id")}}
            with out.open("x", encoding="utf-8") as stream:
                json.dump(result, stream)
            return 0
        else:
            result = order
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 3
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
