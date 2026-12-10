"""Report repeated working-tree reads in Claude Code transcripts."""
import argparse
import json
import re
import shlex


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


def analyze_transcript(path, limit=15):
    result = {
        "skipped_lines": 0,
        "totals": {"tool_calls": 0, "read_events": 0, "repeat_events": 0,
                   "git_show_events": 0, "by_tool": {}},
        "paths": {},
        "git_show": {},
    }
    totals = result["totals"]
    seen = set()
    writes = {}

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
            if not isinstance(message, dict) or not isinstance(message.get("content"), list):
                continue
            for item in message["content"]:
                if not isinstance(item, dict) or item.get("type") != "tool_use":
                    continue
                name = item.get("name")
                if not isinstance(name, str):
                    continue
                totals["tool_calls"] += 1
                totals["by_tool"][name] = totals["by_tool"].get(name, 0) + 1
                inp = item.get("input")
                if not isinstance(inp, dict):
                    continue
                if name == "Read":
                    event("read", inp.get("file_path"), line_no)
                elif name in ("Edit", "Write", "NotebookEdit"):
                    event("write", inp.get("file_path"), line_no)
                elif name == "Bash" and isinstance(inp.get("command"), str):
                    for kind, value in _bash_events(inp["command"]):
                        event(kind, value, line_no)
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
    args = parser.parse_args(argv)
    report = analyze_transcript(args.transcript, args.limit)
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False))
    else:
        for item in report["top"]:
            print("repeats={} reads={} {}".format(
                item["repeats"], item["reads"], item["path"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
