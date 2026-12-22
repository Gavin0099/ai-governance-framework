from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
from datetime import datetime, timezone

import pytest

from codeburn.phase1.codeburn_session_display import _fmt, _parse_codex_jsonl, display


def _write_codex_jsonl(path: Path, *, input_tokens, output_tokens) -> None:
    record = {
        "timestamp": "2026-06-05T00:00:00.000Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                },
                "total_token_usage": {
                    "input_tokens": input_tokens,
                    "cached_input_tokens": 0,
                    "output_tokens": output_tokens,
                    "reasoning_output_tokens": 0,
                    "total_tokens": input_tokens + output_tokens if output_tokens is not None else None,
                },
            },
        },
    }
    rows = [{"type": "session_meta", "payload": {"id": "s", "source": "exec"}},
            {"type": "turn_context", "payload": {"model": "test"}}, record]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_codex_session_display_hides_visible_io_sum_by_default(
    tmp_path,
    capsys,
    monkeypatch,
):
    transcript = tmp_path / "codex.jsonl"
    _write_codex_jsonl(transcript, input_tokens=120, output_tokens=30)
    monkeypatch.delenv("CODEBURN_SHOW_VISIBLE_IO_SUM", raising=False)

    summary = _parse_codex_jsonl(transcript)
    display("codex-session", summary)

    captured = capsys.readouterr()
    assert summary["visible_io_token_sum"] == 150
    assert "可見 I/O token 加總" not in captured.out
    assert "單一 transcript/session" not in captured.out


def test_codex_session_display_shows_visible_io_sum_when_env_enabled(
    tmp_path,
    capsys,
    monkeypatch,
):
    transcript = tmp_path / "codex.jsonl"
    _write_codex_jsonl(transcript, input_tokens=120, output_tokens=30)
    monkeypatch.setenv("CODEBURN_SHOW_VISIBLE_IO_SUM", "1")

    summary = _parse_codex_jsonl(transcript)
    display("codex-session", summary)

    captured = capsys.readouterr()
    assert "範圍: 單一 transcript/session，不是全部 run 總和" in captured.out
    assert "回合數: 1" in captured.out
    assert "輸入: 120 tokens (重建值)" in captured.out
    assert "輸出: 30 tokens (重建值)" in captured.out
    assert "可見 I/O token 加總: 150 | Class C 觀測值" in captured.out
    assert "不是帳單真值 | 不是效率指標 | 不可跨 provider 比較" in captured.out


def test_codex_session_display_visible_io_sum_keeps_missing_field_null(
    tmp_path,
    capsys,
    monkeypatch,
):
    transcript = tmp_path / "codex.jsonl"
    _write_codex_jsonl(transcript, input_tokens=120, output_tokens=None)
    monkeypatch.setenv("CODEBURN_SHOW_VISIBLE_IO_SUM", "1")

    summary = _parse_codex_jsonl(transcript)
    display("codex-session", summary)

    captured = capsys.readouterr()
    assert summary["prompt_tokens"] == 120
    assert summary["completion_tokens"] is None
    assert summary["visible_io_token_sum"] is None
    assert summary["usage_incomplete"] is True
    reason = "legacy_cumulative_usage_missing_or_invalid:output_tokens"
    assert summary["visible_io_missing_field_reason"] == reason
    assert "範圍: 單一 transcript/session，不是全部 run 總和" in captured.out
    assert "輸出: UNKNOWN tokens (重建值)" in captured.out
    assert "可見 I/O token 加總: UNKNOWN | Class C 觀測值" in captured.out
    assert "用量不完整" in captured.out
    assert f"missing_field_policy=null_not_zero reason={reason}" in captured.out


@pytest.mark.parametrize("field,known_field,expected", [
    ("input_tokens", "completion_tokens", 30),
    ("output_tokens", "prompt_tokens", 120),
])
@pytest.mark.parametrize("damage", ["missing", None, "30", 30.5, True, -1])
def test_codex_legacy_invalid_io_is_unknown(tmp_path, field, known_field, expected, damage):
    transcript = tmp_path / "codex.jsonl"
    _write_codex_jsonl(transcript, input_tokens=120, output_tokens=30)
    rows = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
    usage = rows[-1]["payload"]["info"]["total_token_usage"]
    if damage == "missing":
        del usage[field]
    else:
        usage[field] = damage
    transcript.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    summary = _parse_codex_jsonl(transcript)
    unknown_field = "prompt_tokens" if field == "input_tokens" else "completion_tokens"
    assert summary[unknown_field] is None
    assert summary[known_field] == expected
    assert summary["visible_io_token_sum"] is None
    assert summary["usage_incomplete"] is True
    assert summary["visible_io_missing_field_reason"] == f"legacy_cumulative_usage_missing_or_invalid:{field}"


