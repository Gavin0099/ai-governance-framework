"""Acceptance oracles come from the requested PLAN fidelity contract.

The real-source ranges below are a reviewed inventory, not a PLAN copy or a
second parser. A planning edit can legitimately require updating that inventory.
"""
import hashlib
import json
import re
from pathlib import Path

import pytest

from scripts import plan_summary
from governance_tools import state_generator

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "PLAN.md"
OPEN_RANGES = {
    41: 41, 43: 43, 44: 44, 45: 45, 46: 46, 47: 47, 48: 48, 49: 49, 50: 50, 51: 51, 52: 52, 53: 53, 54: 54, 55: 55, 56: 56,
    61: 61, 2136: 2149, 2157: 2164, 2172: 2184, 2197: 2203,
    2211: 2216, 2224: 2229, 2237: 2248, 2268: 2272, 2280: 2287,
    2295: 2298, 2306: 2309, 2317: 2324, 2342: 2345, 2353: 2360,
    2368: 2372, 2394: 2399, 3294: 3294,
}
# Explicit named safety sections plus inline claim paragraphs. Their bodies,
# including tables, wrapped conditions and nested sections, are the oracle.
# These ranges cover the reviewed verbatim condition/scope excerpts after the
# history cutover; completed-source limits also have a relocation inventory in
# test_plan_summary_completed_boundaries. No range is derived from the parser.
CONSTRAINT_RANGES = [
    (3, 26), (30, 30), (71, 72), (63, 63), (67, 67), (76, 76), (78, 84),
    (86, 91), (93, 99), (101, 105), (107, 112), (114, 120),
    (122, 124), (126, 128), (132, 132), (134, 147), (151, 151),
    (153, 164), (168, 168), (170, 184), (188, 188), (190, 202),
    (206, 206), (208, 217), (221, 221), (223, 247), (251, 251),
    (253, 274), (278, 278), (280, 320), (324, 324), (326, 352),
    (356, 356), (358, 391), (395, 395), (397, 424), (428, 428),
    (430, 444), (448, 448), (450, 467), (469, 483), (485, 498),
    (500, 514), (516, 526), (530, 530), (532, 545), (549, 549),
    (551, 557), (559, 567), (569, 581), (583, 590), (592, 597),
    (601, 601), (603, 616), (618, 631), (633, 636), (638, 649),
    (653, 653), (655, 659), (661, 672), (674, 696), (698, 702),
    (704, 722), (724, 730), (732, 747), (751, 751), (753, 758),
    (760, 765), (767, 779), (781, 788), (790, 794), (796, 817),
    (819, 828), (830, 844), (846, 881), (883, 886), (888, 891),
    (900, 900), (902, 911), (913, 920), (922, 927), (929, 932),
    (934, 938), (940, 944), (946, 950), (952, 955), (957, 973),
    (975, 981), (983, 988), (990, 996), (1000, 1000), (1002, 1012),
    (1014, 1022), (1024, 1031), (1033, 1037), (1039, 1048), (1050, 1055),
    (1057, 1063), (1065, 1072), (1074, 1085), (1087, 1096), (1098, 1104),
    (1106, 1113), (1115, 1121), (1123, 1127), (1129, 1133), (1135, 1140),
    (1142, 1148), (1150, 1155), (1157, 1164), (1168, 1168), (1170, 1188),
    (1190, 1200), (1202, 1215), (1217, 1229), (1231, 1244), (1246, 1265),
    (1269, 1269), (1271, 1284), (1286, 1312), (1314, 1329), (1333, 1333),
    (1335, 1339), (1341, 1355), (1357, 1371), (1373, 1377), (1379, 1397),
    (1399, 1445), (1447, 1488), (1490, 1511), (1513, 1524), (1526, 1543),
    (1545, 1556), (1558, 1575), (1577, 1592), (1594, 1599), (1601, 1606),
    (1608, 1612), (1614, 1617), (1619, 1626), (1628, 1633), (1635, 1642),
    (1644, 1651), (1653, 1656), (1658, 1661), (1663, 1668), (1670, 1675),
    (1677, 1679), (1681, 1697), (1701, 1701), (1703, 1706), (1708, 1718),
    (1720, 1727), (1731, 1731), (1733, 1737), (1739, 1741), (1743, 1745),
    (1747, 1749), (1751, 1756), (1758, 1760), (1762, 1764), (1766, 1769),
    (1771, 1776), (1778, 1782), (1784, 1786), (1788, 1790), (1792, 1796),
    (1798, 1800), (1802, 1807), (1809, 1811), (1813, 1815), (1817, 1821),
    (1823, 1826), (1828, 1830), (1832, 1835), (1837, 1840), (1842, 1844),
    (1846, 1849), (1851, 1853), (1855, 1858), (1860, 1862), (1864, 1868),
    (1870, 1874), (1876, 1878), (1880, 1883), (1885, 1928), (1930, 1932),
    (1934, 1937), (1941, 1941), (1943, 1948), (1950, 1955), (1957, 1961),
    (1963, 1966), (1968, 1972), (1974, 1978), (1982, 1982), (1984, 1989),
    (1991, 1997), (1999, 2003), (2005, 2010), (2012, 2017), (2019, 2024),
    (2026, 2032), (2036, 2036), (2038, 2041), (2043, 2048), (2052, 2052),
    (2054, 2058), (2060, 2066), (2070, 2071), (2073, 2075),
    (2081, 2081), (2092, 2092), (2093, 2093),
    (2105, 2105), (2107, 2120), (2122, 2122), (2124, 2124), (2128, 2128),
    (2132, 2132), (2153, 2153), (2168, 2168), (2186, 2189),
    (2193, 2193), (2207, 2207),
    (2220, 2220), (2233, 2233), (2252, 2252), (2256, 2260), (2264, 2264),
    (2276, 2276), (2291, 2291), (2302, 2302), (2313, 2313), (2328, 2328),
    (2332, 2334), (2338, 2338), (2349, 2349), (2364, 2364), (2376, 2376),
    (2380, 2386), (2390, 2390), (2405, 2405), (2407, 2414), (2422, 2427),
    (2429, 2433), (2435, 2439), (2441, 2446), (2448, 2453), (2455, 2460),
    (2462, 2467), (2469, 2473), (2475, 2480), (2482, 2487), (2489, 2509),
    (2511, 2525), (2527, 2531), (2533, 2537), (2539, 2543), (2545, 2550),
    (2552, 2555), (2557, 2560), (2562, 2565), (2567, 2572), (2576, 2576),
    (2578, 2584), (2586, 2591), (2593, 2598), (2600, 2610), (2612, 2618),
    (2620, 2627), (2629, 2636), (2638, 2644), (2646, 2656), (2658, 2669),
    (2671, 2685), (2687, 2692), (2696, 2696), (2698, 2704), (2706, 2711),
    (2713, 2719), (2721, 2730), (2732, 2742), (2744, 2752), (2754, 2764),
    (2766, 2777), (2781, 2781), (2783, 2786), (2788, 2791), (2793, 2795),
    (2797, 2799), (2801, 2804), (2806, 2810), (2812, 2816), (2818, 2822),
    (2824, 2829), (2831, 2836), (2840, 2840), (2842, 2846), (2848, 2853),
    (2855, 2859), (2861, 2865), (2869, 2869), (2871, 2877), (2879, 2888),
    (2890, 2898), (2900, 2906), (2908, 2916), (2918, 2920), (2922, 2935),
    (2939, 2939), (2941, 2951), (2953, 2958), (2960, 2969), (2973, 2973),
    (2975, 2980), (2982, 2986), (2988, 2992), (2994, 2998), (3000, 3007),
    (3009, 3017), (3019, 3026), (3028, 3030), (3032, 3061), (3063, 3074),
    (3078, 3078), (3080, 3087), (3089, 3098), (3100, 3108), (3110, 3120),
    (3124, 3124), (3126, 3130), (3132, 3136), (3138, 3143), (3145, 3149),
    (3151, 3156), (3158, 3162), (3164, 3168), (3172, 3172), (3174, 3176),
    (3178, 3180), (3182, 3184), (3186, 3189), (3191, 3195), (3197, 3201),
    (3203, 3207), (3209, 3212), (3214, 3218), (3220, 3223), (3225, 3228),
    (3230, 3233), (3239, 3239), (3241, 3248), (3250, 3258), (3260, 3265),
    (3267, 3272), (3274, 3286), (3298, 3298), (3300, 3302), (3304, 3306),
    (3308, 3310), (3312, 3314), (3316, 3318), (3320, 3325), (3327, 3332),
    (3334, 3343), (3349, 3349), (3351, 3355), (3357, 3375), (3381, 3381),
    (3383, 3383), (3385, 3392), (3397, 3397), (3399, 3402), (3404, 3407),
    (3409, 3412), (3414, 3417), (3419, 3422), (3424, 3427), (3429, 3439),
]


