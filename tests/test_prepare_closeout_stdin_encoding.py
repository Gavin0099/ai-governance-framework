"""A summary piped as UTF-8 must be stored as written, whatever the console code page.

Observed on Windows (cp950) on 2026-12-23 in real Claude sessions: most Chinese
summaries were rejected, and some, such as the two characters for "fix", were
accepted and stored as different characters. No Git process is started here.
"""
from __future__ import annotations

import io
import json
import sys

import pytest

from governance_tools import prepare_closeout_candidate as preparation


@pytest.fixture
def pipe(monkeypatch, tmp_path, capsys):
    received = []
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability", lambda *_: {"status": "SUPPORTED"})
    monkeypatch.setattr(preparation, "prepare",
                        lambda _root, _framework, _sid, data: received.append(data) or {"status": "PREPARED"})

    def run(raw: bytes, console: str):
        received.clear()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding=console, errors="surrogateescape"))
        code = preparation.main(["--consumer-root", str(tmp_path), "--framework-root", str(tmp_path),
                                 "--session-id", "session-A"])
        return code, json.loads(capsys.readouterr().out), list(received)

    return run


@pytest.mark.parametrize("console", ["cp950", "cp1252", "utf-8"])
@pytest.mark.parametrize("summary", ["修正", "總分 73 以上回傳 PASS", "plain ascii", "emoji 🙂"])
@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
def test_piped_utf8_summary_reaches_prepare_unchanged(pipe, console, summary, bom):
    raw = bom + json.dumps({"work_summary": summary}, ensure_ascii=False).encode("utf-8")
    code, output, received = pipe(raw, console)
    assert (code, output["status"]) == (0, "PREPARED")
    assert received == [{"work_summary": summary}]


@pytest.mark.parametrize("raw", ['{"work_summary": "修正"}'.encode("cp950"), b"\xff\xfe{", b"", b"not json"])
def test_input_that_is_not_utf8_json_is_refused_without_preparing(pipe, raw):
    code, output, received = pipe(raw, "cp950")
    assert code == 1 and output["status"] == "REJECTED" and output["error"]
    assert received == []
