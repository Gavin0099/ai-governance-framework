"""Report repeated working-tree reads in Claude Code transcripts."""
import argparse
import json
import re
import shlex
from pathlib import Path

from codeburn.phase1.codex_usage_fields import legacy_missing_io_fields
from scripts.g4_work_item_observer import parse_codex_rollout_dirs


def _path(value):
    value = value.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    if re.match(r"^[A-Za-z]:/", value):
        value = value.lower()
    return value


def _shell_lines(command):
    """Discard heredoc bodies while retaining commands following terminators."""
    pending = []
    parts = []
    quote = None
    for line in command.splitlines():
        if pending:
            delimiter, strip_tabs = pending[0]
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                pending.pop(0)
            continue
        index = 0
        while index < len(line):
            char = line[index]
            if quote == '"' and char == "\\" and index + 1 < len(line):
                index += 2
                continue
            if quote:
                if char == quote:
                    quote = None
            elif char in ("'", '"'):
                quote = char
            elif char == "#" and (index == 0 or line[index - 1] in " \t;|&<>()"):
                line = line[:index]
                break
            index += 1
        parts.append(line)
        if quote:
            continue
        line = "\n".join(parts)
        parts = []
        yield line
        for start in _unquoted_heredoc_starts(line):
            match = _HEREDOC.match(line, start)
            if match:
                pending.append((match.group(2) or match.group(3) or match.group(4),
                                bool(match.group(1))))
    if parts:
        yield "\n".join(parts)


_REDIRECT = re.compile(r"^(?:&>>?|>>?&?|>\||<&?|<<-?|<>)$")
_FD_PREFIX = re.compile(r"(^|[\s;&|])\d+(?=[<>])")
_HEREDOC = re.compile(r"<<(-?)(?!<)\s*(?:'([^']+)'|\"([^\"]+)\"|([^\s;|&<>]+))")


def _unquoted_heredoc_starts(line):
    """Yield offsets of ``<<`` operators that are outside shell quotes."""
    quote = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if quote == '"' and char == "\\" and index + 1 < len(line):
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t\n;|&<>()"):
            end = line.find("\n", index)
            if end == -1:
                break
            index = end + 1
            continue
        elif line.startswith("<<", index):
            if not line.startswith("<<<", index) and (index == 0 or line[index - 1] != "<"):
                yield index
            index += 2
            continue
        index += 1