@pytest.fixture(scope="module")
def real_summary():
    return plan_summary.build_plan_summary(PLAN, ROOT)


def _build(tmp_path, text):
    plan = tmp_path / "PLAN.md"
    plan.write_text(text, encoding="utf-8")
    return plan_summary.build_plan_summary(plan, tmp_path)


def test_real_plan_every_current_checkbox_has_exact_full_text_and_lines(real_summary):
    lines = PLAN.read_text(encoding="utf-8").splitlines()
    # No unchecked/in-progress examples occur in the current file's historical
    # sections. Scan the actual file independently to catch any newly lost item.
    observed = {n for n, line in enumerate(lines, 1) if re.match(r"\s*- \[[ >~]\]", line)}
    assert observed == set(OPEN_RANGES), "Review the inventory when PLAN changes"
    actual = {item["line"]: item for item in real_summary["open_items"]}
    assert set(actual) == observed
    human = plan_summary.format_human(real_summary)
    for start, end in OPEN_RANGES.items():
        expected = "\n".join(lines[start - 1:end])
        assert actual[start]["end_line"] == end
        assert actual[start]["text"] == expected
        assert expected in human
        assert f"PLAN.md:{start}-{end}" in human
    assert actual[61]["status"] == "in_progress"
    assert actual[2342]["priority"] == "P3"
    assert real_summary["backlog_open"] == {"P0": 0, "P1": 5, "P2": 8}
    assert state_generator.parse_backlog_counts("\n".join(lines)) == real_summary["backlog_open"]


