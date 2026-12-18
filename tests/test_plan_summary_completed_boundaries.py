"""Completed work can still bind future work; completion does not expire rules.

The reviewed ranges are an independent inventory of the real source, not copied
PLAN text. Fixture expectations exercise the explicit wording policy separately
from that inventory. Historical narrative without a lexical limit stays indexed.
"""
import re
from pathlib import Path

import pytest

from governance_tools.state_generator import parse_plan_tasks
from scripts import plan_summary
from tests.test_plan_summary_fidelity import archived_plan


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "PLAN.md"
# W14, M1702 and M0659 remain explicit completed items on the current PLAN.
COMPLETED_BOUNDARY_RANGES = {
    172: 172, 173: 173, 174: 174,
}
# Current restrictions, linked evidence and consumed grants after #334.
RELOCATED_CONSTRAINT_RANGES = [
    (30, 32), (34, 41), (43, 50), (52, 60), (62, 73), (75, 110),
    (112, 132), (170, 171), (181, 193), (195, 202),
]


BASE_COMPLETED_BOUNDARY_RANGES = {
    54: 54, 911: 914, 2434: 2438,
}
# Explicit retained or superseding condition ranges from the original completed
# sources. Their full source text must survive even after checkbox-to-prose moves.
BASE_RELOCATED_CONSTRAINT_RANGES = [
    (152, 165), (171, 182), (188, 202), (208, 220), (241, 265),
    (271, 292), (298, 338), (344, 370), (376, 409), (415, 442),
    (468, 485), (487, 501), (503, 516), (518, 532), (569, 575),
    (587, 599), (610, 615), (621, 634), (636, 649), (692, 714),
    (742, 748), (750, 765), (785, 797), (808, 812), (814, 835),
    (837, 846), (848, 862), (906, 909), (958, 962), (1001, 1006),
    (1032, 1040), (1042, 1049), (1057, 1066), (1083, 1090), (1092, 1103),
    (1105, 1114), (1133, 1139), (1141, 1145), (1147, 1151), (1188, 1206),
    (1208, 1218), (1220, 1233), (1235, 1247), (1249, 1262), (1264, 1283),
    (1289, 1302), (1304, 1330), (1332, 1347), (1353, 1357), (1359, 1373),
    (1375, 1389), (1397, 1415), (1417, 1463), (1465, 1506), (1508, 1529),
    (1531, 1542), (1544, 1561), (1563, 1574), (1576, 1593), (1595, 1610),
    (1612, 1617), (1653, 1660), (1721, 1724), (1726, 1736), (1769, 1774),
    (1784, 1787), (1789, 1794), (1820, 1825), (1835, 1839), (1850, 1853),
    (1855, 1858), (1864, 1867), (1873, 1876), (1882, 1886), (1888, 1892),
    (1903, 1946), (1961, 1966), (1968, 1973), (1975, 1979), (2009, 2015),
    (2023, 2028), (2078, 2084), (2298, 2305), (2313, 2316), (2335, 2342),
    (2425, 2432), (2459, 2464), (2500, 2505), (2570, 2573), (2618, 2628),
    (2630, 2636), (2638, 2645), (2647, 2654), (2739, 2748), (2750, 2760),
    (2784, 2795), (2815, 2817), (2889, 2895), (2940, 2953), (2959, 2969),
    (2978, 2987), (3046, 3048), (3050, 3079), (3163, 3167), (3292, 3304),
    (3375, 3393),
]


@pytest.fixture(scope="module", params=["current", "841ae2db"])
def boundary_plan(request, tmp_path_factory):
    if request.param == "current":
        return PLAN, COMPLETED_BOUNDARY_RANGES, RELOCATED_CONSTRAINT_RANGES
    return (archived_plan(tmp_path_factory.mktemp("prior-boundaries")),
            BASE_COMPLETED_BOUNDARY_RANGES, BASE_RELOCATED_CONSTRAINT_RANGES)


def _completed_section(human):
    return human.split("## Standing boundaries recorded in completed items\n", 1)[1].split(
        "## Authorization, navigation and standing constraints", 1)[0]


