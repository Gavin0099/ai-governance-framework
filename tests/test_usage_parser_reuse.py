"""B01/B02: C01 regression examples and controls for the existing G4 parsers.

Expected values are fixed by the owner's C01 report, not another token counter.
Both consumers must use G4; replayed cumulative snapshots are never increments.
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
                                    "missing_legacy_field", "invalid_native", "no_identity",
                                    "legacy_non_object_after_known"])
def test_codex_ambiguous_or_missing_usage_stays_unknown(tmp_path, damage, capsys, monkeypatch):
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
    elif damage == "missing_legacy_field":
        row = _legacy()
        del row["payload"]["info"]["total_token_usage"]["output_tokens"]
        rows.append(row)
    elif damage == "invalid_native":
        row = _native()
        row["payload"]["thread_token_usage"]["input_tokens"] = True
        rows.append(row)
    elif damage == "no_identity":
        rows = [_native()]
    elif damage == "legacy_non_object_after_known":
        row = _legacy()
        row["payload"]["info"]["total_token_usage"] = None
        rows.extend([_legacy(), row])
    path = _write(tmp_path / "codex.jsonl", rows)
    summary = _parse_codex_jsonl(path)
    assert summary["prompt_tokens"] is None
    assert summary["completion_tokens"] is None
    assert summary["visible_io_token_sum"] is None
    assert all(value is None for value in _report(tmp_path, [path])["totals"].values())
    monkeypatch.setenv("CODEBURN_SHOW_VISIBLE_IO_SUM", "1")
    display("s", summary, None)
    assert "UNKNOWN" in capsys.readouterr().out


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