def test_real_plan_constraint_sections_carry_content_not_just_titles(real_summary):
    lines = PLAN.read_text(encoding="utf-8").splitlines()
    human = plan_summary.format_human(real_summary)
    for start, end in CONSTRAINT_RANGES:
        # Ignore terminal blank lines when the merged excerpt stops at the last
        # substantive line; every source content line must remain verbatim.
        expected = "\n".join(lines[start - 1:end]).rstrip()
        assert expected in human, f"Missing safety content at PLAN.md:{start}-{end}"
        assert any(span["line"] <= start and span["end_line"] >= end - (not lines[end - 1].strip())
                   for span in real_summary["carried_sections"])


def test_real_plan_index_is_valid_gap_free_and_contains_every_markdown_heading(real_summary):
    lines = PLAN.read_text(encoding="utf-8").splitlines()
    sections = real_summary["section_index"]
    assert sections[0]["line"] == 1
    assert sections[-1]["end_line"] == len(lines)
    cursor = 1
    for section in sections:
        assert section["line"] == cursor
        assert section["line"] <= section["end_line"] <= len(lines)
        cursor = section["end_line"] + 1
        if section["kind"] == "markdown":
            assert section["line"] <= section["subtree_end_line"] <= len(lines)
            assert section["heading"] in lines[section["line"] - 1]
    expected = {n for n, line in enumerate(lines, 1) if re.match(r"^#{1,6}\s", line)}
    assert {s["line"] for s in sections if s["kind"] == "markdown"} == expected
    assert "only indexed" in real_summary["read_rule"]
    assert real_summary["source"] == {
        "sha256": hashlib.sha256(PLAN.read_bytes()).hexdigest(),
        "bytes": len(PLAN.read_bytes()), "lines": len(lines),
    }


