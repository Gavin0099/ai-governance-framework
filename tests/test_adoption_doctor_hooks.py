import json
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools import adoption_doctor, model_select_hooks


FRAMEWORK = Path(__file__).resolve().parents[1]


def test_missing_hooks(tmp_path):
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    for platform in ("claude_code", "copilot_cli", "vscode_copilot", "codex", "gemini"):
        assert result["platforms"][platform]["installed"] == "FAIL"
    assert result["platforms"]["antigravity"]["installed"] == "UNKNOWN"


def test_bom_is_unreadable(tmp_path):
    path = tmp_path / model_select_hooks.COPILOT_CONFIG
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xef\xbb\xbf{}")
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    copilot = result["platforms"]["copilot_cli"]
    assert copilot["installed"] == "FAIL"
    assert "BOM" in " ".join(copilot["reasons"])


def test_installed_configuration_is_not_runtime_evidence(tmp_path):
    model_select_hooks.install(tmp_path, FRAMEWORK)
    model_select_hooks.install_copilot(tmp_path, FRAMEWORK)
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    for name in ("claude_code", "copilot_cli", "vscode_copilot"):
        platform = result["platforms"][name]
        routing = "UserPromptSubmit" if name == "claude_code" else "userPromptTransformed"
        assert platform["hooks"][routing]["installed"] == "PASS"
        assert platform["installed"] == "FAIL"
        assert all(reason in platform["reasons"] for child in platform["hooks"].values() for reason in child["reasons"])
        assert platform["reasons"] is not platform["hooks"][routing]["reasons"]
        assert all(platform[level] == "UNKNOWN" for level in ("triggered", "executed", "delivered", "effective"))
    assert isinstance(result["measured_elapsed_ms"], float)


def test_cli_hooks_json(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "governance_tools.adoption_doctor", "--repo", str(tmp_path),
                           "--framework-root", str(FRAMEWORK), "--hooks", "--json"],
                          cwd=FRAMEWORK, capture_output=True, text=True, check=True)
    result = json.loads(proc.stdout)["hook_diagnostics"]
    assert len(result["platforms"]) == 6
    assert isinstance(result["measured_elapsed_ms"], float)


def test_codex_timeout_is_unknown(tmp_path, monkeypatch):
    from governance_tools import codex_hook_trust_status

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("codex", 2)

    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", timeout)
    result = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)
    assert result["platforms"]["codex"]["trusted_or_loaded"] == "UNKNOWN"
    assert "unavailable" in " ".join(result["platforms"]["codex"]["reasons"])
    hooks = result["platforms"]["codex"]["hooks"]
    assert set(hooks) == {"SessionStart", "Stop"}
    assert all(hook["trusted_or_loaded"] == "UNKNOWN" for hook in hooks.values())


@pytest.mark.parametrize("malformed", [None, {}, {"hooks": None}, {"hooks": [None]},
                                       {"hooks": [{"event": "Stop"}]},
                                       {"hooks": [{"event": "Stop", "state": [], "reason": "bad"}]}])
def test_malformed_codex_trust_preserves_schema(tmp_path, monkeypatch, malformed):
    from governance_tools import codex_hook_trust_status

    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", lambda *a, **k: malformed)
    codex = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["platforms"]["codex"]
    assert set(codex["hooks"]) == {"SessionStart", "Stop"}
    assert all(hook["trusted_or_loaded"] == "UNKNOWN" for hook in codex["hooks"].values())
    assert "malformed" in " ".join(codex["reasons"])


@pytest.mark.parametrize("start,stop,expected", [
    ("installed_correctly", "missing", ("PASS", "FAIL")),
    ("not_installed", "standard", ("FAIL", "PASS")),
    ("unexpected", "unexpected", ("UNKNOWN", "UNKNOWN")),
])
def test_codex_child_installation_states(tmp_path, monkeypatch, start, stop, expected):
    from governance_tools import codex_hook_trust_status, manage_agent_closeout

    original = manage_agent_closeout.get_adapter
    class CodexAdapter:
        def verify(self, *args):
            return {"installed": False, "session_start_state": start, "configuration_state": stop}

    monkeypatch.setattr(manage_agent_closeout, "get_adapter", lambda agent: CodexAdapter() if agent == "codex" else original(agent))
    monkeypatch.setattr(codex_hook_trust_status, "inspect_codex_hook_trust", lambda *a, **k: {"hooks": []})
    hooks = adoption_doctor.diagnose_hooks(tmp_path, FRAMEWORK)["platforms"]["codex"]["hooks"]
    assert (hooks["SessionStart"]["installed"], hooks["Stop"]["installed"]) == expected
