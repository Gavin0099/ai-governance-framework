"""Specification tests for governance_tools/repeated_read_report.py (W10).

Spec
----
``analyze_transcript(path) -> dict`` reads a Claude Code transcript JSONL (one
JSON object per line; assistant entries carry ``message.content`` items with
``type == "tool_use"``, ``name``, ``id``, ``input``). Corrupt lines are counted
in ``skipped_lines`` and are never fatal, including lines that are not
valid UTF-8 (each line is decoded on its own). Non-assistant entries and
``tool_result`` content are ignored.

Read events
  * tool ``Read`` (input.file_path, optional offset/limit) reads that path.
  * tool ``Bash`` (input.command) reads a file via ``cat``, ``head``, ``tail``,
    ``sed -n '...' FILE``, ``less``, ``type``, ``Get-Content``. Every segment of
    a pipe / ``&&`` / ``;`` chain is inspected; several files in one command
    count once each.
  * ``git show REV:PATH`` is a read of PATH at REV. It is reported separately
    under ``git_show`` (key ``"REV:PATH"`` -> ``{"reads": n}``), counted in
    ``totals.git_show_events``, is NOT a working-tree read (not in
    ``read_events`` / ``repeat_events`` / ``paths``) and is never invalidated.

Write events (invalidate the path's "already read" state)
  * tools ``Edit``, ``Write``, ``NotebookEdit`` (input.file_path)
  * Bash: ``> FILE``, ``>> FILE``, ``tee FILE``, ``sed -i ... FILE``,
    ``git checkout -- FILE``; ``git apply`` invalidates ALL paths
    (conservative). ``python`` heredoc scripts are unknown and do NOT
    invalidate; heredoc bodies (``<<WORD`` / ``<<'WORD'`` / ``<<-WORD`` up to the
    terminator line) are never parsed as shell, so ``>`` inside them is no write.

Path normalization: backslashes -> ``/``; drive paths (``C:/...``) are
lower-cased; leading ``./`` stripped; relative paths stay relative (case kept).

A read is a ``repeat`` when the same normalized path was already read and no
invalidating write happened since the previous read.

Result shape
  * ``skipped_lines``: int
  * ``totals``: ``tool_calls``, ``read_events``, ``repeat_events``,
    ``git_show_events``, ``by_tool`` (tool name -> count of tool_use items)
  * ``paths``: normalized path -> ``reads``, ``repeats``, ``writes``,
    ``first_line_no`` (1-based transcript line of the first read)
  * ``git_show``: see above
  * ``top``: list of ``{"path", "reads", "repeats", ...}`` sorted by repeats
    desc then path asc, limited by ``limit`` (default 15)

CLI: ``python -m governance_tools.repeated_read_report TRANSCRIPT
[--limit N] [--format json|human]``; exit 0; human format prints one line per
top path: ``repeats=<n> reads=<n> path``.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools.repeated_read_report import analyze_transcript

REPO_ROOT = Path(__file__).resolve().parents[1]


def _use(name, **inp):
    return {"type": "tool_use", "id": f"toolu_{name}_{abs(hash(json.dumps(inp, sort_keys=True))) % 10**6}",
            "name": name, "input": inp}


def _asst(*uses):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(uses)}}


def _bash(cmd):
    return _asst(_use("Bash", command=cmd))


def _read(path, **extra):
    return _asst(_use("Read", file_path=path, **extra))


def _write_transcript(tmp_path, entries, raw_lines=None):
    p = tmp_path / "t.jsonl"
    lines = [e if isinstance(e, str) else json.dumps(e) for e in entries]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _run(tmp_path, entries):
    return analyze_transcript(_write_transcript(tmp_path, entries))


def _p(res, key):
    return res["paths"][key]


def test_read_repeat_counted(tmp_path):
    res = _run(tmp_path, [_read("src/a.py"), _read("src/a.py"), _read("src/a.py")])
    assert _p(res, "src/a.py")["reads"] == 3
    assert _p(res, "src/a.py")["repeats"] == 2
    assert res["totals"]["read_events"] == 3
    assert res["totals"]["repeat_events"] == 2
    assert res["totals"]["tool_calls"] == 3
    assert res["totals"]["by_tool"] == {"Read": 3}
    assert res["skipped_lines"] == 0


def test_read_with_offset_limit_is_still_a_read_of_path(tmp_path):
    res = _run(tmp_path, [_read("a.py"), _read("a.py", offset=10, limit=5)])
    assert _p(res, "a.py")["reads"] == 2
    assert _p(res, "a.py")["repeats"] == 1


def test_first_line_no_is_one_based_transcript_line(tmp_path):
    res = _run(tmp_path, [_read("other.py"), "not json", _read("a.py"), _read("a.py")])
    assert _p(res, "a.py")["first_line_no"] == 3
    assert _p(res, "other.py")["first_line_no"] == 1


@pytest.mark.parametrize("cmd", [
    "cat src/a.py",
    "head -n 20 src/a.py",
    "tail -n 5 src/a.py",
    "sed -n '1,40p' src/a.py",
    "less src/a.py",
    "type src/a.py",
    "Get-Content src/a.py",
])
def test_bash_read_forms_are_reads(tmp_path, cmd):
    res = _run(tmp_path, [_bash(cmd), _bash(cmd)])
    assert _p(res, "src/a.py")["reads"] == 2
    assert _p(res, "src/a.py")["repeats"] == 1
    assert res["totals"]["by_tool"] == {"Bash": 2}


def test_bash_and_read_tool_share_path_state(tmp_path):
    res = _run(tmp_path, [_read("src/a.py"), _bash("sed -n '1,10p' src/a.py")])
    assert _p(res, "src/a.py")["reads"] == 2
    assert _p(res, "src/a.py")["repeats"] == 1


def test_quoted_paths(tmp_path):
    res = _run(tmp_path, [
        _bash('cat "dir with space/a.py"'),
        _bash("cat 'dir with space/a.py'"),
        _bash("sed -n '1,5p' 'dir with space/a.py'"),
    ])
    assert _p(res, "dir with space/a.py")["reads"] == 3
    assert _p(res, "dir with space/a.py")["repeats"] == 2


def test_windows_paths_normalized_and_case_insensitive(tmp_path):
    res = _run(tmp_path, [
        _read("E:\\BackUp\\Git_EE\\Repo\\A.py"),
        _bash("cat e:/backup/git_ee/repo/a.py"),
        _bash("Get-Content 'E:\\BackUp\\Git_EE\\Repo\\A.py'"),
    ])
    key = "e:/backup/git_ee/repo/a.py"
    assert list(res["paths"]) == [key]
    assert _p(res, key)["reads"] == 3
    assert _p(res, key)["repeats"] == 2


def test_relative_paths_keep_case_and_strip_dot_slash(tmp_path):
    res = _run(tmp_path, [_bash("cat ./Src/A.py"), _read("Src/A.py"), _read("src/a.py")])
    assert _p(res, "Src/A.py")["reads"] == 2
    assert _p(res, "Src/A.py")["repeats"] == 1
    assert _p(res, "src/a.py")["reads"] == 1
    assert _p(res, "src/a.py")["repeats"] == 0


def test_multiple_files_in_one_command_count_once_each(tmp_path):
    res = _run(tmp_path, [_bash("cat a.py b.py"), _bash("head -n 3 a.py")])
    assert _p(res, "a.py")["reads"] == 2
    assert _p(res, "a.py")["repeats"] == 1
    assert _p(res, "b.py")["reads"] == 1
    assert _p(res, "b.py")["repeats"] == 0
    assert res["totals"]["read_events"] == 3
    assert res["totals"]["repeat_events"] == 1


def test_chained_commands_inspect_every_segment(tmp_path):
    res = _run(tmp_path, [
        _bash("cd repo && cat a.py | head -n 5 && sed -n '1,3p' b.py; tail -n 2 c.py"),
        _bash("cat a.py"),
    ])
    assert _p(res, "a.py")["reads"] == 2
    assert _p(res, "a.py")["repeats"] == 1
    assert _p(res, "b.py")["reads"] == 1
    assert _p(res, "c.py")["reads"] == 1
    # `head -n 5` after a pipe reads stdin, not a file
    assert "5" not in res["paths"]


@pytest.mark.parametrize("writer", [
    _asst(_use("Edit", file_path="a.py", old_string="x", new_string="y")),
    _asst(_use("Write", file_path="a.py", content="z")),
    _asst(_use("NotebookEdit", file_path="a.py", new_source="z")),
])
def test_edit_tools_reset_repeat(tmp_path, writer):
    res = _run(tmp_path, [_read("a.py"), writer, _read("a.py")])
    assert _p(res, "a.py")["reads"] == 2
    assert _p(res, "a.py")["repeats"] == 0
    assert _p(res, "a.py")["writes"] == 1
    assert res["totals"]["repeat_events"] == 0


def test_repeat_resumes_after_post_write_read(tmp_path):
    edit = _asst(_use("Edit", file_path="a.py", old_string="x", new_string="y"))
    res = _run(tmp_path, [_read("a.py"), edit, _read("a.py"), _read("a.py")])
    assert _p(res, "a.py")["reads"] == 3
    assert _p(res, "a.py")["repeats"] == 1


def test_write_to_other_path_does_not_reset(tmp_path):
    edit = _asst(_use("Edit", file_path="b.py", old_string="x", new_string="y"))
    res = _run(tmp_path, [_read("a.py"), edit, _read("a.py")])
    assert _p(res, "a.py")["repeats"] == 1


@pytest.mark.parametrize("cmd", [
    "echo hi > a.py",
    "echo hi >> a.py",
    "echo hi | tee a.py",
    "echo hi | tee -a a.py",
    "sed -i 's/x/y/' a.py",
    "git checkout -- a.py",
])
def test_bash_write_forms_invalidate(tmp_path, cmd):
    res = _run(tmp_path, [_read("a.py"), _bash(cmd), _read("a.py")])
    assert _p(res, "a.py")["repeats"] == 0, cmd
    assert _p(res, "a.py")["writes"] == 1, cmd


def test_git_apply_invalidates_all_paths(tmp_path):
    res = _run(tmp_path, [
        _read("a.py"), _read("b.py"),
        _bash("git apply fix.patch"),
        _read("a.py"), _read("b.py"),
    ])
    assert res["totals"]["repeat_events"] == 0
    assert _p(res, "a.py")["repeats"] == 0
    assert _p(res, "b.py")["repeats"] == 0


def test_python_heredoc_does_not_invalidate(tmp_path):
    script = "python - <<'PY'\nopen('a.py','w').write('x')\nPY"
    res = _run(tmp_path, [_read("a.py"), _bash(script), _read("a.py")])
    assert _p(res, "a.py")["repeats"] == 1
    assert _p(res, "a.py")["writes"] == 0


def test_git_show_reported_separately_and_not_a_working_tree_repeat(tmp_path):
    res = _run(tmp_path, [
        _bash("git show abc123:src/a.py"),
        _bash("git show abc123:src/a.py"),
        _bash("git show def456:src/a.py"),
        _read("src/a.py"),
    ])
    assert res["git_show"]["abc123:src/a.py"]["reads"] == 2
    assert res["git_show"]["def456:src/a.py"]["reads"] == 1
    assert res["totals"]["git_show_events"] == 3
    assert res["totals"]["repeat_events"] == 0
    assert _p(res, "src/a.py")["reads"] == 1
    assert _p(res, "src/a.py")["repeats"] == 0
    assert res["totals"]["read_events"] == 1


def test_git_show_not_invalidated_by_edit(tmp_path):
    edit = _asst(_use("Edit", file_path="src/a.py", old_string="x", new_string="y"))
    res = _run(tmp_path, [_bash("git show HEAD:src/a.py"), edit, _bash("git show HEAD:src/a.py")])
    assert res["git_show"]["HEAD:src/a.py"]["reads"] == 2
    assert res["totals"]["git_show_events"] == 2


def test_corrupt_lines_counted_not_fatal(tmp_path):
    res = _run(tmp_path, [_read("a.py"), "{not json", "", "[1, 2", _read("a.py")])
    assert res["skipped_lines"] >= 2
    assert _p(res, "a.py")["repeats"] == 1


def test_non_assistant_and_tool_result_entries_ignored(tmp_path):
    user = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_use", "id": "x", "name": "Read", "input": {"file_path": "u.py"}}]}}
    result = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "x", "content": "cat secret.py"}]}}
    system = {"type": "system", "content": "cat s.py"}
    text_only = _asst({"type": "text", "text": "cat t.py"})
    res = _run(tmp_path, [user, result, system, text_only, _read("a.py")])
    assert list(res["paths"]) == ["a.py"]
    assert res["totals"]["tool_calls"] == 1
    assert res["totals"]["read_events"] == 1


def test_non_read_bash_commands_are_not_reads(tmp_path):
    res = _run(tmp_path, [_bash("ls -la"), _bash("pytest tests/test_x.py"), _bash("git status")])
    assert res["paths"] == {}
    assert res["totals"]["tool_calls"] == 3
    assert res["totals"]["read_events"] == 0


def test_multiple_tool_uses_in_one_assistant_entry(tmp_path):
    res = _run(tmp_path, [_asst(_use("Read", file_path="a.py"), _use("Read", file_path="a.py"))])
    assert _p(res, "a.py")["repeats"] == 1
    assert res["totals"]["tool_calls"] == 2


def test_top_ordering_and_limit(tmp_path):
    entries = []
    entries += [_read("b.py")] * 3   # repeats 2
    entries += [_read("a.py")] * 3   # repeats 2 (tie -> path asc)
    entries += [_read("c.py")] * 4   # repeats 3
    entries += [_read("d.py")]       # repeats 0
    res = _run(tmp_path, entries)
    assert [t["path"] for t in res["top"]] == ["c.py", "a.py", "b.py", "d.py"]
    assert res["top"][0]["repeats"] == 3
    limited = analyze_transcript(_write_transcript(tmp_path, entries), limit=2)
    assert [t["path"] for t in limited["top"]] == ["c.py", "a.py"]


def test_default_limit_is_15(tmp_path):
    entries = [_read(f"f{i:02d}.py") for i in range(20)]
    res = _run(tmp_path, entries)
    assert len(res["top"]) == 15
    assert len(res["paths"]) == 20


def test_by_tool_counts_all_tool_calls(tmp_path):
    res = _run(tmp_path, [
        _read("a.py"), _bash("cat a.py"), _bash("ls"),
        _asst(_use("Edit", file_path="a.py", old_string="x", new_string="y")),
    ])
    assert res["totals"]["by_tool"] == {"Read": 1, "Bash": 2, "Edit": 1}
    assert res["totals"]["tool_calls"] == 4


def _cli(*args):
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "governance_tools.repeated_read_report", *args],
        cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8",
    )


def test_cli_human_output_and_exit_code(tmp_path):
    p = _write_transcript(tmp_path, [_read("a.py"), _read("a.py"), _read("b.py")])
    proc = _cli(str(p), "--format", "human")
    assert proc.returncode == 0, proc.stderr
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert any(ln.strip() == "repeats=1 reads=2 a.py" or ln.strip().endswith("repeats=1 reads=2 a.py")
               for ln in lines), proc.stdout
    assert any("repeats=0 reads=1 b.py" in ln for ln in lines), proc.stdout


def test_cli_json_default_and_limit(tmp_path):
    p = _write_transcript(tmp_path, [_read("a.py"), _read("a.py"), _read("b.py"), _read("b.py"), _read("c.py")])
    proc = _cli(str(p), "--limit", "1")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert len(data["top"]) == 1
    assert data["totals"]["repeat_events"] == 2


def test_cli_corrupt_lines_still_exit_zero(tmp_path):
    p = _write_transcript(tmp_path, [_read("a.py"), "garbage"])
    proc = _cli(str(p), "--format", "json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["skipped_lines"] == 1


# Added after the W10 independent review (2026-12-10).
def test_python_heredoc_with_redirect_like_text_does_not_invalidate(tmp_path):
    script = "python - <<'PY'\nx > y.py\nprint(1) >> a.py\nPY"
    res = _run(tmp_path, [_read("a.py"), _read("y.py"), _bash(script), _read("a.py"), _read("y.py")])
    assert _p(res, "a.py")["repeats"] == 1 and _p(res, "a.py")["writes"] == 0
    assert _p(res, "y.py")["repeats"] == 1 and _p(res, "y.py")["writes"] == 0


def test_command_after_heredoc_terminator_is_still_parsed(tmp_path):
    script = "cat > /dev/null <<EOF\nignored > b.py\nEOF\necho hi > a.py"
    res = _run(tmp_path, [_read("a.py"), _bash(script), _read("a.py")])
    assert _p(res, "a.py")["repeats"] == 0 and _p(res, "a.py")["writes"] == 1


def test_invalid_utf8_line_is_skipped_and_later_lines_still_count(tmp_path):
    p = tmp_path / "t.jsonl"
    good = json.dumps(_read("a.py")).encode("utf-8")
    p.write_bytes(good + b"\n" + b"\xff\xfe{\"bad\": 1}\n" + good + b"\n")
    res = analyze_transcript(p)
    assert res["skipped_lines"] == 1
    assert _p(res, "a.py")["repeats"] == 1


# Added after the W10 run-5 independent review (2026-12-10).
def test_deeply_nested_json_line_is_skipped_not_fatal(tmp_path):
    res = _run(tmp_path, [_read("a.py"), "[" * 100000, _read("a.py")])
    assert res["skipped_lines"] == 1
    assert _p(res, "a.py")["repeats"] == 1


@pytest.mark.parametrize("suffix", ["2>&1", "2>/dev/null", "&>/dev/null", "1>&2", ">/dev/null 2>&1"])
def test_fd_redirections_create_no_phantom_reads(tmp_path, suffix):
    # Independent review 2026-12-10: "cat a.py 2>&1" counted "2", ">&", "1" as files.
    res = _run(tmp_path, [_bash(f"cat a.py {suffix}"), _bash(f"cat a.py {suffix}")])
    assert set(res["paths"]) <= {"a.py", "/dev/null"}
    assert _p(res, "a.py")["repeats"] == 1
    assert "/dev/null" not in res["paths"] or res["paths"]["/dev/null"]["reads"] == 0


@pytest.mark.parametrize("cmd", ["cat 2 >out.txt", "cat 2 2>/dev/null"])
def test_digit_filename_before_spaced_redirect_is_still_read(tmp_path, cmd):
    res = _run(tmp_path, [_bash(cmd), _bash(cmd)])
    assert _p(res, "2")["repeats"] == 1


def test_noclobber_redirect_is_a_write_not_a_read(tmp_path):
    res = _run(tmp_path, [_read("f.txt"), _bash("cat a.py >| f.txt"), _read("f.txt")])
    assert "|" not in res["paths"] and ">|" not in res["paths"]
    assert _p(res, "f.txt")["writes"] == 1 and _p(res, "f.txt")["repeats"] == 0


def test_quoted_heredoc_marker_is_not_a_heredoc(tmp_path):
    res = _run(tmp_path, [_read("a.py"), _bash("echo '<<EOF'\ncat a.py")])
    assert _p(res, "a.py")["repeats"] == 1


def test_cost_usage_and_polling_turns(tmp_path):
    usage = {"input_tokens": 10, "cache_creation_input_tokens": 2,
             "cache_read_input_tokens": 30, "output_tokens": 4}
    def entry(mid, day, sidechain, *items):
        return {"type": "assistant", "timestamp": day, "isSidechain": sidechain,
                "message": {"id": mid, "model": "model-a", "usage": usage,
                            "content": list(items)}}
    wait = _use("Bash", command="gh run watch 123", run_in_background=True)
    entries = [entry("a", "2026-12-01T00:00:00Z", False, wait),
               entry("a", "2026-12-01T00:00:01Z", False, _use("Bash", command="sleep 5")),
               entry("b", "2026-12-02T00:00:00Z", True, _use("Bash", command="gh pr checks 1"),
                     _use("Bash", command="gh pr create")),
               entry(None, "2026-12-02T00:00:00Z", False, _use("Bash", command="sleep 5; pytest")),
               entry(None, "2026-12-02T00:00:00Z", False, _use("Bash", command="while true; do sleep 5; done"))]
    result = _run(tmp_path, entries)
    assert result["usage"]["overall"]["calls"] == 4
    assert result["usage"]["overall"]["input_tokens"] == 40
    assert result["usage"]["controller"]["calls"] == 3
    assert result["usage"]["worker"]["calls"] == 1
    assert result["usage"]["usage_without_message_id"] == 2
    assert result["usage"]["by_model"]["model-a"]["calls"] == 4
    assert result["usage"]["by_day"]["2026-12-01"]["calls"] == 1
    assert result["usage"]["by_day"]["2026-12-02"]["calls"] == 3
    assert result["ci_wait"] == {"tool_calls": 4, "pure_tool_calls": 4, "mixed_tool_calls": 0, "unparsed_tool_calls": 0,
                                 "run_in_background": 1, "polling_turns": 2}
    assert set(("skipped_lines", "totals", "paths", "git_show", "top")) <= result.keys()
    assert result["unattributed"]


@pytest.mark.parametrize("command", ["gh run view 10", "gh run list --limit 3", "gh pr view 2",
                                     "python -m governance_tools.t0_delivery_status watch --pr 2"])
def test_more_ci_wait_forms(tmp_path, command):
    assert _run(tmp_path, [_bash(command)])["ci_wait"]["tool_calls"] == 1


@pytest.mark.parametrize("command", [
    "cd E:/x/agf-r327 && gh pr checks 524 --watch --interval 30 > E:/tmp/checks.txt 2>&1; echo done",
    "cd E:/x && timeout 60 gh pr view 539 --json headRefOid,mergeStateStatus --jq '.headRefOid'",
    '''cd E:/x && for i in $(seq 1 12); do R=$(timeout 30 gh run list --commit abc --json databaseId --jq '.[0].databaseId' 2>/dev/null | head -1); [ -n "$R" ] && break; sleep 10; done; echo run=$R''',
    "cd ../agf-s3b && python -X utf8 -m governance_tools.t0_delivery_status watch owner/repo 123 abc E:/tmp/w.log 2>&1 | tail -2",
])
def test_real_ci_wait_commands_are_pure(tmp_path, command):
    counts = _run(tmp_path, [_bash(command)])["ci_wait"]
    assert counts["pure_tool_calls"] == counts["tool_calls"] == 1
    assert counts["mixed_tool_calls"] == 0


@pytest.mark.parametrize("command", ["git push && gh pr checks 1", "gh pr merge 1 && gh pr view 1"])
def test_ci_wait_mixed_with_real_work(tmp_path, command):
    counts = _run(tmp_path, [_bash(command)])["ci_wait"]
    assert counts["mixed_tool_calls"] == 1
    assert counts["tool_calls"] == counts["pure_tool_calls"] == counts["polling_turns"] == 0


def test_ci_wait_ignores_heredoc_body(tmp_path):
    command = "cat > f.md <<'EOF'\ngh pr view 5\nEOF"
    counts = _run(tmp_path, [_bash(command)])["ci_wait"]
    assert counts["mixed_tool_calls"] == counts["unparsed_tool_calls"] == counts["tool_calls"] == 0
    command += "\ngh pr checks 5"
    assert _run(tmp_path, [_bash(command)])["ci_wait"]["mixed_tool_calls"] == 1


def test_ci_wait_quoted_operators_and_unparsed(tmp_path):
    command = "gh pr view 522 --json a,b --jq '.a,(.comments|length)'; git for-each-ref --sort=-committerdate refs/heads"
    assert _run(tmp_path, [_bash(command)])["ci_wait"]["mixed_tool_calls"] == 1
    counts = _run(tmp_path, [_bash('gh pr view 522 --jq "unterminated')])["ci_wait"]
    assert counts["unparsed_tool_calls"] == 1
    assert counts["tool_calls"] == counts["mixed_tool_calls"] == counts["polling_turns"] == 0


def test_ci_wait_echo_output_is_work_but_wait_output_is_not(tmp_path):
    commands = ["gh pr checks 1; echo data > important.txt",
                "gh pr checks 1; printf data > important.txt",
                "gh pr checks 1 --watch > checks.txt 2>&1; echo done > /dev/null"]
    counts = _run(tmp_path, [_bash(command) for command in commands])["ci_wait"]
    assert counts["mixed_tool_calls"] == 2
    assert counts["pure_tool_calls"] == 1


def test_ci_wait_neutral_filter_redirect_is_work(tmp_path):
    counts = _run(tmp_path, [_bash("gh pr checks 1; head -1 source > important.txt")])["ci_wait"]
    assert counts["mixed_tool_calls"] == 1 and counts["pure_tool_calls"] == 0


@pytest.mark.parametrize("command", ["gh pr checks 1; echo `git push`",
                                     'gh pr checks 1; echo "`git push`"'])
def test_ci_wait_backtick_substitution_is_unparsed(tmp_path, command):
    counts = _run(tmp_path, [_bash(command)])["ci_wait"]
    assert counts["unparsed_tool_calls"] == 1 and counts["pure_tool_calls"] == 0


def test_ci_wait_deep_substitution_is_unparsed(tmp_path):
    command = "gh pr view 1; " + "$(" * 1100 + "echo x" + ")" * 1100
    counts = _run(tmp_path, [_bash(command)])["ci_wait"]
    assert counts["unparsed_tool_calls"] == 1
    assert counts["tool_calls"] == 0


@pytest.mark.parametrize("values", [
    {"input_tokens": -1, "cached_input_tokens": 0, "output_tokens": 1},
    {"input_tokens": 1, "cached_input_tokens": 2, "output_tokens": 1},
    {"input_tokens": True, "cached_input_tokens": 0, "output_tokens": 1},
    {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": "1"},
    {"input_tokens": 1, "cached_input_tokens": 0},
])
def test_codex_invalid_native_usage_is_unknown(tmp_path, values):
    transcript = _write_transcript(tmp_path, [])
    rollout = tmp_path / "rollout.jsonl"
    rows = [{"type": "session_meta", "payload": {"id": "s", "source": "exec"}},
            {"type": "turn_context", "payload": {"model": "test"}},
            {"type": "token_usage_record", "payload": {"thread_id": "s", "thread_token_usage": {
                "reasoning_output_tokens": 0, "total_tokens": 2, **values}}}]
    rollout.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    report = analyze_transcript(transcript, codex_rollouts=[rollout])["codex_workers"]
    assert report["files"][0]["usage"] == "UNKNOWN"
    assert report["files"][0]["reason"]
    assert all(value is None for value in report["totals"].values())


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens"])
@pytest.mark.parametrize("damage", ["missing", None, "2", 2.5, True, -1])
@pytest.mark.parametrize("directory", [False, True])
def test_codex_legacy_missing_io_poison_file_and_total(tmp_path, field, damage, directory):
    transcript = _write_transcript(tmp_path, [])
    rollouts = tmp_path / "rollouts"
    rollouts.mkdir()
    usage = {"input_tokens": 120, "cached_input_tokens": 3, "output_tokens": 2,
             "reasoning_output_tokens": 0, "total_tokens": 122}
    header = [{"type": "session_meta", "payload": {"id": "s", "source": "exec"}},
              {"type": "turn_context", "payload": {"model": "test"}}]
    def write(path, values):
        rows = [*header, {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": values}}}]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    known = tmp_path / "known.jsonl"
    write(known, usage)
    if damage == "missing":
        del usage[field]
    else:
        usage[field] = damage
    damaged = rollouts / "damaged.jsonl"
    write(damaged, usage)
    report = analyze_transcript(transcript, codex_rollouts=[known, rollouts if directory else damaged])["codex_workers"]
    assert report["files"][0]["usage"]["output_tokens"] == 2
    assert report["files"][1]["usage"] == "UNKNOWN"
    assert report["files"][1]["reason"]
    assert all(value is None for value in report["totals"].values())


def test_conflicting_usage_counts_each_id_once_and_keeps_first(tmp_path):
    def entry(mid, tokens):
        return {"type": "assistant", "message": {"id": mid, "usage": {"input_tokens": tokens}, "content": []}}
    usage = _run(tmp_path, [entry("a", 1), entry("a", 2), entry("a", 3),
                            entry("b", 4), entry("b", 4)])["usage"]
    assert usage["overall"]["input_tokens"] == 5
    assert usage["overall"]["calls"] == 2
    assert usage["usage_conflicting_message_ids"] == 1


def test_codex_rollout_and_cli_formats(tmp_path):
    transcript = _write_transcript(tmp_path, [_read("a"), _read("a")])
    rollout = tmp_path / "rollout.jsonl"
    empty = tmp_path / "empty.jsonl"
    def row(amount):
        return {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
            "input_tokens": amount, "cached_input_tokens": 3, "output_tokens": 2,
            "reasoning_output_tokens": 0, "total_tokens": amount + 2}}}}
    rows = [{"type": "session_meta", "payload": {"id": "s", "source": "exec"}},
            {"type": "turn_context", "payload": {"model": "test"}}, row(5), row(10)]
    rollout.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
    empty.write_text('{}\n', encoding="utf-8")
    args = (str(transcript), "--codex-rollout", str(rollout), "--codex-rollout", str(empty))
    proc = _cli(*args, "--format", "json")
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)["codex_workers"]
    assert data["files"][0]["usage"] == {"input_tokens": 10, "cached_input_tokens": 3,
                                        "output_tokens": 2, "uncached_input_tokens": 7}
    assert all(value is None for value in data["totals"].values())
    assert data["files"][1]["usage"] == "UNKNOWN"
    human = _cli(*args, "--format", "human")
    assert human.returncode == 0, human.stderr
    assert "Cost hotspots" in human.stdout and "repeats=1 reads=2 a" in human.stdout


def test_ci_wait_unquoted_heredoc_substitution_is_unparsed():
    from governance_tools.repeated_read_report import _ci_wait

    assert _ci_wait("gh pr checks 1; cat <<EOF\n$(git push)\nEOF") == "unparsed"
    assert _ci_wait("gh pr checks 1; cat <<EOF\n`git push`\nEOF") == "unparsed"
    # A quoted delimiter does not expand, and a plain unquoted body is only text.
    # (`cat` itself is work, so these are mixed rather than unparsed.)
    assert _ci_wait("gh pr checks 1; cat <<'EOF'\n$(git push)\nEOF") == "mixed"
    assert _ci_wait("gh pr checks 1; cat <<EOF\nplain text\nEOF") == "mixed"


def test_ci_wait_process_substitution_is_unparsed():
    from governance_tools.repeated_read_report import _ci_wait

    assert _ci_wait("gh pr checks 1; echo <(git push)") == "unparsed"
    assert _ci_wait('gh pr checks 1; echo "x" >(git push)') == "unparsed"
    assert _ci_wait("gh pr checks 1; echo '<(not run)'") == "pure"


def test_ci_wait_web_view_is_not_a_wait():
    from governance_tools.repeated_read_report import _ci_wait

    assert _ci_wait("gh pr view 1 --web") is None
    assert _ci_wait("gh pr view 1 --json state") == "pure"
