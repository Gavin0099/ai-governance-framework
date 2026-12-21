"""Acceptance oracles come from the requested PLAN fidelity contract.

Live PLAN coordinates follow its outline and checkbox lines. Historical
ranges remain a reviewed inventory of the immutable archived input.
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


# Live PLAN checks derive coordinates from its outline and checkbox lines.
# Historical inventories below remain fixed to their original input.
def section_range(lines, heading):
    matches = [(n, len(m[1])) for n, line in enumerate(lines, 1)
               if (m := re.fullmatch(r"(#{1,6}) (.+)", line)) and m[2].startswith(heading)]
    (start, level), = matches
    end = next((n - 1 for n in range(start + 1, len(lines) + 1)
                if (m := re.match(r"^(#{1,6}) ", lines[n - 1])) and len(m[1]) <= level), len(lines))
    while end > start and not lines[end - 1].strip():
        end -= 1
    return start, end


def checkbox_ranges(lines, markers):
    # Current PLAN has top-level checkboxes; include indented continuations.
    ranges = {}
    for n, line in enumerate(lines, 1):
        if not re.match(rf"^- \[[{markers}]\] ", line):
            continue
        end = n
        while end < len(lines) and lines[end].startswith(("  ", "\t")):
            end += 1
        ranges[n] = end
    return ranges


def current_constraint_ranges(lines):
    headings = ("Canonical Planning Surface", "Active Claim Boundaries", "Phase Overview",
                "Standing constraints", "Authorized R0 specification", "Authorized R0 implementation")
    ranges = [section_range(lines, heading) for heading in headings]
    start, end = section_range(lines, "Authorizations And Owner Decisions")
    claim = next(n for n in range(start, end + 1) if lines[n - 1].startswith("Claim ceiling:"))
    return [(claim, end), *ranges]


# Keep the pre-cutover oracles on the original multiline input. The archive
# is a regression fixture only. It is never merged into current sprint state.
BASE_OPEN_RANGES = {
    69: 69, 70: 70, 71: 71, 72: 72, 73: 73,
    79: 79, 2154: 2167, 2175: 2182, 2190: 2202, 2215: 2221,
    2229: 2234, 2242: 2247, 2255: 2266, 2286: 2290, 2298: 2305,
    2313: 2316, 2324: 2327, 2335: 2342, 2360: 2363, 2371: 2378,
    2386: 2390, 2412: 2417, 3312: 3312,
}
# Explicit named safety sections plus inline claim paragraphs. Their bodies,
# including tables, wrapped conditions and nested sections, are the oracle.
# These ranges cover the reviewed verbatim condition/scope excerpts after the
# history cutover; completed-source limits also have a relocation inventory in
# test_plan_summary_completed_boundaries. No range is derived from the parser.
BASE_CONSTRAINT_RANGES = [
    (3, 26), (30, 30), (89, 90), (81, 81), (85, 85), (94, 94), (96, 102),
    (104, 109), (111, 117), (119, 123), (125, 130), (132, 138),
    (140, 142), (144, 146), (150, 150), (152, 165), (169, 169),
    (171, 182), (186, 186), (188, 202), (206, 206), (208, 220),
    (224, 224), (226, 235), (239, 239), (241, 265), (269, 269),
    (271, 292), (296, 296), (298, 338), (342, 342), (344, 370),
    (374, 374), (376, 409), (413, 413), (415, 442), (446, 446),
    (448, 462), (466, 466), (468, 485), (487, 501), (503, 516),
    (518, 532), (534, 544), (548, 548), (550, 563), (567, 567),
    (569, 575), (577, 585), (587, 599), (601, 608), (610, 615),
    (619, 619), (621, 634), (636, 649), (651, 654), (656, 667),
    (671, 671), (673, 677), (679, 690), (692, 714), (716, 720),
    (722, 740), (742, 748), (750, 765), (769, 769), (771, 776),
    (778, 783), (785, 797), (799, 806), (808, 812), (814, 835),
    (837, 846), (848, 862), (864, 899), (901, 904), (906, 909),
    (918, 918), (920, 929), (931, 938), (940, 945), (947, 950),
    (952, 956), (958, 962), (964, 968), (970, 973), (975, 991),
    (993, 999), (1001, 1006), (1008, 1014), (1018, 1018), (1020, 1030),
    (1032, 1040), (1042, 1049), (1051, 1055), (1057, 1066), (1068, 1073),
    (1075, 1081), (1083, 1090), (1092, 1103), (1105, 1114), (1116, 1122),
    (1124, 1131), (1133, 1139), (1141, 1145), (1147, 1151), (1153, 1158),
    (1160, 1166), (1168, 1173), (1175, 1182), (1186, 1186), (1188, 1206),
    (1208, 1218), (1220, 1233), (1235, 1247), (1249, 1262), (1264, 1283),
    (1287, 1287), (1289, 1302), (1304, 1330), (1332, 1347), (1351, 1351),
    (1353, 1357), (1359, 1373), (1375, 1389), (1391, 1395), (1397, 1415),
    (1417, 1463), (1465, 1506), (1508, 1529), (1531, 1542), (1544, 1561),
    (1563, 1574), (1576, 1593), (1595, 1610), (1612, 1617), (1619, 1624),
    (1626, 1630), (1632, 1635), (1637, 1644), (1646, 1651), (1653, 1660),
    (1662, 1669), (1671, 1674), (1676, 1679), (1681, 1686), (1688, 1693),
    (1695, 1697), (1699, 1715), (1719, 1719), (1721, 1724), (1726, 1736),
    (1738, 1745), (1749, 1749), (1751, 1755), (1757, 1759), (1761, 1763),
    (1765, 1767), (1769, 1774), (1776, 1778), (1780, 1782), (1784, 1787),
    (1789, 1794), (1796, 1800), (1802, 1804), (1806, 1808), (1810, 1814),
    (1816, 1818), (1820, 1825), (1827, 1829), (1831, 1833), (1835, 1839),
    (1841, 1844), (1846, 1848), (1850, 1853), (1855, 1858), (1860, 1862),
    (1864, 1867), (1869, 1871), (1873, 1876), (1878, 1880), (1882, 1886),
    (1888, 1892), (1894, 1896), (1898, 1901), (1903, 1946), (1948, 1950),
    (1952, 1955), (1959, 1959), (1961, 1966), (1968, 1973), (1975, 1979),
    (1981, 1984), (1986, 1990), (1992, 1996), (2000, 2000), (2002, 2007),
    (2009, 2015), (2017, 2021), (2023, 2028), (2030, 2035), (2037, 2042),
    (2044, 2050), (2054, 2054), (2056, 2059), (2061, 2066), (2070, 2070),
    (2072, 2076), (2078, 2084), (2088, 2089), (2091, 2093),
    (2099, 2099), (2110, 2110), (2111, 2111),
    (2123, 2123), (2125, 2138), (2140, 2140), (2142, 2142), (2146, 2146),
    (2150, 2150), (2171, 2171), (2186, 2186), (2204, 2207),
    (2211, 2211), (2225, 2225),
    (2238, 2238), (2251, 2251), (2270, 2270), (2274, 2278), (2282, 2282),
    (2294, 2294), (2309, 2309), (2320, 2320), (2331, 2331), (2346, 2346),
    (2350, 2352), (2356, 2356), (2367, 2367), (2382, 2382), (2394, 2394),
    (2398, 2404), (2408, 2408), (2423, 2423), (2425, 2432), (2440, 2445),
    (2447, 2451), (2453, 2457), (2459, 2464), (2466, 2471), (2473, 2478),
    (2480, 2485), (2487, 2491), (2493, 2498), (2500, 2505), (2507, 2527),
    (2529, 2543), (2545, 2549), (2551, 2555), (2557, 2561), (2563, 2568),
    (2570, 2573), (2575, 2578), (2580, 2583), (2585, 2590), (2594, 2594),
    (2596, 2602), (2604, 2609), (2611, 2616), (2618, 2628), (2630, 2636),
    (2638, 2645), (2647, 2654), (2656, 2662), (2664, 2674), (2676, 2687),
    (2689, 2703), (2705, 2710), (2714, 2714), (2716, 2722), (2724, 2729),
    (2731, 2737), (2739, 2748), (2750, 2760), (2762, 2770), (2772, 2782),
    (2784, 2795), (2799, 2799), (2801, 2804), (2806, 2809), (2811, 2813),
    (2815, 2817), (2819, 2822), (2824, 2828), (2830, 2834), (2836, 2840),
    (2842, 2847), (2849, 2854), (2858, 2858), (2860, 2864), (2866, 2871),
    (2873, 2877), (2879, 2883), (2887, 2887), (2889, 2895), (2897, 2906),
    (2908, 2916), (2918, 2924), (2926, 2934), (2936, 2938), (2940, 2953),
    (2957, 2957), (2959, 2969), (2971, 2976), (2978, 2987), (2991, 2991),
    (2993, 2998), (3000, 3004), (3006, 3010), (3012, 3016), (3018, 3025),
    (3027, 3035), (3037, 3044), (3046, 3048), (3050, 3079), (3081, 3092),
    (3096, 3096), (3098, 3105), (3107, 3116), (3118, 3126), (3128, 3138),
    (3142, 3142), (3144, 3148), (3150, 3154), (3156, 3161), (3163, 3167),
    (3169, 3174), (3176, 3180), (3182, 3186), (3190, 3190), (3192, 3194),
    (3196, 3198), (3200, 3202), (3204, 3207), (3209, 3213), (3215, 3219),
    (3221, 3225), (3227, 3230), (3232, 3236), (3238, 3241), (3243, 3246),
    (3248, 3251), (3257, 3257), (3259, 3266), (3268, 3276), (3278, 3283),
    (3285, 3290), (3292, 3304), (3316, 3316), (3318, 3320), (3322, 3324),
    (3326, 3328), (3330, 3332), (3334, 3336), (3338, 3343), (3345, 3350),
    (3352, 3361), (3367, 3367), (3369, 3373), (3375, 3393), (3399, 3399),
    (3401, 3401), (3403, 3410), (3415, 3415), (3417, 3420), (3422, 3425),
    (3427, 3430), (3432, 3435), (3437, 3440), (3442, 3445), (3447, 3457),
]


BASE_DECISIONS = [
    92, 87, 148, 167, 184, 204, 222, 237, 267, 294,
    340, 372, 411, 444, 464, 546, 565, 669, 767, 916,
    1016, 1285, 1717, 1747, 1957, 1998, 2052, 2068, 2086, 2421,
    2592, 2712,
]
HISTORY = "docs/status/plan-history-2026-12-14-841ae2db.md"


def archived_plan(directory):
    lines = (ROOT / HISTORY).read_text(encoding="utf-8").splitlines(keepends=True)
    assert lines[9].strip() == "````markdown" and lines[-1].strip() == "````"
    body = "".join(lines[10:-1]).encode("utf-8")
    # git show 841ae2db:PLAN.md, with checkout line endings normalized.
    assert hashlib.sha256(body).hexdigest() == "00fcb67e048372cc0abd714f80c04b0bfe2cfc9b10035a9fc6a81abff285e271"
    path = directory / "PLAN.md"
    path.write_bytes(body)
    return path


@pytest.fixture(scope="module", params=["current", "841ae2db"])
def plan_path(request, tmp_path_factory):
    if request.param == "current":
        return PLAN
    return archived_plan(tmp_path_factory.mktemp("prior-plan"))


@pytest.fixture(scope="module")
def real_summary(plan_path):
    return plan_summary.build_plan_summary(plan_path, ROOT)


def _build(tmp_path, text):
    plan = tmp_path / "PLAN.md"
    plan.write_text(text, encoding="utf-8")
    return plan_summary.build_plan_summary(plan, tmp_path)


def test_real_plan_every_current_checkbox_has_exact_full_text_and_lines(real_summary, plan_path):
    lines = plan_path.read_text(encoding="utf-8").splitlines()
    # No unchecked/in-progress examples occur in the current file's historical
    # sections. Scan the actual file independently to catch any newly lost item.
    observed = {n for n, line in enumerate(lines, 1) if re.match(r"\s*- \[[ >~]\]", line)}
    ranges = checkbox_ranges(lines, " >~") if plan_path == PLAN else BASE_OPEN_RANGES
    assert observed == set(ranges), "Review the inventory when PLAN changes"
    actual = {item["line"]: item for item in real_summary["open_items"]}
    assert set(actual) == observed
    human = plan_summary.format_human(real_summary)
    for start, end in ranges.items():
        expected = "\n".join(lines[start - 1:end])
        assert actual[start]["end_line"] == end
        assert actual[start]["text"] == expected
        assert expected in human
        assert f"PLAN.md:{start}-{end}" in human
    if plan_path == PLAN:
        p3_start, p3_end = section_range(lines, "P3 - ")
        p3 = next(n for n in ranges if p3_start < n <= p3_end)
        sprint_start, sprint_end = section_range(lines, "Current Sprint")
        # Plain Controller notes cannot surface as tasks; checkbox status and
        # source coordinates must agree throughout the live PLAN.
        sprint_checkboxes = {n for n in ranges if sprint_start < n <= sprint_end}
        assert {n for n in actual if sprint_start < n <= sprint_end} == sprint_checkboxes
        for n, item in actual.items():
            assert item["status"] == ("open" if lines[n - 1].startswith("- [ ]") else "in_progress")
    else:
        p3 = 2360
        assert actual[79]["status"] == "in_progress"
    assert actual[p3]["priority"] == "P3"
    if plan_path == PLAN:
        counts = {"P0": 0, "P1": 0, "P2": 0}
        priority = None
        for line in lines:
            if line.startswith("## "):
                priority = None
            if match := re.match(r"### (P[0-3]) - ", line):
                priority = match[1]
            if priority in counts and line.startswith("- [ ] "):
                counts[priority] += 1
        assert real_summary["backlog_open"] == counts
    else:
        assert real_summary["backlog_open"] == {"P0": 0, "P1": 5, "P2": 8}
    assert state_generator.parse_backlog_counts("\n".join(lines)) == real_summary["backlog_open"]


def test_real_plan_constraint_sections_carry_content_not_just_titles(real_summary, plan_path):
    lines = plan_path.read_text(encoding="utf-8").splitlines()
    human = plan_summary.format_human(real_summary)
    ranges = current_constraint_ranges(lines) if plan_path == PLAN else BASE_CONSTRAINT_RANGES
    for start, end in ranges:
        # Ignore terminal blank lines when the merged excerpt stops at the last
        # substantive line; every source content line must remain verbatim.
        expected = "\n".join(lines[start - 1:end]).rstrip()
        assert expected in human, f"Missing safety content at PLAN.md:{start}-{end}"
        assert any(span["line"] <= start and span["end_line"] >= end - (not lines[end - 1].strip())
                   for span in real_summary["carried_sections"])


def test_real_plan_index_is_valid_gap_free_and_contains_every_markdown_heading(real_summary, plan_path):
    lines = plan_path.read_text(encoding="utf-8").splitlines()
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
        "sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
        "bytes": len(plan_path.read_bytes()), "lines": len(lines),
    }


def test_real_plan_decisions_have_date_effect_and_source_range(real_summary, plan_path):
    lines = plan_path.read_text(encoding="utf-8").splitlines()
    decisions = {d["line"]: d for d in real_summary["decision_index"]}
    # Owner direction and the retained R0 decisions. Prior grants live in
    # the immutable history snapshot linked by the current plan.
    required = ([section_range(lines, heading)[0] for heading in (
        "Authorizations And Owner Decisions", "Authorized R0 specification", "Authorized R0 implementation")]
        if plan_path == PLAN else BASE_DECISIONS)
    for start in required:
        decision = decisions[start]
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", decision["date"])
        assert decision["effect"]
        assert "\n" not in decision["effect"]
        assert start <= decision["effect_line"] <= decision["end_line"] <= len(lines)
        assert decision["heading"] in " ".join(lines[start - 1:start + 2])


def test_real_plan_legacy_keys_keep_types_and_phase_e_uses_current_sprint(real_summary, plan_path):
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
    if plan_path == PLAN:
        lines = plan_path.read_text(encoding="utf-8").splitlines()
        active_phase, = [m[1] for line in lines if (m := re.match(r"- \[[>~]\] Phase ([A-Z]):", line))]
        assert real_summary["current_phase"]["id"] == f"Phase{active_phase}"
    else:
        assert real_summary["current_phase"]["id"] == "PhaseE"
    if plan_path != PLAN:
        assert len(real_summary["open_sprint_items"]) == 6
        assert real_summary["open_phase_e_tasks"] == real_summary["open_sprint_items"]
        assert "Wave A" in real_summary["open_sprint_items"][0]
        assert any("reviewable" in item for item in real_summary["open_sprint_items"])
        return
    start, end = section_range(lines, "Current Sprint")
    expected_sprint = [line[6:] for line in lines[start:end] if re.match(r"^- \[[ >~]\] ", line)]
    assert real_summary["open_sprint_items"] == expected_sprint
    assert real_summary["open_phase_e_tasks"] == expected_sprint


def test_current_summary_retains_original_limits_and_pending_sources(fd7_plan):
    # Historical limits and pending IDs are a frozen compatibility oracle.
    human = plan_summary.format_human(plan_summary.build_plan_summary(fd7_plan, ROOT))
    units = re.findall(r"^\| (F\d+) ", human, re.MULTILINE)
    assert units == [f"F{n:02d}" for n in range(1, 31)]
    # The ten-line archive header shifts the reviewed source coordinates.
    for span in ("26-L36", "44-L49", "76-L84", "86-L92", "93-L2104", "2105-L2152",
                 "2429-L3262", "3263-L3314", "3324-L3404", "3421-L3467", "3469-L3514"):
        assert f"({HISTORY}#L{span})" in human
    pending = {
        "M1738": (2158, 2177), "M0515": (2219, 2231), "M0520": (2233, 2244),
        "M0524": (2246, 2257), "M0539": (2259, 2276), "M0363": (2179, 2192),
        "M0388": (2194, 2217), "M1300": (2290, 2300), "M1625": (2302, 2315),
        "M1631": (2317, 2326), "M1769": (2328, 2337), "M1771": (2339, 2352),
        "M2928": (2416, 2427), "M2743": (2364, 2373), "M2745": (2375, 2388),
        "M2756": (2390, 2414),
    }
    for key, (start, end) in pending.items():
        assert f"[{key}]({HISTORY}#L{start}-L{end})" in human
    for limit in ("#426 仍延後", "Owner 另行唯讀授權", "升級或 HOLD", "#376 H5 凍結",
                  "o300-batch2-r04-rework-and-prep-2026-12-10.md#L290-L297",
                  "#363、#342、#404", "不得夾帶執行期帳本", "收費後失敗有漏計風險",
                  "未核銷不得續跑", "實作仍須另批", "核實模型、成果",
                  "每組 20 Credits", "安全退步即停", "原有授權只適用其指定範圍與期限"):
        assert limit in human
    for unit in ("F27", "F28", "F29"):
        assert re.search(rf"^\| {unit} [^|]+\| 延後 \| #426 ", human, re.MULTILINE)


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