def test_real_plan_every_matching_completed_boundary_has_full_text_in_its_section(boundary_plan):
    path, completed, _ = boundary_plan
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    matching = {t["line"]: t["end_line"] for t in parse_plan_tasks(text)
                if t["done"] and plan_summary._completed_boundary_signals(t["text"])}
    assert matching == completed, "Review the inventory when PLAN or the wording rule changes"
    summary = plan_summary.build_plan_summary(path, ROOT)
    actual = {t["line"]: t for t in summary["completed_item_boundaries"]}
    assert set(actual) == set(matching)
    section = _completed_section(plan_summary.format_human(summary))
    for start, end in completed.items():
        expected = "\n".join(lines[start - 1:end])
        assert re.match(r"\s*[-+*] \[[xX]\]", lines[start - 1])
        assert actual[start]["end_line"] == end
        assert actual[start]["text"] == expected
        assert actual[start]["done"] is True
        assert actual[start]["status"] == "done"
        assert f"PLAN.md:{start}-{end} | completed |" in section
        assert expected in section, f"Missing full completed boundary at PLAN.md:{start}-{end}"
    # These were missed by the original evaluation; none becomes pending work.
    assert ({172, 173, 174} if path == PLAN else {54, 911, 2434}).issubset(actual)
    assert {t["line"] for t in summary["open_items"]}.isdisjoint(actual)


def test_real_plan_relocated_completed_constraints_keep_their_full_effective_text(boundary_plan):
    path, _, relocated = boundary_plan
    lines = path.read_text(encoding="utf-8").splitlines()
    summary = plan_summary.build_plan_summary(path, ROOT)
    human = plan_summary.format_human(summary)
    spans = (summary["carried_sections"] + summary["open_items"]
             + summary["completed_item_boundaries"])
    for start, end in relocated:
        expected = "\n".join(lines[start - 1:end]).rstrip()
        assert expected in human, f"Missing relocated constraint at PLAN.md:{start}-{end}"
        assert any(span["line"] <= start and span["end_line"] >= end
                   for span in spans)


@pytest.mark.parametrize("prose", [
    "Do not create a parallel authority map.",
    "Changes MUST NOT widen the scope.",
    "The tool shall not promote old warnings.",
    "A reviewer should not claim live coverage.",
    "A sample may not be reused.",
    "Never claim effectiveness from this result.",
    "Never prove an approval by inference.",
    "Never authorize a run from old evidence.",
    "Advisory only; never blocks.",
    "Live execution remains unauthorized.",
    "A new run is not currently authorized.",
    "The retry is not yet authorised.",
    "A retry is not allowed.",
    "Live execution is not currently permitted.",
    "No further census action is currently authorized.",
    "Claim ceiling: offline synthetic evidence only.",
    "NOT_CLAIMED: runtime correctness.",
    "Not claimed: future freshness prevented.",
    "Independent outcomes remain unclaimed.",
    "This cannot claim handle-bound verification.",
    "This result cannot prove comprehension.",
    "A receipt cannot establish framework correctness.",
    "A directory swap cannot be excluded by these checks.",
    "This does not authorize implementation.",
    "The result does not claim coverage of any later tip.",
    "A test does not prove production safety.",
    "This evidence does not establish treatment effectiveness.",
    "The preregistration does not approve a run.",
    "Reopen only after a natural failure.",
    "Proceed only if the owner approves.",
    "Start only once independent review exists.",
    "Publish only when the canonical conditions hold.",
    "Use only with separate approval.",
    "Consumer proof is required before any release-prep slice.",
    "Independent review is mandatory before execution.",
    "A new run requires separate owner approval.",
    "Promotion needs explicit authorization.",
    "The next slice is pending separate explicit owner authority.",
    "No promotion without separate approval.",
    "Separate approval is required.",
    "Owner authority required.",
    "The agent must obtain separate approval before a run.",
    "A change shall be approved before publication.",
    "Every run must retain a matching package check.",
    "The manifest must reuse or extend the existing baseline.",
    "Continuation requires a separate preregistration.",
    "Implementation needs fresh scorer authority.",
    "Hooks are advisory only.",
    "Historical warnings are warning-only.",
    "The migration is deferred until a real membership change.",
    "Publication remains gated.",
    "Implementation stays blocked.",
    "Hooks remain advisory.",
    "The result is still warning-only.",
    "The draft is gated behind fail-closed refusal.",
    # Conservative by design: quoting an imperative does not prove its expiry.
    "The completed review recorded 'do not retry' as its finding.",
])
def test_explicit_completed_boundary_wording_is_carried_even_under_history(prose):
    text = "# Plan\n## Historical tasks\n- [x] " + prose + "\n## Other\n- [x] Wrote the changelog.\n"
    summary = plan_summary._fidelity_context(text)
    assert [t["line"] for t in summary["completed_item_boundaries"]] == [3]
    item = summary["completed_item_boundaries"][0]
    assert item["text"] == "- [x] " + prose
    assert item["end_line"] == 3
    assert item["historical"] is True
    assert item["boundary_signals"]
    assert "These items grant no new authority" in summary["completed_item_boundary_rule"]


