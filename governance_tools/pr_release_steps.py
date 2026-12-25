"""Plan owner-ordered PR steps and guard against accidental direct PR writes.

The guard does not see $(...) inside double quotes, commands run through
timeout or other unsupported wrappers, or commands inside scripts and aliases.
"""
import argparse
import json
from pathlib import Path
import re
import sys

from governance_tools.model_select_dispatch import _unique_fields
from governance_tools.t0_delivery_status import PR_FIELDS, _pr, _runner, merge_check


_HEAD = re.compile(r"[0-9a-f]{40}")


def _valid(order):
    return (
        isinstance(order, dict)
        and order.keys() == {"repo", "pr", "head", "steps", "owner_words", "owner_ref"}
        and all(isinstance(order[key], str) and order[key].strip()
                for key in ("repo", "head", "owner_words", "owner_ref"))
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.][A-Za-z0-9_.-]*", order["repo"])
        and order["repo"].split("/")[1] not in (".", "..")
        and type(order["pr"]) is int and order["pr"] > 0
        and _HEAD.fullmatch(order["head"])
        and isinstance(order["steps"], list) and order["steps"]
        and all(step in ("checks", "ready", "merge") for step in order["steps"])
        and len(set(order["steps"])) == len(order["steps"])
    )


def _read_pr(order, runner, argv):
    raw = runner(argv)
    data = json.loads(raw, object_pairs_hook=_unique_fields)
    if (not isinstance(data, dict) or type(data.get("number")) is not int
            or data["number"] != order["pr"] or data.get("state") not in ("OPEN", "CLOSED", "MERGED")
            or type(data.get("isDraft")) is not bool
            or not isinstance(data.get("headRefOid"), str) or not _HEAD.fullmatch(data["headRefOid"])
            or not isinstance(data.get("mergeStateStatus"), str)
            or (data.get("statusCheckRollup") is not None
                and not isinstance(data["statusCheckRollup"], list))):
        raise ValueError("malformed pull request state")
    return data, raw


def _view(order, runner):
    return _read_pr(order, runner, ["gh", "pr", "view", str(order["pr"]),
                                   "--json", PR_FIELDS, "--repo", order["repo"]])[0]


def _observed(data):
    # Reuse the existing rollup interpretation without the Ready and merge-state gates.
    observed = _pr(data)
    rollup = _pr(dict(data, state="OPEN", isDraft=False, mergeStateStatus="CLEAN"))
    observed["checks_green"] = bool(data.get("statusCheckRollup")) and rollup["ready"]
    return observed


def plan_step(order, step, runner=None):
    result = {"allowed": False, "reasons": [], "argv": None, "observed": {}}
    reasons = result["reasons"]
    if not _valid(order):
        reasons.append("invalid_order")
        return result
    if step not in ("ready", "merge") or step not in order["steps"]:
        reasons.append("step_not_authorized")
        return result
    runner = _runner if runner is None else runner
    earlier = order["steps"][:order["steps"].index(step)]
    try:
        merge_reasons = []
        if step == "merge":
            def read(argv):
                if argv[:3] == ["gh", "pr", "view"]:
                    data, raw = _read_pr(order, runner, argv)
                    result["observed"] = _observed(data)
                    return raw
                return runner(argv)

            checked = merge_check(order["pr"], order["head"], repo=order["repo"], runner=read)
            merge_reasons = checked["reasons"]
        else:
            result["observed"] = _observed(_view(order, runner))
    except Exception:
        reasons.append("state_unknown")
        return result

    observed = result["observed"]
    if observed["state"] != "OPEN":
        reasons.append("pr_not_open")
    if observed["head"] != order["head"]:
        reasons.append("head_mismatch")
    if "checks" in earlier and not observed["checks_green"]:
        reasons.append("checks_not_green")
    if step == "ready" and not observed["draft"]:
        reasons.append("already_ready")
    if step == "merge" and "ready" in earlier and observed["draft"]:
        reasons.append("earlier_step_not_done:ready")
    if "review_threads_unknown" in merge_reasons:
        reasons.append("state_unknown")
    reasons.extend(f"merge_check_failed:{reason}" for reason in merge_reasons)
    if not reasons:
        argv = ["gh", "pr", step, str(order["pr"]), "--repo", order["repo"]]
        if step == "merge":
            argv += ["--merge", "--match-head-commit", order["head"]]
        result.update(allowed=True, argv=argv)
    return result