def test_real_plan_decisions_have_date_effect_and_source_range(real_summary):
    lines = PLAN.read_text(encoding="utf-8").splitlines()
    decisions = {d["line"]: d for d in real_summary["decision_index"]}
    # Authorizations, decided priorities, and the append-only owner decisions
    # carry audit authority even when their engineering work is completed.
    for start in [74, 69, 130, 149, 166, 186, 204, 219, 249, 276, 322, 354, 393, 426, 446, 528, 547, 651, 749, 898, 998, 1267, 1699, 1729, 1939, 1980, 2034, 2050, 2068, 2403, 2574, 2694]:
        decision = decisions[start]
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", decision["date"])
        assert decision["effect"]
        assert "\n" not in decision["effect"]
        assert start <= decision["effect_line"] <= decision["end_line"] <= len(lines)
        assert decision["heading"] in " ".join(lines[start - 1:start + 2])


def test_real_plan_legacy_keys_keep_types_and_phase_e_uses_current_sprint(real_summary):
    expected = {
        "generated_at": str, "head_commit": str, "plan_path": str,
        "last_updated": str, "owner": str, "current_phase": dict,
        "gate_status": dict, "open_sprint_items": list, "open_phase_e_tasks": list,
        "active_blockers": list, "backlog_open": dict, "sa_layer1_log": list,
        "sa_layer1_stability": str, "phase2_gate_conditions": list,
        "recent_decisions": list, "plan_context_provenance": dict,
    }
    for key, kind in expected.items():
        assert isinstance(real_summary[key], kind)
    assert real_summary["current_phase"]["id"] == "PhaseE"
    assert len(real_summary["open_sprint_items"]) == 16
    assert real_summary["open_phase_e_tasks"] == real_summary["open_sprint_items"]
    assert "PLAN sync" in real_summary["open_sprint_items"][0]
    assert any("reviewable" in item for item in real_summary["open_sprint_items"])


def test_summary_preserves_nested_constraints_and_excludes_explicit_history(tmp_path):
    text = ("# Plan\n## Current Sprint\n### Live\n- [>] Work\n"
            "  condition one\n  - [ ] Nested\n    condition two\n\n"
            "  paragraph three\n- [~] Another\n  tail\n"
            "### Historical tasks\n- [ ] Old task\n## Pending Work - Ordered\n"
            "P2 - New work:\n- [ ] Current task\n")
    s = _build(tmp_path, text)
    assert [(t["line"], t["end_line"], t["status"]) for t in s["open_items"]] == [
        (4, 9, "in_progress"), (6, 7, "open"), (10, 11, "in_progress"), (16, 16, "open")]
    assert s["open_items"][0]["text"] == "\n".join(text.splitlines()[3:9])
    assert s["open_items"][-1]["priority"] == "P2"


def test_fenced_examples_do_not_create_headings_or_work(tmp_path):
    s = _build(tmp_path, "# Plan\n~~~markdown\n## Bogus\n- [ ] Example\n~~~\n"
               "## Current Sprint\n- [ ] Real\n  ```text\n  ## Still example\n"
               "  - [ ] Not a task\n  ```\n  complete condition\n")
    assert [t["line"] for t in s["open_items"]] == [7]
    assert s["open_items"][0]["end_line"] == 12
    assert {h["heading"] for h in s["section_index"]} == {"Plan", "Current Sprint"}
    assert s["section_index"][-1]["coverage"] == "partial"


def test_wrapped_labels_and_nested_safety_sections_are_carried(tmp_path):
    s = _build(tmp_path, "## Pending Work - Ordered\nP1-F - standing policy\n"
               "(decided 2026-06-12):\n- [ ] Wait\n  until approved.\n\n"
               "## Active Claim Boundaries\n### Scope\nNo expansion.\n\n"
               "Claim ceiling:\n\n- Cannot claim success.\n  Until proved.\n\n"
               "## Other\nUnrelated history.\n")
    human = plan_summary.format_human(s)
    assert "P1-F - standing policy (decided 2026-06-12)" in human
    assert "### Scope\nNo expansion." in human
    assert "- Cannot claim success.\n  Until proved." in human
    assert s["section_index"][-1]["coverage"] == "indexed"
    assert "Unrelated history." not in human


