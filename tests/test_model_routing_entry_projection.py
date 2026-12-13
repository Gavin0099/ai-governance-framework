"""Model Select must be reachable from the instruction files agents auto-load.

Behavior source: the owner's S42 requirement that daily dispatch goes through
Model Select, and the Task Routing Table in `.agent/model-routing.md` (a test
run is T0 and runs deterministically). A Copilot CLI run in an isolated SSDLC
consumer clone (2026-12-02) never read `AGENTS.base.md` and delegated without
routing; only the auto-loaded entry files carry the rule to the agent.
"""

from __future__ import annotations

import json
from pathlib import Path

from governance_tools import model_select_dispatch
from governance_tools.hook_installer import (
    install_claude_instructions,
    install_copilot_instructions,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_CONTRACT = REPO_ROOT / "governance" / "agent-contract-template.md"
COPILOT = REPO_ROOT / "governance" / "copilot-instructions-template.md"
BASES = (REPO_ROOT / "AGENTS.base.md", REPO_ROOT / "baselines" / "repo-min" / "AGENTS.base.md")

ENTRY_HEADING = "## Delegation and Model Routing (MANDATORY)"
BASE_HEADING = "## Delegation and Model Routing"
COMMAND = "governance_tools/model_select_dispatch.py --dry-run --platform"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _section(text: str, heading: str) -> str:
    start = text.index(heading + "\n")
    end = text.find("\n## ", start + 1)
    return text[start:] if end < 0 else text[start:end]


def test_both_entry_templates_carry_the_routing_rule_inside_their_managed_block() -> None:
    for path, begin, end in (
        (AGENT_CONTRACT, "<!-- AI Governance Framework: agent-contract BEGIN -->",
         "<!-- AI Governance Framework: agent-contract END -->"),
        (COPILOT, "<!-- AI Governance Framework: copilot-instructions BEGIN -->",
         "<!-- AI Governance Framework: copilot-instructions END -->"),
    ):
        text = _text(path)
        assert text.count(ENTRY_HEADING) == 1, path
        assert text.index(begin) < text.index(ENTRY_HEADING) < text.index(end), path
        section = _section(text, ENTRY_HEADING)
        assert COMMAND in section
        assert "never inherits the session model by default" in section
        assert "`T0`" in section and "no model and no subagent" in section
        assert "honor `HOLD`" in section
        assert "`UNKNOWN`" in section
        # D11: an Opus session fixed a T2 bug itself instead of delegating.
        assert "also when your session model is\nstronger" in section
        assert "`final_effort`" in section
        assert "no environment-variable prefix" in section


def test_entry_templates_share_one_routing_text() -> None:
    # Codex/Claude/Gemini and Copilot must receive the same routing contract.
    assert _section(_text(AGENT_CONTRACT), ENTRY_HEADING) == _section(_text(COPILOT), ENTRY_HEADING)


def test_routing_rule_precedes_delivery_convergence_in_agent_contract() -> None:
    # Delivery Convergence must stay last (Codex truncates over-budget tails).
    text = _text(AGENT_CONTRACT)
    assert text.index(ENTRY_HEADING) < text.index("## Delivery Convergence (MANDATORY)")


def test_framework_and_consumer_bases_carry_the_same_routing_section() -> None:
    sections = [_section(_text(path), BASE_HEADING) for path in BASES]
    assert sections[0] == sections[1]
    assert COMMAND in sections[0]
    assert "Do not let a delegated stage inherit the session model by default." in sections[0]
    assert "also when the\nsession model is stronger" in sections[0]


def test_installed_consumer_entry_files_receive_the_rule(tmp_path: Path) -> None:
    repo = tmp_path / "consumer"
    (repo / ".git").mkdir(parents=True)

    copilot = install_copilot_instructions(repo, REPO_ROOT)
    claude = install_claude_instructions(repo, REPO_ROOT)

    assert copilot.ok, copilot.errors
    assert claude.ok, claude.errors
    for rel in (".github/copilot-instructions.md", "AGENTS.md", "CLAUDE.md"):
        assert ENTRY_HEADING in _text(repo / rel), rel


def test_documented_command_routes_a_test_run_to_deterministic_t0(capsys) -> None:
    # Expected values come from the Task Routing Table: a test run is T0 and
    # runs a deterministic tool; a bounded list is T1.
    rc = model_select_dispatch.main(["--dry-run", "--platform", "copilot", "--task", "run the tests"])
    t0 = json.loads(capsys.readouterr().out)
    rc_list = model_select_dispatch.main(["--dry-run", "--platform", "copilot", "--task", "list validators"])
    t1 = json.loads(capsys.readouterr().out)

    assert (rc, t0["status"], t0["initial_tier"], t0["final_profile"]) == (0, "DRY_RUN", "T0", "deterministic")
    assert (rc_list, t1["initial_tier"], t1["final_profile"], t1["executed"]) == (0, "T1", "claude-haiku-5.5", False)