# Keep quoted arguments intact, and split only on unquoted command separators.
_CONTINUATION = re.compile(r"[\\\x60]\r?\n")
_TOKEN = re.compile(
    r"""(?P<heredoc><<-?(?!<)[ \t]*(?:'[^'\n]+'|"[^"\n]+"|\\?[\w.-]+))"""
    r"""|(?P<here_string>@(?P<here_quote>["'])\r?\n.*?\n(?P=here_quote)@)"""
    r"""|<<<|<|(?P<separator>[;&|()\n])|(?P<comment>\#[^\n]*)"""
    r"""|(?P<word>(?:\$'(?:\\.|[^'\\])*'|'[^']*'|"(?:\\.|[^"\\])*"|"""
    + _CONTINUATION.pattern
    + r"""|\\['";&|()]|[^\s'";&|()<])+)|[ \t\r]+""",
    re.DOTALL,
)
_API_WRITE = re.compile(
    r"(?:^|/)pulls/[^/\s]+/merge(?:$|[?\s])|"
    r"\b(?:mergePullRequest|markPullRequestReadyForReview|enablePullRequestAutoMerge)\b", re.I
)
_PREFIXES = {"then", "do", "else", "elif", "if", "while", "until", "!", "{",
             "time", "command", "exec", "env"}
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_GH_TEXT = re.compile(r"""(?<![\w.-])gh(?:\.exe)?['"]?\s+""", re.I)
_PR_WRITE_TEXT = re.compile(
    r"""pr['"]?\s+(?:(?:-R|--repo)\s+\S+\s+|--repo=\S+\s+)*"""
    r"""['"]?(?:ready|merge)(?=$|[\s'";&|()])""", re.I
)


def _commands(command):
    words, heredocs = [], []
    position = 0
    while position < len(command):
        token = _TOKEN.match(command, position)
        if token is None:
            raise ValueError("unreadable command")
        position = token.end()
        if token.lastgroup == "word":
            word = _CONTINUATION.sub("", token[0])
            if word:
                words.append(word.strip("'\""))
        elif token.lastgroup == "heredoc":
            marker = token[0][2:]
            heredocs.append((marker.startswith("-"), marker.lstrip("-").strip().lstrip("\\").strip("'\"")))
        elif token.lastgroup == "separator":
            yield words
            words = []
            if token[0] == "\n":
                for strip_tabs, marker in heredocs:
                    while position < len(command):
                        line, _, _ = command[position:].partition("\n")
                        position += len(line) + 1
                        if (line.lstrip("\t") if strip_tabs else line).rstrip("\r") == marker:
                            break
                heredocs.clear()
    yield words


def _parsed_write(command):
    for words in _commands(command):
        while words and (words[0] in _PREFIXES or _ASSIGNMENT.match(words[0])):
            words = words[1:]
        if not words or re.split(r"[/\\]", words[0])[-1].lower() not in ("gh", "gh.exe"):
            continue
        args = [word.lower() for word in words[1:]]
        if args[:1] == ["pr"]:
            subcommand = 1
            while subcommand < len(args):
                option = args[subcommand]
                if option in ("-r", "--repo"):
                    subcommand += 2
                elif option.startswith("--repo="):
                    subcommand += 1
                else:
                    break
            if args[subcommand:subcommand + 1] in (["ready"], ["merge"]):
                return True
        if args[:1] == ["api"] and any(_API_WRITE.search(word) for word in args[1:]):
            return True
    return False


def _direct_write(command):
    if not isinstance(command, str) or not command.strip():
        raise ValueError("expected a shell command")
    try:
        return _parsed_write(command)
    except ValueError:
        # With incomplete quoting, look for recognizable PR writes in the text.
        command = _CONTINUATION.sub("", command)
        for gh in _GH_TEXT.finditer(command):
            tail = command[gh.end():].lstrip("'\"")
            if _PR_WRITE_TEXT.match(tail):
                return True
            if re.match(r"""api['"]?\s+""", tail, re.I) and _API_WRITE.search(
                    tail.replace("'", " ").replace('"', " ")):
                return True
        return False


def _guard():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        name, data = payload["tool_name"], payload["tool_input"]
        if not isinstance(name, str) or not name or not isinstance(data, dict):
            raise ValueError("unreadable hook input")
        if name.endswith("set_auto_merge") or (
                name in ("Bash", "PowerShell") and _direct_write(data["command"])):
            raise ValueError("use the owner-ordered run command")
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
        print(f"pr_release_steps: {exc}", file=sys.stderr)
        return 2
    return 0


def main(argv=None, runner=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["guard"]:
        return _guard()
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("check", "run"))
    parser.add_argument("--order", required=True, type=Path)
    parser.add_argument("--step", required=True, choices=("ready", "merge"))
    try:
        args = parser.parse_args(argv)
        order = json.loads(args.order.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    except SystemExit as exc:
        return exc.code
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    runner = _runner if runner is None else runner
    result = plan_step(order, args.step, runner)
    if args.action == "run" and result["allowed"]:
        try:
            runner(result["argv"])
            if args.step == "ready":
                head = _view(order, runner)["headRefOid"]
                result["observed"]["head_after_step"] = head
                if head != order["head"]:
                    result["reasons"].append("head_changed_after_step")
        except Exception:
            result["reasons"].append("state_unknown")
        result["allowed"] = not result["reasons"]
    print(json.dumps(result))
    if "invalid_order" in result["reasons"]:
        return 2
    return 0 if result["allowed"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
