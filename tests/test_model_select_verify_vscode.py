from __future__ import annotations

import json

from governance_tools import model_select_dispatch as dispatch
from governance_tools import model_select_verify_vscode as cli

# The VS Code verifier already exists as a function, but nothing calls it and
# no command line reaches it, so a dispatched VS Code session is never checked
# for the model it really used. This entry only forwards to that function.


def test_entry_forwards_to_the_existing_verifier_and_prints_its_result(monkeypatch, tmp_path, capsys):
    seen = {}

    def verifier(repo_root, session_id, *, expected_profile=None, copilot_state_root=None):
        seen.update(repo_root=repo_root, session_id=session_id, expected_profile=expected_profile,
                    copilot_state_root=copilot_state_root)
        return {"verified": True, "model_verified": True, "effective_model": "gemini-4-hydrogen",
                "usage": {"input_tokens": 10}, "reason": None}

    monkeypatch.setattr(dispatch, "verify_vscode_session_telemetry", verifier)
    out = tmp_path / "result.json"
    code = cli.main(["--repo-root", str(tmp_path), "--session-id", "abc-123",
                     "--expected-profile", "gemini-4-hydrogen", "--copilot-state-root", str(tmp_path / "state"),
                     "--out", str(out)])

    assert code == 0
    assert seen == {"repo_root": tmp_path, "session_id": "abc-123", "expected_profile": "gemini-4-hydrogen",
                    "copilot_state_root": tmp_path / "state"}
    printed = json.loads(capsys.readouterr().out)
    assert printed["effective_model"] == "gemini-4-hydrogen" and printed["verified"] is True
    assert json.loads(out.read_text(encoding="utf-8")) == printed


def test_unverified_session_exits_nonzero_and_keeps_the_reason(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(dispatch, "verify_vscode_session_telemetry",
                        lambda *args, **kwargs: {"verified": False, "model_verified": False,
                                                 "effective_model": None, "usage": {}, "reason": "ValueError: x"})

    code = cli.main(["--repo-root", str(tmp_path), "--session-id", "abc-123"])

    assert code == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "ValueError: x"


def test_missing_envelope_is_reported_by_the_real_verifier(tmp_path, capsys):
    code = cli.main(["--repo-root", str(tmp_path), "--session-id", "abc-123"])

    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert result["verified"] is False and result["model_verified"] is False
    assert result["effective_model"] is None and result["reason"]