def test_fmt_none_is_exactly_unknown():
    assert _fmt(None) == "UNKNOWN"
    assert _fmt(0) == "0"


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("no_db", [False, True])
def test_main_never_opens_or_creates_db(tmp_path, monkeypatch, capsys, configured, no_db):
    import codeburn.phase1.codeburn_session_display as module

    transcript = tmp_path / "codex.jsonl"
    _write_codex_jsonl(transcript, input_tokens=120, output_tokens=30)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEBURN_CLAUDE_5H_ADVISORY_WARN_THRESHOLD", "1")
    monkeypatch.setenv("CODEBURN_CODEX_5H_ADVISORY_WARN_THRESHOLD", "1")
    default_db = tmp_path / ".codeburn/codeburn.db"
    override_db = tmp_path / "override/codeburn.db"
    if configured:
        monkeypatch.setenv("CODEBURN_DB", str(override_db))
    else:
        monkeypatch.delenv("CODEBURN_DB", raising=False)
    opened = []

    def connect(*args, **kwargs):
        opened.append(args)
        raise AssertionError("Session display must never open SQLite")

    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(sys, "argv", ["display", "--transcript", str(transcript),
                                      *(["--no-db"] if no_db else [])])
    for existing in (False, True):
        if existing:
            for path in (default_db, override_db):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"existing user DB must stay byte-identical")
        assert module.main() == 0
        text = capsys.readouterr().out
        assert "120  tokens" in text and "30  tokens" in text
        assert "last 5h" not in text and "last 7d" not in text
        assert "Rolling windows" not in text and "ADVISORY" not in text and "Tip:" not in text
        assert opened == []
        for path in (default_db, override_db):
            if existing:
                assert path.read_bytes() == b"existing user DB must stay byte-identical"
            else:
                assert not path.exists()


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("visible_io", [False, True])
def test_single_session_usage_survives_window_removal(tmp_path, monkeypatch, capsys, provider, visible_io):
    import codeburn.phase1.codeburn_session_display as module

    root = Path(__file__).resolve().parents[1]
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEBURN_DB", str(tmp_path / "must-not-create.db"))
    monkeypatch.setenv("CODEBURN_SHOW_VISIBLE_IO_SUM", "1" if visible_io else "0")
    if provider == "claude":
        transcript = root / "tests/fixtures/claude_subagents/parent.jsonl"
        sidecar = tmp_path / ".codeburn/session_rate_pct.json"
        sidecar.parent.mkdir()
        sidecar.write_text(json.dumps(dict(session_pct=42, resets_in="1h 02m",
                                          recorded_at=datetime.now(timezone.utc).isoformat())),
                           encoding="utf-8")
        parse = "_parse_claude_jsonl"
        expected_io = (6, 10809)
    else:
        transcript = tmp_path / "codex.jsonl"
        _write_codex_jsonl(transcript, input_tokens=120, output_tokens=30)
        rows = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
        rows[-1]["payload"]["rate_limits"] = dict(used_percent=42)
        transcript.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        parse = "_parse_codex_jsonl"
        expected_io = (120, 30)
    summary = getattr(module, parse)(transcript)
    assert (summary["prompt_tokens"], summary["completion_tokens"]) == expected_io
    monkeypatch.setattr(sys, "argv", ["display", "--transcript", str(transcript), "--no-db"])
    assert module.main() == 0
    text = capsys.readouterr().out
    for tokens in expected_io:
        assert f"{module._fmt(tokens)}  tokens (reconstructed)" in text
    assert ("可見 I/O token" in text) == (visible_io and provider == "codex")
    assert "provider_reported_percent" in text and "42%" in text
    assert "last 5h" not in text and "last 7d" not in text
    assert not (tmp_path / "must-not-create.db").exists()


def test_main_display_failure_still_exits_zero(tmp_path, monkeypatch, capsys):
    import codeburn.phase1.codeburn_session_display as module

    transcript = tmp_path / "codex.jsonl"
    _write_codex_jsonl(transcript, input_tokens=120, output_tokens=30)
    monkeypatch.setattr(sys, "argv", ["display", "--transcript", str(transcript)])

    def fail(*args):
        raise OSError("output unavailable")

    monkeypatch.setattr(module, "display", fail)
    assert module.main() == 0
    assert capsys.readouterr().err == ""
