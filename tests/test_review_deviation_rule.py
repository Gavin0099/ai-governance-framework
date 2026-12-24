"""A departure the reviewer reported must have a place to be reported and carried.

Observed 2026-12-24: the reviewer reported one unauthorized write; the
Controller then published "unauthorized: 0". These are rules without a tool.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(name):
    return " ".join((ROOT / name).read_text(encoding="utf-8-sig").split())


def test_the_template_ends_with_the_deviations_section():
    template = (ROOT / ".agent/templates/review_report.md").read_text(encoding="utf-8-sig")
    assert re.findall(r"(?m)^## (.+)$", template)[-1] == "deviations"


def test_roles_state_who_reports_who_copies_and_who_counts():
    reviewer, orchestrator = _read(".agent/roles/reviewer.md"), _read(".agent/roles/orchestrator.md")
    assert "Report every departure from the brief, including harmless or reverted writes" in reviewer
    assert "never decides that a departure does not count" in reviewer
    assert "`## deviations` section unchanged into the published text. No tool checks this copy." in orchestrator
    assert "counts stay UNKNOWN until someone other than the controller" in orchestrator
    assert "沒有造成影響的事件照樣計入" in _read("PLAN.md")