@pytest.mark.parametrize("prose", [
    "Generated the report and added the tests.",
    "The completed slice did not execute a live run.",
    "The completed run did not require a retry.",
    "The completed run did need another fixture.",
    "The parser was not changed.",
    "The design was never executed.",
    "No files were modified.",
    "Only the report was updated.",
    "The owner authorized the completed slice.",
    "Approval was received before the completed run.",
    "Added a field before any report was rendered.",
    "The old error no longer appears.",
    "Closed the documentation phase with claim ceilings.",
    "The report indexes cannot-claim headings.",
    "The description contains the words 'do nothing'.",
])
def test_finished_work_narratives_without_explicit_boundary_stay_out(prose):
    summary = plan_summary._fidelity_context("# Plan\n## Completed\n- [x] " + prose + "\n")
    assert summary["completed_item_boundaries"] == []
    assert summary["section_index"][-1]["coverage"] == "indexed"


def test_completed_boundary_keeps_wrapping_nested_conditions_and_exact_ranges(tmp_path):
    text = ("# Plan\n## Historical tasks\n- [X] Decision recorded.\n"
            "  Do not promote warnings\n  without separate approval.\n"
            "  - [x] Claim ceiling:\n    point-in-time consistency only.\n\n"
            "    No future guarantee.\n- [x] Generated the report.\n")
    path = tmp_path / "PLAN.md"
    path.write_text(text, encoding="utf-8")
    summary = plan_summary.build_plan_summary(path, tmp_path)
    items = summary["completed_item_boundaries"]
    assert [(t["line"], t["end_line"]) for t in items] == [(3, 9), (6, 9)]
    section = _completed_section(plan_summary.format_human(summary))
    for item in items:
        assert item["text"] == "\n".join(text.splitlines()[item["line"] - 1:item["end_line"]])
        assert item["text"] in section
        assert f"PLAN.md:{item['line']}-{item['end_line']}" in section
    assert "Generated the report." not in section
    assert summary["open_items"] == []
    # Coverage must include the newly carried completed items, but the history
    # heading and nonmatching narrative are still only indexed.
    assert summary["section_index"][-1]["coverage"] == "partial"


def test_fenced_restrictions_are_examples_not_completed_boundaries():
    text = ("# Plan\n```markdown\n- [x] Do not retry.\n```\n## Completed\n"
            "- [x] Documented a diagnostic example:\n  ```text\n"
            "  Do not retry.\n  ```\n  Example output only.\n")
    summary = plan_summary._fidelity_context(text)
    assert summary["completed_item_boundaries"] == []


def test_completed_boundary_signal_does_not_join_unrelated_clauses():
    summary = plan_summary._fidelity_context(
        "# Plan\n- [x] Tests required new fixtures. Before that, the file was empty.\n"
        "- [x] The old parser required UTF-8. Owner approval was recorded yesterday.\n")
    assert summary["completed_item_boundaries"] == []