def _tokens(line):
    # A file-descriptor number written directly against a redirection
    # (2>, 1>&2, 3<&0) is not an operand; "cat 2 >out" still reads "2".
    line = _FD_PREFIX.sub(r"\1", line)
    # Protect escaped double quotes while keeping backslashes in Windows paths.
    marker = "\0"
    while marker in line:
        marker += "\0"
    chars = []
    quote = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote == '"' and char == "\\" and index + 1 < len(line):
            following = line[index + 1]
            if following == '"':
                chars.append(marker)
                index += 2
                continue
            if following == "\\":
                chars.extend((char, following))
                index += 2
                continue
        if quote:
            if char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        chars.append(char)
        index += 1
    try:
        lexer = shlex.shlex("".join(chars), posix=True, punctuation_chars="|&;<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        # Preserve Windows path separators outside quotes as well.
        lexer.escape = ""
        return [token.replace(marker, '"') for token in lexer]
    except ValueError:
        return []


def _operands(args, options_with_values=()):
    result = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            result.extend(args[index + 1:])
            break
        if arg in options_with_values:
            index += 2
            continue
        if not arg.startswith("-") and arg != "":
            result.append(arg)
        index += 1
    return result


def _bash_events(command):
    for line in _shell_lines(command):
        tokens = _tokens(line)
        segments = []
        current = []
        i = 0
        while i < len(tokens):
            token = tokens[i]
            if token in ("|", "||", "&&", ";", "&"):
                if current:
                    segments.append(current)
                current = []
            elif _REDIRECT.match(token):
                if i + 1 < len(tokens):
                    target = tokens[i + 1]
                    duplicates_fd = token.endswith("&") and (target.isdigit() or target == "-")
                    if ">" in token and not duplicates_fd:
                        current.append(("write", target))
                    i += 1
            else:
                current.append(token)
            i += 1
        if current:
            segments.append(current)
        for segment in segments:
            args = [x for x in segment if isinstance(x, str)]
            redirects = [x for x in segment if isinstance(x, tuple)]
            if args:
                name = args[0].lower()
                rest = args[1:]
                if name == "git" and rest:
                    if rest[0] == "apply":
                        yield ("all", None)
                    elif rest[0] == "checkout" and "--" in rest:
                        for path in rest[rest.index("--") + 1:]:
                            yield ("write", path)
                    elif rest[0] == "show":
                        for arg in rest[1:]:
                            if not arg.startswith("-") and ":" in arg:
                                rev, path = arg.split(":", 1)
                                if rev and path:
                                    yield ("show", rev + ":" + _path(path))
                elif name == "tee":
                    for path in _operands(rest):
                        yield ("write", path)
                elif name == "sed":
                    inplace = any(a == "-i" or a.startswith("-i") or
                                  a == "--in-place" or a.startswith("--in-place=")
                                  for a in rest)
                    positional = _operands(rest, ("-e", "--expression", "-f", "--file"))
                    # The first positional argument is the script unless -e/-f supplied it.
                    if not any(a in ("-e", "--expression", "-f", "--file") for a in rest):
                        positional = positional[1:]
                    if inplace:
                        for path in positional:
                            yield ("write", path)
                    elif "-n" in rest or "--quiet" in rest or "--silent" in rest:
                        for path in positional:
                            yield ("read", path)
                elif name in ("cat", "head", "tail", "less", "type", "get-content"):
                    options = ("-n", "-c", "--lines", "--bytes") if name in ("head", "tail") else ()
                    for path in _operands(rest, options):
                        yield ("read", path)
            for event in redirects:
                yield event


_USAGE_FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
# ci_wait is a static heuristic over the command text for cost reporting.
# It does not model runtime shell state (functions, aliases, variable
# contents) and must not be used as a safety or authorization signal.
_CI_WAIT_PATTERNS = (
    re.compile(r"gh\s+run\s+(?:watch|view|list)(?:\s+.*)?"),
    re.compile(r"gh\s+pr\s+(?:checks|view)(?:\s+.*)?"),
    re.compile(r"python(?:3(?:\.\d+)?)?(?:\s+-[A-Za-z0-9]+(?:\s+\w+)?)*\s+-m\s+governance_tools\.t0_delivery_status\s+watch(?:\s+.*)?"),
)
_CI_WAIT_HINT = re.compile(r"\b(?:gh\s+(?:run\s+(?:watch|view|list)|pr\s+(?:checks|view))|"
                           r"python(?:3(?:\.\d+)?)?\b[^\n]*\s-m\s+governance_tools\.t0_delivery_status\s+watch)\b")


def _ci_segments(command):
    """Split shell control operators and recursively inspect substitutions."""
    segments, current = [], []
    quote = None
    i = 0
    while i < len(command):
        char = command[i]
        if char == "`" and quote != "'":
            return ["__unparsed_shell__"]
        if char == "\\" and quote != "'" and i + 1 < len(command):
            current.extend(command[i:i + 2])
            i += 2
            continue
        if char in ("'", '"'):
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
            current.append(char)
            i += 1
            continue
        if quote != "'" and command.startswith("$(", i):
            start, depth, inner_quote = i + 2, 1, None
            j = start
            while j < len(command) and depth:
                c = command[j]
                if c == "\\" and inner_quote != "'":
                    j += 2
                    continue
                if c in ("'", '"'):
                    if inner_quote == c:
                        inner_quote = None
                    elif inner_quote is None:
                        inner_quote = c
                elif inner_quote is None:
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                j += 1
            if depth:
                return ["__unparsed_shell__"]
            segments.extend(_ci_segments(command[start:j - 1]))
            current.append("SUBSTITUTION")
            i = j
            continue
        if quote is None and char in ";|&\n":
            # The ampersand in a file-descriptor redirect is not a separator.
            if char == "&" and current and current[-1] in "><":
                current.append(char)
                i += 1
                continue
            segments.append("".join(current))
            current = []
            i += 1
            if i < len(command) and command[i] == char and char in "|&":
                i += 1
            continue
        current.append(char)
        i += 1
    if quote:
        return ["__unparsed_shell__"]
    segments.append("".join(current))
    return segments


def _heredoc_substitutes(command):
    """True when an unquoted-delimiter heredoc body contains a substitution.

    Bash expands `$(...)` and backticks in such a body, so the command runs
    work that the body-stripping in _shell_lines would otherwise hide.
    """
    pending = []
    for line in command.splitlines():
        if pending:
            delimiter, strip_tabs, expands = pending[0]
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                pending.pop(0)
            elif expands and ("$(" in line or "`" in line):
                return True
            continue
        for start in _unquoted_heredoc_starts(line):
            match = _HEREDOC.match(line, start)
            if match:
                pending.append((match.group(2) or match.group(3) or match.group(4),
                                bool(match.group(1)), match.group(4) is not None))
    return False


def _process_substitution(command):
    """True when `<(` or `>(` occurs outside single quotes (Bash runs it)."""
    quote = None
    for index, char in enumerate(command):
        if quote:
            if char == quote and (quote == "'" or command[index - 1] != "\\"):
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char in "<>" and command[index + 1:index + 2] == "(":
            return True
    return False


def _ci_wait(command):
    if _heredoc_substitutes(command) or _process_substitution("\n".join(_shell_lines(command))):
        return "unparsed" if _CI_WAIT_HINT.search("\n".join(_shell_lines(command))) else None
    command = "\n".join(_shell_lines(command))
    has_wait = has_sleep = has_work = False
    try:
        segments = _ci_segments(command)
    except RecursionError:
        return "unparsed" if _CI_WAIT_HINT.search(command) else None
    for segment in segments:
        tokens = _tokens(segment)
        if segment == "__unparsed_shell__" or (segment.strip() and not tokens):
            return "unparsed" if _CI_WAIT_HINT.search(command) else None
        if not tokens:
            continue
        cleaned = []
        output_files = []
        i = 0
        while i < len(tokens):
            if _REDIRECT.match(tokens[i]):
                if (">" in tokens[i] and not tokens[i].endswith("&") and
                        i + 1 < len(tokens)):
                    output_files.append(tokens[i + 1])
                i += 2
            else:
                cleaned.append(tokens[i])
                i += 1
        while cleaned and cleaned[0] in ("do", "done"):
            cleaned.pop(0)
        while cleaned and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", cleaned[0]):
            cleaned.pop(0)
        if len(cleaned) >= 3 and cleaned[0] == "timeout" and re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", cleaned[1]):
            cleaned = cleaned[2:]
        if not cleaned:
            if any(path != "/dev/null" for path in output_files):
                has_work = True
            continue
        text = " ".join(cleaned)
        if "--web" not in cleaned and any(pattern.fullmatch(text) for pattern in _CI_WAIT_PATTERNS):
            has_wait = True
        elif re.fullmatch(r"sleep\s+\d+(?:\.\d+)?", text):
            has_sleep = True
        elif any(path != "/dev/null" for path in output_files):
            has_work = True
        elif cleaned[0] in ("cd", "echo", "printf", "[", "test", "break", "head", "tail", "grep", "cut", "jq", "seq", "for", "while", "do", "done"):
            continue
        else:
            has_work = True
    if has_wait:
        return "mixed" if has_work else "pure"
    return "pure" if has_sleep and not has_work else None


def _empty_usage():
    return dict(calls=0, **{field: 0 for field in _USAGE_FIELDS})


def _add_usage(total, usage):
    total["calls"] += 1
    for field in _USAGE_FIELDS:
        value = usage.get(field, 0)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total[field] += value


def analyze_transcript(path, limit=15, codex_rollouts=None):
    result = {
        "skipped_lines": 0,
        "totals": {"tool_calls": 0, "read_events": 0, "repeat_events": 0,
                   "git_show_events": 0, "by_tool": {}},
        "paths": {},
        "git_show": {},
        "usage": {"overall": _empty_usage(), "controller": _empty_usage(),
                  "worker": _empty_usage(), "by_model": {}, "by_day": {},
                  "usage_without_message_id": 0, "usage_conflicting_message_ids": 0},
        "ci_wait": {"tool_calls": 0, "pure_tool_calls": 0, "mixed_tool_calls": 0, "unparsed_tool_calls": 0,
                    "run_in_background": 0, "polling_turns": 0},
        "codex_workers": {"files": [], "totals": {"input_tokens": 0, "cached_input_tokens": 0,
                                                      "output_tokens": 0, "uncached_input_tokens": 0}},
        "unattributed": ["dollar cost (prices are not in transcripts)",
                         "Codex runs not passed with --codex-rollout",
                         "subagent transcripts stored in separate files unless passed",
                         "ci_wait reads command text only; runtime shell state is not modelled"],
    }
    totals = result["totals"]
    seen = set()
    writes = {}
    usage_ids = {}
    conflicting_usage_ids = set()
    turns = {}

    def event(kind, value, line_no):
        if kind == "all":
            seen.clear()
            return
        if not isinstance(value, str) or not value:
            return
        if kind == "show":
            counts = result["git_show"].setdefault(value, {"reads": 0})
            counts["reads"] += 1
            totals["git_show_events"] += 1
            return
        value = _path(value)
        if not value:
            return
        if kind == "write":
            seen.discard(value)
            writes[value] = writes.get(value, 0) + 1
            if value in result["paths"]:
                result["paths"][value]["writes"] += 1
            return
        counts = result["paths"].setdefault(
            value, {"reads": 0, "repeats": 0, "writes": writes.get(value, 0),
                    "first_line_no": line_no})
        counts["reads"] += 1
        totals["read_events"] += 1
        if value in seen:
            counts["repeats"] += 1
            totals["repeat_events"] += 1
        seen.add(value)

    with open(path, "rb") as transcript:
        for line_no, raw in enumerate(transcript, 1):
            try:
                entry = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                result["skipped_lines"] += 1
                continue
            if not isinstance(entry, dict) or entry.get("type") != "assistant":
                continue
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            message_id = message.get("id")
            message_id = message_id if isinstance(message_id, str) and message_id else None
            usage = message.get("usage")
            if isinstance(usage, dict) and (message_id is None or message_id not in usage_ids):
                if message_id is None:
                    result["usage"]["usage_without_message_id"] += 1
                else:
                    usage_ids[message_id] = usage
                summary = result["usage"]
                model = message.get("model") or "UNKNOWN"
                timestamp = entry.get("timestamp")
                day = timestamp[:10] if isinstance(timestamp, str) and timestamp else "UNKNOWN"
                for bucket in (summary["overall"], summary["worker" if entry.get("isSidechain") is True else "controller"],
                               summary["by_model"].setdefault(model, _empty_usage()),
                               summary["by_day"].setdefault(day, _empty_usage())):
                    _add_usage(bucket, usage)
            elif isinstance(usage, dict) and message_id is not None and usage != usage_ids[message_id]:
                conflicting_usage_ids.add(message_id)
            if not isinstance(message.get("content"), list):
                continue
            turn_key = message_id if message_id is not None else ("line", line_no)
            for item in message["content"]:
                if not isinstance(item, dict) or item.get("type") != "tool_use":
                    continue
                name = item.get("name")
                inp = item.get("input")
                classification = (_ci_wait(inp["command"]) if name == "Bash" and
                                  isinstance(inp, dict) and isinstance(inp.get("command"), str) else None)
                is_wait = classification == "pure"
                turns.setdefault(turn_key, []).append(bool(is_wait))
                if is_wait:
                    result["ci_wait"]["tool_calls"] += 1
                    result["ci_wait"]["pure_tool_calls"] += 1
                    if inp.get("run_in_background") is True:
                        result["ci_wait"]["run_in_background"] += 1
                elif classification == "mixed":
                    result["ci_wait"]["mixed_tool_calls"] += 1
                elif classification == "unparsed":
                    result["ci_wait"]["unparsed_tool_calls"] += 1
                if not isinstance(name, str):
                    continue
                totals["tool_calls"] += 1
                totals["by_tool"][name] = totals["by_tool"].get(name, 0) + 1
                if not isinstance(inp, dict):
                    continue
                if name == "Read":
                    event("read", inp.get("file_path"), line_no)
                elif name in ("Edit", "Write", "NotebookEdit"):
                    event("write", inp.get("file_path"), line_no)
                elif name == "Bash" and isinstance(inp.get("command"), str):
                    for kind, value in _bash_events(inp["command"]):
                        event(kind, value, line_no)
    result["usage"]["usage_conflicting_message_ids"] = len(conflicting_usage_ids)
    result["ci_wait"]["polling_turns"] = sum(bool(items) and all(items) for items in turns.values())
    workers = result["codex_workers"]

    legacy_gaps = {}

    def has_legacy_gap(path):
        if path not in legacy_gaps:
            missing = set()
            with path.open(encoding="utf-8-sig", errors="replace") as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(record, dict):
                        missing.update(legacy_missing_io_fields(record))
            legacy_gaps[path] = bool(missing)
        return legacy_gaps[path]

    def codex_usage(paths):
        try:
            parsed = parse_codex_rollout_dirs([Path(p) for p in paths])
            if parsed["parsed_files_valid"]:
                # Do not erase an observed legacy gap with a later/resumed total.
                # Cache scans so per-file and aggregate reports use the same guard.
                for root in map(Path, paths):
                    files = ([p for p in sorted(root.rglob("*.jsonl")) if p.name != "session_index.jsonl"]
                             if root.is_dir() else [root])
                    if any(has_legacy_gap(p) for p in files):
                        return None
                return {key: parsed["known_totals"][key] for key in workers["totals"]}
        except (OSError, ValueError, RecursionError):
            pass
        return None

    rollout_paths = list(codex_rollouts or ())
    for rollout_path in rollout_paths:
        values = codex_usage([rollout_path])
        workers["files"].append({"path": str(rollout_path),
                                 "usage": values if values is not None else "UNKNOWN",
                                 **({"reason": "missing or invalid cumulative usage (including legacy I/O field gaps)"}
                                    if values is None else {})})
    if rollout_paths:
        workers["totals"] = codex_usage(rollout_paths) or dict.fromkeys(workers["totals"])
    result["top"] = [
        dict(path=key, **counts)
        for key, counts in sorted(result["paths"].items(),
                                  key=lambda pair: (-pair[1]["repeats"], pair[0]))
    ][:max(0, limit)]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript")
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--format", choices=("json", "human"), default="json")
    parser.add_argument("--codex-rollout", action="append", default=[])
    args = parser.parse_args(argv)
    report = analyze_transcript(args.transcript, args.limit, args.codex_rollout)
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False))
    else:
        usage = report["usage"]
        overall = usage["overall"]
        input_total = sum(overall[key] for key in _USAGE_FIELDS[:3])
        share = 100 * overall["cache_read_input_tokens"] / input_total if input_total else 0
        print("Cost hotspots")
        for role in ("controller", "worker"):
            bucket = usage[role]
            print("{}: {} calls, {} input tokens, {} output tokens".format(
                role, bucket["calls"], sum(bucket[key] for key in _USAGE_FIELDS[:3]), bucket["output_tokens"]))
        print("cache read share: {:.1f}%".format(share))
        print("ci_wait: {tool_calls} calls, {run_in_background} background, {polling_turns} polling turns".format(**report["ci_wait"]))
        for item in report["top"]:
            print("repeats={} reads={} {}".format(
                item["repeats"], item["reads"], item["path"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