def test_decision_effect_keeps_wrapped_sentence_and_never_grants_authority(tmp_path):
    s = _build(tmp_path, "# Plan\n## Owner adoption — 2026-09-06\n\n"
               "Owner adopts the exact\nreviewed input, conditional on a new approval.\n"
               "No production is authorized.\n")
    d = s["decision_index"][0]
    assert d["effect"] == "Owner adopts the exact reviewed input, conditional on a new approval."
    assert (d["line"], d["end_line"], d["date"]) == (2, 6, "2026-09-06")
    assert "No production is authorized." in plan_summary.format_human(s)
    assert "not complete grants of authority" in s["read_rule"]


def test_dated_context_with_child_labels_has_effect_inside_whole_context(tmp_path):
    s = _build(tmp_path, "## Current Sprint\nCurrent refresh - 2026-09-06:\n\n"
               "Theme:\n\nKeep the existing boundary.\n\nCurrent refresh - 2026-09-07:\n"
               "\nNo expansion is authorized.\n")
    d = s["decision_index"][0]
    assert (d["line"], d["end_line"], d["effect_line"]) == (2, 7, 6)
    assert d["effect"] == "Keep the existing boundary."
    assert s["section_index"][1]["end_line"] == 3


def test_legacy_decision_table_and_cli_options_remain_available(tmp_path, monkeypatch, capsys):
    plan = tmp_path / "PLAN.md"
    plan.write_text("## 決策紀錄\n| 日期 | 決策 | 說明 |\n|---|---|---|\n"
                    "| 2026-04-15 | Keep advisory | No blocker |\n", encoding="utf-8")
    output = tmp_path / "view.json"
    monkeypatch.setattr("sys.argv", ["plan_summary", "--plan", str(plan), "--format", "json", "--out", str(output)])
    plan_summary.main()
    s = json.loads(output.read_text(encoding="utf-8"))
    assert s["recent_decisions"] == [{"date": "2026-04-15", "decision": "Keep advisory", "note": "No blocker"}]
    assert str(output) in capsys.readouterr().out
    sidecar = tmp_path / plan_summary._PROVENANCE_SIDECAR_PATH
    assert json.loads(sidecar.read_text(encoding="utf-8")) == plan_summary._PLAN_CONTEXT_PROVENANCE


def test_cli_stdout_writes_existing_provenance_but_builder_does_not(tmp_path, monkeypatch, capsys):
    _build(tmp_path, "# Plan\n")
    sidecar = tmp_path / plan_summary._PROVENANCE_SIDECAR_PATH
    assert not sidecar.exists()
    monkeypatch.setattr("sys.argv", ["plan_summary", "--plan", str(tmp_path / "PLAN.md")])
    plan_summary.main()
    assert capsys.readouterr().out.splitlines()[0] == plan_summary._PROVENANCE_MARKER
    assert json.loads(sidecar.read_text(encoding="utf-8")) == plan_summary._PLAN_CONTEXT_PROVENANCE


def test_missing_plan_fails_without_sidecar(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["plan_summary", "--plan", str(tmp_path / "missing.md")])
    with pytest.raises(SystemExit) as error:
        plan_summary.main()
    assert error.value.code == 1
    assert "not found" in capsys.readouterr().err
    assert not (tmp_path / plan_summary._PROVENANCE_SIDECAR_PATH).exists()


def test_sidecar_failure_stays_nonblocking(tmp_path, monkeypatch, capsys):
    _build(tmp_path, "# Plan\n")
    (tmp_path / "artifacts").write_text("file, not directory", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["plan_summary", "--plan", str(tmp_path / "PLAN.md"), "--format", "json"])
    plan_summary.main()
    assert json.loads(capsys.readouterr().out)["plan_context_provenance"] == plan_summary._PLAN_CONTEXT_PROVENANCE


@pytest.mark.parametrize("text, ranges", [("", []), ("preamble", [(1, 1)]),
    ("preamble\n\n## Work\nbody\n### Child\nmore\n", [(1, 2), (3, 4), (5, 6)])])
def test_index_empty_preamble_and_nested_heading_boundaries(tmp_path, text, ranges):
    s = _build(tmp_path, text)
    assert [(x["line"], x["end_line"]) for x in s["section_index"]] == ranges
