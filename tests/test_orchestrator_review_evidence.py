from __future__ import annotations

import json

from governance_tools import orchestrator_delivery as delivery
from governance_tools.orchestrator_native_work import _MAX_EVIDENCE_BYTES

# A reviewer that receives only the patch hunks and a pass count cannot judge a
# change inside a large file. When a scoped file is too large to include, the
# evidence keeps its digest and adds line-numbered excerpts: the changed regions
# of each candidate file, and the oracle test lines that use what the patch adds.
# The total evidence budget stays unchanged.


def _write(root, name, lines):
    path = root / name
    path.write_bytes("".join(line + "\n" for line in lines).encode("utf-8"))
    return path


def _hunk(name, number, old, new):
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            f"@@ -{number} +{number} @@\n-{old}\n+{new}\n")


def _evidence(root, scope, tests, patch):
    files = delivery._scoped_files(root, set(scope) | set(tests))
    evidence = {
        "candidate_sha256": "a" * 64,
        "checks": {"status": "COMPLETED", "attempts": [{"rc": 0, "stdout": "3 passed in 0.10s\n"}]},
    }
    proposals = [{"ref": "memory/run/dispatch-1.json", "patch_sha256": "b" * 64}]
    text = delivery._review_test_evidence(
        root, evidence, set(scope), tuple(tests), delivery._files_digest(files), proposals, patch=patch,
    )
    assert len(text) <= _MAX_EVIDENCE_BYTES
    return json.loads(text), files


def _line(excerpts, number):
    for excerpt in excerpts:
        lines = excerpt["text"].split("\n")
        if excerpt["start_line"] <= number < excerpt["start_line"] + len(lines):
            return lines[number - excerpt["start_line"]]
    return None


def test_large_files_carry_bound_excerpts_of_the_change_and_its_oracle(tmp_path):
    module = [f"value_{index} = {index}" for index in range(1, 2001)]
    module[4] = "value_5 = 5  # page break  inside a line"
    module[999] = "value_1000 = 'lean_marker'"
    _write(tmp_path, "module.py", module)
    oracle = [f"# filler line {index}" for index in range(1, 2001)]
    oracle[1499] = "    assert configured == 'lean_marker'"
    _write(tmp_path, "test_module.py", oracle)

    summary, files = _evidence(tmp_path, ["module.py"], ["test_module.py"],
                               _hunk("module.py", 1000, "value_1000 = 1000", "value_1000 = 'lean_marker'"))

    candidate = summary["candidate_outputs"]["module.py"]
    assert candidate["status"] == "omitted_size" and candidate["sha256"] == files["module.py"][0]
    assert _line(candidate["excerpts"], 1000) == "value_1000 = 'lean_marker'"
    assert _line(candidate["excerpts"], 990) == "value_990 = 990"
    assert _line(candidate["excerpts"], 1010) == "value_1010 = 1010"
    assert _line(candidate["excerpts"], 1) is None

    test_source = summary["oracle_sources"]["test_module.py"]
    assert test_source["status"] == "omitted_size" and test_source["sha256"] == files["test_module.py"][0]
    assert _line(test_source["excerpts"], 1500) == "    assert configured == 'lean_marker'"
    assert _line(test_source["excerpts"], 1) is None


def test_many_changed_regions_stay_within_the_evidence_budget(tmp_path):
    module = [f"value_{index} = {index}" for index in range(1, 4001)]
    patch = ""
    for number in range(10, 4001, 20):
        module[number - 1] = f"value_{number} = 'changed_{number}'"
        patch += _hunk("module.py", number, f"value_{number} = {number}", f"value_{number} = 'changed_{number}'")
    _write(tmp_path, "module.py", module)
    _write(tmp_path, "test_module.py", ["def test_value():", "    assert True"])

    summary, files = _evidence(tmp_path, ["module.py"], ["test_module.py"], patch)

    candidate = summary["candidate_outputs"]["module.py"]
    assert candidate["status"] == "omitted_size" and candidate["sha256"] == files["module.py"][0]
    # A merged region larger than the budget is shortened, not dropped.
    assert _line(candidate["excerpts"], 10) == "value_10 = 'changed_10'"
    assert summary["oracle_sources"]["test_module.py"]["status"] == "included"


def test_quoted_git_paths_and_carriage_returns_keep_their_excerpts(tmp_path):
    name = "m\u00f3dulo.py"
    module = [f"value_{index} = {index}\r" for index in range(1, 2001)]
    module[999] = "value_1000 = 'quoted'\r"
    _write(tmp_path, name, module)
    _write(tmp_path, "test_module.py", ["def test_value():", "    assert True"])
    # Git C-quotes the non-ASCII path in the patch headers.
    old, new = r'"a/m\303\263dulo.py"', r'"b/m\303\263dulo.py"'
    patch = (f"diff --git {old} {new}\n--- {old}\n+++ {new}\n"
             "@@ -1000 +1000 @@\n-value_1000 = 1000\r\n+value_1000 = 'quoted'\r\n")

    summary, _ = _evidence(tmp_path, [name], ["test_module.py"], patch)

    excerpts = summary["candidate_outputs"][name]["excerpts"]
    assert _line(excerpts, 1000) == "value_1000 = 'quoted'\r"


