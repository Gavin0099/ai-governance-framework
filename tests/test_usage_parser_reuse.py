"""B01/B02: C01 regression examples and controls for the existing G4 parsers.

Expected values are fixed by the owner's C01 report, not another token counter.
CodeBurn and the Codex report use G4; repeated-read Claude stays unchanged.
"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from codeburn.phase1.codeburn_session_display import (
    _detect_provider, _ingest_into_persistent_db,
    _parse_claude_jsonl, _parse_codex_jsonl, display,
)
from governance_tools.repeated_read_report import analyze_transcript
from scripts.g4_work_item_observer import parse_claude_transcripts, parse_codex_rollout_dirs


def _write(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _usage(inp=150, out=15):
    return dict(input_tokens=inp, cached_input_tokens=40, output_tokens=out,
                reasoning_output_tokens=0, total_tokens=inp + out)


def _header(sid="child"):
    return [{"type": "session_meta", "payload": {"id": sid, "source": "exec"}},
            {"type": "turn_context", "payload": {"model": "test"}}]


def _native(sid="child", inp=150, out=15):
    return {"type": "token_usage_record", "payload": {
        "session_id": "parent", "thread_id": sid, "thread_token_usage": _usage(inp, out)}}


def _legacy():
    return {"type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": _usage(100, 10), "last_token_usage": _usage(100, 10)}}}


def _claude(mid="a", out=1731, sid="claude"):
    return {"type": "assistant", "sessionId": sid, "message": {"id": mid, "usage": {
        "input_tokens": 10, "cache_creation_input_tokens": 2,
        "cache_read_input_tokens": 3, "output_tokens": out}}}


def _report(tmp_path, paths):
    transcript = _write(tmp_path / "controller.jsonl", [])
    return analyze_transcript(transcript, codex_rollouts=paths)["codex_workers"]


def test_c01_repeated_report_uses_native_cumulative_165(tmp_path):
    path = _write(tmp_path / "codex.jsonl", [*_header(), _legacy(), _native()])
    assert parse_codex_rollout_dirs([path])["known_totals"]["total_tokens"] == 165
    report = _report(tmp_path, [path])
    assert report["totals"]["input_tokens"] == 150
    assert report["totals"]["output_tokens"] == 15


def test_c01_codeburn_uses_native_cumulative_165(tmp_path):
    path = _write(tmp_path / "codex.jsonl", [*_header(), _legacy(), _native()])
    summary = _parse_codex_jsonl(path)
    assert summary["prompt_tokens"] == 150
    assert summary["completion_tokens"] == 15
    assert summary["visible_io_token_sum"] == 165


def test_c01_claude_duplicate_message_12540_becomes_10809(tmp_path):
    path = _write(tmp_path / "claude.jsonl", [_claude(), _claude(), _claude("b", 9078)])
    assert parse_claude_transcripts([path], expected_session_ids={"claude"})["usage"]["output_tokens"] == 10809
    summary = _parse_claude_jsonl(path)
    assert summary["completion_tokens"] == 10809
    assert summary["turns"] == 2


def test_replay_and_resumed_files_count_one_session_once(tmp_path):
    first = _write(tmp_path / "first.jsonl", [*_header(), _legacy(), _native(), _native()])
    resumed = _write(tmp_path / "resumed.jsonl", [*_header(), _native(), _legacy()])
    report = _report(tmp_path, [first, first, resumed])
    assert report["totals"]["input_tokens"] == 150
    assert report["totals"]["output_tokens"] == 15
    assert _parse_codex_jsonl(first)["visible_io_token_sum"] == 165


def test_native_only_is_detected_as_codex(tmp_path):
    path = _write(tmp_path / "native.jsonl", [*_header(), _native()])
    assert _detect_provider(path) == "codex"
    assert _parse_codex_jsonl(path)["visible_io_token_sum"] == 165


@pytest.mark.parametrize("damage", ["no_usage", "last_only", "foreign_thread", "inherited_legacy",
                                    "invalid_native", "no_identity"])
def test_codex_unknown_and_partial_usage_remain_distinct(tmp_path, damage, capsys, monkeypatch):
    rows = _header()
    if damage == "last_only":
        row = _legacy()
        del row["payload"]["info"]["total_token_usage"]
        rows.append(row)
    elif damage == "foreign_thread":
        rows.extend([_native("parent"), _native()])
    elif damage == "inherited_legacy":
        row = _legacy()
        row["payload"]["info"]["total_token_usage"] = _usage(1000, 100)
        rows.extend([row, _native()])
    elif damage == "invalid_native":
        row = _native()
        row["payload"]["thread_token_usage"]["input_tokens"] = True
        rows.append(row)
    elif damage == "no_identity":
        rows = [_native()]
    path = _write(tmp_path / "codex.jsonl", rows)
    summary = _parse_codex_jsonl(path)
    if damage in {"foreign_thread", "inherited_legacy"}:
        assert summary["prompt_tokens"] == (150 if damage == "foreign_thread" else 1000)
        assert summary["completion_tokens"] == (15 if damage == "foreign_thread" else 100)
        assert summary["usage_incomplete"] is True
    else:
        assert summary["prompt_tokens"] is None
        assert summary["completion_tokens"] is None
        assert summary["visible_io_token_sum"] is None
    assert all(value is None for value in _report(tmp_path, [path])["totals"].values())
    monkeypatch.setenv("CODEBURN_SHOW_VISIBLE_IO_SUM", "1")
    display("s", summary, None)
    assert ("不完整" if damage in {"foreign_thread", "inherited_legacy"} else "UNKNOWN") in capsys.readouterr().out


def test_known_plus_unknown_codex_file_does_not_publish_partial_total(tmp_path):
    known = _write(tmp_path / "known.jsonl", [*_header(), _native()])
    missing = _write(tmp_path / "missing.jsonl", _header("missing"))
    report = _report(tmp_path, [known, missing])
    assert all(value is None for value in report["totals"].values())
    assert report["files"][0]["usage"]["input_tokens"] == 150
    assert report["files"][1]["usage"] == "UNKNOWN"


def test_claude_final_snapshot_and_same_id_in_distinct_sessions(tmp_path):
    path = _write(tmp_path / "claude.jsonl", [
        _claude(out=1), _claude(out=5), _claude(out=5), _claude(out=7, sid="other")])
    summary = _parse_claude_jsonl(path)
    assert summary["completion_tokens"] == 12
    assert summary["turns"] == 2


@pytest.mark.parametrize("damage", ["missing_output", "missing_id", "invalid", "no_rows"])
def test_claude_unknown_is_not_zero(tmp_path, damage, capsys):
    row = _claude()
    if damage == "missing_output":
        del row["message"]["usage"]["output_tokens"]
    elif damage == "missing_id":
        del row["message"]["id"]
    elif damage == "invalid":
        row["message"]["usage"]["output_tokens"] = -1
    path = _write(tmp_path / "claude.jsonl", [] if damage == "no_rows" else [row])
    summary = _parse_claude_jsonl(path)
    assert summary["completion_tokens"] is None
    display("s", summary, None)
    assert "UNKNOWN" in capsys.readouterr().out


def test_existing_claude_fixture_output_is_10809():
    path = Path(__file__).parent / "fixtures/claude_subagents/parent.jsonl"
    assert _parse_claude_jsonl(path)["completion_tokens"] == 10809


def test_valid_zero_is_distinct_from_unknown(tmp_path):
    row = _native(inp=0, out=0)
    row["payload"]["thread_token_usage"]["cached_input_tokens"] = 0
    path = _write(tmp_path / "codex.jsonl", [*_header(), row])
    assert _parse_codex_jsonl(path)["visible_io_token_sum"] == 0
    assert all(value == 0 for value in _report(tmp_path, [path])["totals"].values())
    claude = _claude(out=0)
    claude["message"]["usage"] = dict.fromkeys(claude["message"]["usage"], 0)
    path = _write(tmp_path / "claude.jsonl", [claude])
    assert _parse_claude_jsonl(path)["completion_tokens"] == 0


def test_unknown_usage_does_not_enter_persistent_db(tmp_path):
    row = _claude()
    del row["message"]["usage"]["output_tokens"]
    path = _write(tmp_path / "claude.jsonl", [row])
    with sqlite3.connect(":memory:") as conn:
        _ingest_into_persistent_db(conn, "claude", _parse_claude_jsonl(path))
        assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_documented_direct_script_works_outside_repo_without_db(tmp_path, provider):
    rows = [*_header(), _native()] if provider == "codex" else [_claude(), _claude()]
    path = _write(tmp_path / f"{provider}.jsonl", rows)
    script = Path(__file__).resolve().parents[1] / "codeburn/phase1/codeburn_session_display.py"
    env = dict(os.environ, CODEBURN_DB=str(tmp_path / "must-not-create.db"))
    proc = subprocess.run([sys.executable, "-I", "-X", "utf8", str(script),
                           "--transcript", str(path), "--no-db"],
                          cwd=tmp_path, env=env, capture_output=True, text=True,
                          encoding="utf-8", check=False)
    assert proc.returncode == 0, proc.stderr
    assert f"provider : {provider}" in proc.stdout
    assert ("150  tokens" if provider == "codex" else "1,731  tokens") in proc.stdout
    assert not (tmp_path / "must-not-create.db").exists()


def test_rate_and_timestamp_metadata_survive_shared_parser(tmp_path):
    row = _legacy()
    row["timestamp"] = "2026-12-22T01:02:03Z"
    row["payload"]["rate_limits"] = {"used_percent": 42, "resets_at": "2026-12-22T02:00:00Z"}
    native = _native()
    native["timestamp"] = "2026-12-22T01:02:04Z"
    path = _write(tmp_path / "codex.jsonl", [*_header(), row, native])
    summary = _parse_codex_jsonl(path)
    assert summary["visible_io_token_sum"] == 165
    assert summary["first_ts"] == "2026-12-22T01:02:03Z"
    assert summary["last_ts"] == "2026-12-22T01:02:04Z"
    assert summary["rate_used_pct"] == 42
    assert summary["rate_resets_at"] == "2026-12-22T02:00:00Z"


def test_null_legacy_event_does_not_change_known_usage(tmp_path):
    extra = _legacy()
    extra["payload"]["info"]["total_token_usage"] = None
    path = _write(tmp_path / "codex.jsonl", [*_header(), _legacy(), extra])
    parsed = parse_codex_rollout_dirs([path])
    assert parsed["parsed_files_valid"] is True
    assert parsed["known_totals"]["total_tokens"] == 110
    summary = _parse_codex_jsonl(path)
    assert summary["visible_io_token_sum"] == 110
    assert summary["turns"] == 1
    assert summary["usage_incomplete"] is False
    assert _report(tmp_path, [path])["totals"]["output_tokens"] == 10


@pytest.mark.parametrize("field,expected", [
    ("input_tokens", (0, 10)), ("output_tokens", (100, 0)),
    ("cached_input_tokens", (100, 10)), ("reasoning_output_tokens", (100, 10)),
    ("total_tokens", (100, 10)),
])
def test_legacy_missing_fields_preserve_g4_but_adapters_retain_unknown(tmp_path, field, expected):
    row = _legacy()
    del row["payload"]["info"]["total_token_usage"][field]
    path = _write(tmp_path / "codex.jsonl", [*_header(), row])
    parsed = parse_codex_rollout_dirs([path])
    assert parsed["parsed_files_valid"] is True
    assert (parsed["known_totals"]["input_tokens"], parsed["known_totals"]["output_tokens"]) == expected
    summary = _parse_codex_jsonl(path)
    if field in {"input_tokens", "output_tokens"}:
        assert (summary["prompt_tokens"], summary["completion_tokens"]) == (
            (None, 10) if field == "input_tokens" else (100, None))
        assert summary["visible_io_token_sum"] is None
        assert summary["usage_incomplete"] is True
        report = _report(tmp_path, [path])
        assert report["files"][0]["usage"] == "UNKNOWN"
        assert all(value is None for value in report["totals"].values())
    else:
        assert (summary["prompt_tokens"], summary["completion_tokens"]) == expected
        assert summary["visible_io_token_sum"] == sum(expected)
        assert _report(tmp_path, [path])["totals"]["output_tokens"] == expected[1]


@pytest.mark.parametrize("complete", ["legacy", "native"])
@pytest.mark.parametrize("incomplete_first", [True, False])
def test_legacy_gap_is_not_cleared_by_complete_cumulative_event(tmp_path, complete, incomplete_first):
    damaged = _legacy()
    damaged["payload"]["info"]["total_token_usage"]["output_tokens"] = None
    good = _native() if complete == "native" else _legacy()
    rows = [damaged, good] if incomplete_first else [good, damaged]
    path = _write(tmp_path / "codex.jsonl", [*_header(), *rows])
    summary = _parse_codex_jsonl(path)
    assert summary["prompt_tokens"] == (150 if complete == "native" else 100)
    assert summary["completion_tokens"] is None
    assert summary["visible_io_token_sum"] is None
    assert summary["usage_incomplete"] is True
    assert summary["visible_io_missing_field_reason"] == "legacy_cumulative_usage_missing_or_invalid:output_tokens"
    report = _report(tmp_path, [path])
    assert report["files"][0]["usage"] == "UNKNOWN"
    assert all(value is None for value in report["totals"].values())


def test_only_null_legacy_events_are_unknown(tmp_path):
    row = _legacy()
    row["payload"]["info"]["total_token_usage"] = None
    path = _write(tmp_path / "codex.jsonl", [*_header(), row])
    assert _parse_codex_jsonl(path)["visible_io_token_sum"] is None


def test_claude_known_usage_survives_ambiguous_row_and_decreasing_replay(tmp_path, capsys):
    unknown = _claude(mid="unattributed", out=100)
    del unknown["sessionId"]
    path = _write(tmp_path / "claude.jsonl", [_claude(out=5), _claude(out=1),
                                               _claude(out=7, sid="other"), unknown])
    summary = _parse_claude_jsonl(path)
    assert summary["completion_tokens"] == 12
    assert summary["usage_incomplete"] is True
    display("s", summary, None)
    assert "不完整" in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["unknown", "partial"])
def test_rolling_window_discloses_current_session_gap(tmp_path, capsys, monkeypatch, kind):
    import codeburn.phase1.codeburn_session_display as module
    rows = [_claude(out=5), _claude(out=1)] if kind == "partial" else [_claude()]
    if kind == "unknown":
        del rows[0]["message"]["usage"]["output_tokens"]
    path = _write(tmp_path / "claude.jsonl", rows)
    summary = _parse_claude_jsonl(path)
    monkeypatch.setattr(module, "_read_session_pct", lambda: None)
    with module._ensure_db(tmp_path / "window.db") as conn:
        display("s", summary, conn)
        text = capsys.readouterr().out
        assert "last 5h" in text and "last 7d" in text
        assert ("未計入" if kind == "unknown" else "下限") in text


@pytest.mark.parametrize("mode", ["help", "claude", "codex", "stdin"])
def test_codeburn_only_copy_starts_and_reports_framework_dependency(tmp_path, mode):
    import shutil
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / "codeburn", tmp_path / "codeburn", ignore=shutil.ignore_patterns("__pycache__"))
    script = tmp_path / "codeburn/phase1/codeburn_session_display.py"
    path = _write(tmp_path / "session.jsonl", [*_header(), _native()] if mode == "codex" else [_claude()])
    args = ["--help"] if mode == "help" else (["--no-db"] if mode == "stdin" else ["--transcript", str(path), "--no-db"])
    proc = subprocess.run([sys.executable, "-I", "-X", "utf8", str(script), *args],
                          input=json.dumps({"transcript_path": str(path), "session_id": "s"}),
                          cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    if mode != "help":
        assert "UNKNOWN" in proc.stdout
        assert "完整 framework checkout" in proc.stderr


def test_no_rollouts_keeps_integer_zero_totals(tmp_path):
    totals = _report(tmp_path, [])["totals"]
    assert totals and all(type(value) is int and value == 0 for value in totals.values())



def test_repeated_codex_calls_public_parser_per_file_and_for_total(tmp_path, monkeypatch):
    import governance_tools.repeated_read_report as module
    first = _write(tmp_path / "first.jsonl", [*_header(), _native()])
    resumed = _write(tmp_path / "resumed.jsonl", [*_header(), _native(inp=200, out=20)])
    calls = []
    def parse(paths):
        calls.append(paths)
        return parse_codex_rollout_dirs(paths)
    monkeypatch.setattr(module, "parse_codex_rollout_dirs", parse)
    workers = _report(tmp_path, [first, resumed])
    assert calls == [[first], [resumed], [first, resumed]]
    assert workers["totals"]["input_tokens"] == 200
    assert [row["usage"]["output_tokens"] for row in workers["files"]] == [15, 20]


def test_forked_threads_are_not_conflated_with_parent(tmp_path):
    parent = _write(tmp_path / "parent.jsonl", [*_header("parent"), _native("parent")])
    child = _write(tmp_path / "child.jsonl", [*_header(), _native()])
    assert _report(tmp_path, [parent, child])["totals"]["input_tokens"] == 300
    assert _parse_codex_jsonl(child)["visible_io_token_sum"] == 165


def test_repeated_codex_directory_keeps_g4_directory_support(tmp_path):
    directory = tmp_path / "rollouts"
    directory.mkdir()
    _write(directory / "first.jsonl", [*_header(), _native()])
    _write(directory / "resumed.jsonl", [*_header(), _native(inp=200, out=20)])
    workers = _report(tmp_path, [directory])
    assert workers["files"][0]["usage"]["input_tokens"] == 200
    assert workers["totals"]["input_tokens"] == 200
