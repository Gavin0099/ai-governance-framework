"""The session-start PLAN snapshot must not depend on PyYAML (#327).

The Codex and Copilot SessionStart adapters run the snapshot with `python -I`,
which hides user-site packages. PyYAML is only needed to compare the workflow
files of maintenance PRs, so a missing PyYAML must cost that comparison alone:
the snapshot still works and an unread workflow never qualifies as maintenance.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools import passive_maintenance as maintenance

ROOT = Path(__file__).resolve().parents[1]
BLOCK = "import sys; sys.modules['yaml'] = None; sys.path.insert(0, sys.argv[1]); "


def isolated(code, cwd):
    return subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", BLOCK + code, str(ROOT)], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", timeout=60)


def test_the_snapshot_works_without_yaml(tmp_path, fd7_plan):
    (tmp_path / "PLAN.md").write_bytes(Path(fd7_plan).read_bytes())
    done = isolated("from governance_tools.plan_current_state import main; sys.exit(main([]))", tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("Current State\n")


def runner_for(text):
    raw = text.encode("utf-8")
    return lambda command, timeout: json.dumps({
        "type": "file", "encoding": "base64", "size": len(raw), "content": base64.b64encode(raw).decode()})


def test_a_workflow_that_cannot_be_parsed_raises_instead_of_passing(tmp_path):
    done = isolated(
        "import base64, json; from governance_tools import passive_maintenance as m; raw = b'a: 1\\n'; "
        "row = json.dumps({'type': 'file', 'encoding': 'base64', 'size': 5, 'content': base64.b64encode(raw).decode()})\n"
        "try: m._workflow(lambda command, timeout: row, 'o/r', 'w.yml', 'x')\n"
        "except ImportError: print('refused')", tmp_path)
    assert done.stdout.strip() == "refused", done.stderr


@pytest.mark.parametrize("text", ["a: 1\na: 2\n", "a: &x 1\nb: *x\n", "a: {<<: {b: 1}}\n", "a: 1\n---\nb: 2\n"])
def test_ambiguous_workflows_are_still_refused(text):
    with pytest.raises(Exception, match="duplicate|anchors|merge|single document"):
        maintenance._workflow(runner_for(text), "o/r", "w.yml", "x")


def test_a_plain_workflow_still_parses():
    assert maintenance._workflow(runner_for("on: push\njobs: {a: 1}\n"), "o/r", "w.yml", "x")["jobs"] == {"a": 1}