def test_added_line_starting_with_plus_plus_is_not_a_file_header(tmp_path):
    module = [f"value_{index} = {index}" for index in range(1, 2001)]
    module[99] = "++ counter"
    module[1499] = "value_1500 = 'later'"
    _write(tmp_path, "module.py", module)
    _write(tmp_path, "test_module.py", ["def test_value():", "    assert True"])
    patch = (_hunk("module.py", 100, "value_100 = 100", "++ counter")
             + "@@ -1500 +1500 @@\n-value_1500 = 1500\n+value_1500 = 'later'\n")

    summary, _ = _evidence(tmp_path, ["module.py"], ["test_module.py"], patch)

    excerpts = summary["candidate_outputs"]["module.py"]["excerpts"]
    assert _line(excerpts, 100) == "++ counter"
    assert _line(excerpts, 1500) == "value_1500 = 'later'"


def test_header_tab_after_a_path_with_spaces_is_not_part_of_the_name(tmp_path):
    module = [f"value_{index} = {index}" for index in range(1, 2001)]
    module[999] = "value_1000 = 'spaced'"
    _write(tmp_path, "my module.py", module)
    _write(tmp_path, "test_module.py", ["def test_value():", "    assert True"])
    patch = ("diff --git a/my module.py b/my module.py\n--- a/my module.py\t\n+++ b/my module.py\t\n"
             "@@ -1000 +1000 @@\n-value_1000 = 1000\n+value_1000 = 'spaced'\n")

    summary, _ = _evidence(tmp_path, ["my module.py"], ["test_module.py"], patch)

    excerpts = summary["candidate_outputs"]["my module.py"]["excerpts"]
    assert _line(excerpts, 1000) == "value_1000 = 'spaced'"


def test_long_leading_context_is_trimmed_before_the_changed_line(tmp_path):
    module = [f"value_{index} = '" + "x" * 2000 + "'" for index in range(1, 2001)]
    module[999] = "value_1000 = 'focus'"
    _write(tmp_path, "module.py", module)
    _write(tmp_path, "test_module.py", ["def test_value():", "    assert True"])

    summary, _ = _evidence(tmp_path, ["module.py"], ["test_module.py"],
                           _hunk("module.py", 1000, "value_1000 = 'old'", "value_1000 = 'focus'"))

    excerpts = summary["candidate_outputs"]["module.py"]["excerpts"]
    assert _line(excerpts, 1000) == "value_1000 = 'focus'"


def test_hunk_context_lines_are_not_mistaken_for_the_change(tmp_path):
    module = [f"value_{index} = '" + "x" * 6000 + "'" for index in range(1, 2001)]
    module[999] = "value_1000 = 'focus'"
    _write(tmp_path, "module.py", module)
    _write(tmp_path, "test_module.py", ["def test_value():", "    assert True"])
    context = [" " + module[index] for index in range(996, 999)]
    after = [" " + module[index] for index in range(1000, 1003)]
    patch = ("diff --git a/module.py b/module.py\n--- a/module.py\n+++ b/module.py\n"
             "@@ -997,7 +997,7 @@\n" + "\n".join(context) + "\n-value_1000 = 'old'\n+value_1000 = 'focus'\n"
             + "\n".join(after) + "\n")

    summary, _ = _evidence(tmp_path, ["module.py"], ["test_module.py"], patch)

    excerpts = summary["candidate_outputs"]["module.py"]["excerpts"]
    assert _line(excerpts, 1000) == "value_1000 = 'focus'"


def test_escaped_text_is_shortened_by_rendered_size_not_dropped(tmp_path):
    # Each non-ASCII character renders as a six-byte JSON escape.
    module = [f"value_{index} = '" + "é" * 40 + "'" for index in range(1, 4001)]
    patch = ""
    for number in range(10, 4001, 20):
        module[number - 1] = f"value_{number} = 'changed_{number}'"
        patch += _hunk("module.py", number, f"value_{number} = 'old'", f"value_{number} = 'changed_{number}'")
    _write(tmp_path, "module.py", module)
    _write(tmp_path, "test_module.py", ["def test_value():", "    assert True"])

    summary, _ = _evidence(tmp_path, ["module.py"], ["test_module.py"], patch)

    excerpts = summary["candidate_outputs"]["module.py"]["excerpts"]
    assert _line(excerpts, 10) == "value_10 = 'changed_10'"
