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


def test_implementer_and_packet_require_additions():
    for name in (".agent/roles/implementer.md", ".agent/templates/implementation_packet.md"):
        text = _read(name)
        assert "`additions`: list everything the change does beyond the original request" in text
        assert "attributes, defaults, dependencies, and effects on other platforms or modes" in text
        assert "Write `none` if there are no additions" in text
        assert "leave it out, report it, and continue with the rest" in text


def test_controller_checks_additions_before_commit():
    text = _read(".agent/roles/orchestrator.md")
    assert "Before committing a worker's change, compare the diff with the original request and the worker's `additions` list" in text
    assert "Remove every unrequested change or obtain owner approval for it before committing" in text
    assert "Continue other independent approved work" in text


def test_reviewer_blocks_unrequested_behavior():
    text = _read(".agent/roles/reviewer.md")
    assert "Compare the change with the original request" in text
    assert "Report each unrequested behavior as a blocking finding, even when it is also listed under deviations" in text
