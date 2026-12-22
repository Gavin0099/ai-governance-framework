from __future__ import annotations

import json
from pathlib import Path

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
    display("codex-session", summary, conn=None)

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
    display("codex-session", summary, conn=None)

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
    display("codex-session", summary, conn=None)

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
