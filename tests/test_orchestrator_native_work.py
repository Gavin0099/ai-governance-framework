from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from governance_tools import model_select_dispatch as dispatcher
from governance_tools import orchestrator_delivery as delivery
from governance_tools import orchestrator_native_work as native


TASK = "fix-counter"
SESSION = "fixture-native-worker"
PATCH = """diff --git a/counter.py b/counter.py
--- a/counter.py
+++ b/counter.py
@@ -1 +1 @@
-total = 0
+total = 1
"""
TARGET = hashlib.sha256(PATCH.encode("utf-8")).hexdigest()
REFERENCES = ("results/unit.txt",)
TEST_EVIDENCE = {REFERENCES[0]: "test_counter passed"}
FINDING = {"severity": "P1", "file": "counter.py", "issue": "Missing boundary check",
           "recommendation": "Preserve the lower bound when advancing the counter."}


@pytest.fixture
def worker(tmp_path, monkeypatch):
    """Drive the built-in dispatcher with JSONL and a local native rollout fixture."""
    calls = []
    home = tmp_path / "home"
    rollouts = home / ".codex" / "sessions" / "fixtures"
    rollouts.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
    monkeypatch.setenv("MODEL_SELECT_CODEX_BIN", "codex-worker-fixture")

    def prepare(result=None, *, session=SESSION, model=None, alter=lambda events: events,
                alter_rollout=None, timeout=False):
        def run(command, prompt, cwd, deadline):
            calls.append((command, prompt, cwd, deadline))
            if timeout:
                raise subprocess.TimeoutExpired(command, deadline)
            observed_model = model if model is not None else command[command.index("-m") + 1]
            observed_effort = command[command.index("-c") + 1].split("=", 1)[1]
            events = [
                {"type": "thread.started", "thread_id": session},
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(result)}},
                {"type": "turn.completed", "usage": {
                    "input_tokens": 20, "cached_input_tokens": 5, "output_tokens": 10,
                }},
            ]
            rollout = [
                {"type": "session_meta", "payload": {"id": session}},
                {"type": "turn_context", "payload": {"model": observed_model, "effort": observed_effort}},
            ]
            if alter_rollout is None:
                rollout.append({"type": "response_item", "payload": {
                    "type": "message", "role": "assistant", "phase": "final_answer",
                    "content": [{"type": "output_text", "text": json.dumps(result)}],
                }})
            else:
                rollout = alter_rollout(rollout)
            (rollouts / f"rollout-test-{session}.jsonl").write_text(
                "\n".join(map(json.dumps, rollout)), encoding="utf-8",
            )
            output = "\n".join(line if isinstance(line, str) else json.dumps(line) for line in alter(events))
            return subprocess.CompletedProcess(command, 0, output, "")

        monkeypatch.setattr(dispatcher, "_run_bounded_codex", run)

    # No test can fall through to an actual model launch.
    prepare(timeout=True)
    return prepare, calls


def _request(cwd, **overrides):
    inputs = {"cwd": cwd, "task_id": TASK, "task": "Set the initial counter", "tier": "T2",
              "profile": "gpt-6.1-terra", "allowed_paths": ("counter.py",), "excluded_sessions": ("main",)}
    return native.request_patch(**(inputs | overrides))


def _review(cwd, **overrides):
    inputs = {"cwd": cwd, "task_id": TASK, "task": "Review the counter change", "tier": "T3",
              "profile": "gpt-6.2-sol", "target": TARGET, "patch": PATCH,
              "evidence_refs": REFERENCES, "evidence_text": TEST_EVIDENCE,
              "excluded_sessions": ("main", "implementation-worker")}
    return native.review_patch(**(inputs | overrides))


def _review_result(**overrides):
    body = {"task_id": TASK, "target": TARGET, "verdict": "ACCEPT", "inspected_evidence_refs": list(REFERENCES),
            "findings": [], "reason": ""}
    return body | overrides


def test_request_uses_native_read_only_turn_and_returns_provenance(tmp_path, worker):
    prepare, calls = worker
    prepare({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []})
    source = tmp_path / "counter.py"
    source.write_text("total = 0\n", encoding="utf-8")

    result = _request(tmp_path)

    assert result["status"] == "COMPLETED"
    assert result["patch"] == PATCH
    assert result["repairs"] is None
    assert result["session_id"] == SESSION
    assert result["transport"]["thread_started"] == {"type": "thread.started", "thread_id": SESSION}
    assert result["transport"]["turn_completed"]["usage"]["input_tokens"] == 20
    assert result["audit"]["final_effective_model"] == "gpt-6.1-terra"
    assert result["audit"]["final_effort"] == "medium"
    assert result["audit"]["attempts"][0]["usage"]["cache_read_tokens"] == 5
    assert len(calls) == 1
    command, prompt, cwd, deadline = calls[0]
    assert command[:4] == ["codex-worker-fixture", "exec", "-m", "gpt-6.1-terra"]
    assert command[-4:] == ["-s", "read-only", "--json", "-"]
    assert Path(cwd) == tmp_path.resolve()
    assert deadline == 300
    assert "'new file mode 100644' directly after the 'diff --git' line, then '--- /dev/null'" in prompt
    assert json.loads(prompt.split("\n", 1)[1]) == {
        "task_id": TASK, "task": "Set the initial counter", "approved_paths": ["counter.py"],
    }
    assert source.read_text(encoding="utf-8") == "total = 0\n"


NEW_FILE = """diff --git a/extra.py b/extra.py
index 0000000..6d8856c
--- /dev/null
+++ b/extra.py
@@ -0,0 +1 @@
+extra = 1
"""
FILE_TEXT = " diff --git a/extra.py b/extra.py\n"
CONTEXT_PATCH = PATCH.replace("@@ -1 +1 @@", "@@ -1,3 +1,3 @@") + (
    FILE_TEXT + "--- a/extra.py\n+++ b/extra.py\n"
)


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _commit(cwd):
    _git(cwd, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-qm", "fixture", "--allow-empty")


@pytest.mark.parametrize("status", ["COMPLETED", "HOLD"])
def test_request_supplies_committed_rules_and_binds_their_digest(tmp_path, worker, status):
    relative = "governance/SYSTEM_PROMPT.md"
    raw = "# System prompt\nUse \N{SECTION SIGN}2.2.\n".encode("utf-8")
    path = tmp_path / relative
    path.parent.mkdir()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "core.autocrlf", "true")
    path.write_bytes(raw)
    _git(tmp_path, "add", "--", relative)
    _commit(tmp_path)
    _git(tmp_path, "update-index", "--chmod=+x", "--", relative)
    path.write_bytes(raw.replace(b"\n", b"\r\n"))
    prepare, calls = worker
    prepare({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []},
            timeout=status == "HOLD")

    result = _request(tmp_path, exclusions=("Do not edit governance documents",))

    digest = hashlib.sha256(raw).hexdigest()
    assert result["status"] == status
    assert result["inherited_rules"] == {"path": relative, "sha256": digest}
    _, task_json, rules = calls[0][1].split("\n", 2)
    assert json.loads(task_json) == {
        "task_id": TASK, "task": "Set the initial counter", "approved_paths": ["counter.py"],
        "exclusions": ["Do not edit governance documents"],
    }
    assert f"{relative} (SHA-256 {digest})" in rules
    assert ("Use the root AGENTS.md loaded by the Codex harness. Read it again if your copy is "
            "missing or cut off, or if the task asks for it.") in rules
    assert ("When these rules or the task require them, you may read governance documents, "
            "PLAN.md and memory/01_active_task.md outside approved paths. "
            "The patch may change only approved paths.") in rules
    assert "You may read another AGENTS.md if the task needs it." in rules
    assert ("Read PLAN.md if the task asks for it or if "
            "the supplied boundary is incomplete, stale or conflicting.") in rules
    assert ("The boundary is incomplete if the JSON omits a phase or sprint needed "
            "for the section 2.8 contract output.") in rules
    assert "At startup, read memory/ only if the task needs it." in rules
    assert ("After a context reset, compaction or resume, follow "
            "section 2.2.1 and reload governance/SYSTEM_PROMPT.md.") in rules
    assert rules.endswith("\n\n" + raw.decode("utf-8"))


@pytest.mark.parametrize("committed,checkout", [
    pytest.param(b"# System prompt\nUse the rules.\n", b"# System prompt\r\nUse the rules.\n",
                 id="mixed-line-endings"),
    pytest.param(b"# System prompt\r\n", b"# System prompt\r\r\n", id="extra-cr"),
])
def test_committed_system_prompt_rejects_other_line_ending_changes(tmp_path, committed, checkout):
    relative = "governance/SYSTEM_PROMPT.md"
    path = tmp_path / relative
    path.parent.mkdir()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "core.autocrlf", "false")
    path.write_bytes(committed)
    _git(tmp_path, "add", "--", relative)
    _commit(tmp_path)
    path.write_bytes(checkout)

    assert native._committed_system_prompt(tmp_path.resolve()) is None


@pytest.mark.parametrize("case", [
    "changed", "staged", "staged-symlink", "untracked", "oversized", "non-root",
])
def test_request_keeps_existing_prompt_without_eligible_rules(tmp_path, worker, case):
    _git(tmp_path, "init", "-q")
    _commit(tmp_path)
    prepare, calls = worker
    prepare({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []})
    _request(tmp_path)
    baseline = calls[-1][1]

    relative = "governance/SYSTEM_PROMPT.md"
    path = tmp_path / relative
    path.parent.mkdir()
    raw = b"x" * (64 * 1024 + 1) if case == "oversized" else b"# System prompt\n"
    path.write_bytes(raw)
    if case != "untracked":
        _git(tmp_path, "add", "--", relative)
        _commit(tmp_path)
    if case in ("changed", "staged"):
        path.write_bytes(b"# Changed system prompt\n")
    if case == "staged":
        _git(tmp_path, "add", "--", relative)
        path.write_bytes(raw)

    if case == "staged-symlink":
        oid = subprocess.check_output(
            ["git", "rev-parse", f"HEAD:{relative}"], cwd=tmp_path, text=True,
        ).strip()
        _git(tmp_path, "update-index", "--cacheinfo", f"120000,{oid},{relative}")

    result = _request(path.parent if case == "non-root" else tmp_path)

    assert result["status"] == "COMPLETED"
    assert result["inherited_rules"] is None
    assert calls[-1][1] == baseline
    assert json.loads(baseline.split("\n", 1)[1])["task_id"] == TASK


@pytest.mark.parametrize("raw,kinds,paths", [
    pytest.param(" " + NEW_FILE, ["header_space", "new_file_mode"], ("extra.py",), id="both"),
    pytest.param(" " + PATCH, ["header_space"], ("counter.py",), id="space-only"),
    pytest.param(PATCH, [], ("counter.py",), id="correct"),
    pytest.param(CONTEXT_PATCH, [], ("counter.py", "extra.py"), id="inside-hunk"),
    pytest.param(PATCH + FILE_TEXT + " next context\n", [], ("counter.py", "extra.py"), id="short-hunk"),
    pytest.param(PATCH + "@@ -3 +3 @@\n unchanged\n" + " " + NEW_FILE, [], ("counter.py", "extra.py"),
                 id="context-only-hunk"),
    pytest.param(PATCH + " " + NEW_FILE, [], ("counter.py",), id="unapproved"),
    pytest.param(NEW_FILE + "@@ -0,0 +3 @@\n+extra = 2\n", [], ("extra.py",), id="multiple-new-file-hunks"),
])
def test_repairs_patch_headers_only_when_unambiguous(tmp_path, worker, raw, kinds, paths):
    prepare, calls = worker
    if paths == ("extra.py",):
        _git(tmp_path, "init", "-q")
        _commit(tmp_path)
    elif paths == ("counter.py",):
        (tmp_path / "counter.py").write_text("total = 0\n", encoding="utf-8")
    payload = {"task_id": TASK, "patch": raw, "additions": [], "platform_effects": []}
    prepare(payload)

    result = _request(tmp_path, allowed_paths=paths)

    expected = raw[1:] if kinds else raw
    if "new_file_mode" in kinds:
        expected = NEW_FILE.replace("\n", "\nnew file mode 100644\n", 1)
    assert (result["status"], result["patch"]) == ("COMPLETED", expected)
    assert len(calls) == 1
    if kinds:
        assert result["repairs"] == {
            "raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "patch_sha256": hashlib.sha256(expected.encode()).hexdigest(),
            "changes": [{"kind": kind, "path": paths[0]} for kind in kinds],
        }
        prepare(payload | {"patch": expected})
        again = _request(tmp_path, allowed_paths=paths)
        assert (again["status"], again["patch"], again["repairs"]) == ("COMPLETED", expected, None)
    else:
        assert result["repairs"] is None


def test_request_patch_repairs_only_within_patch_byte_limit(tmp_path, worker):
    _git(tmp_path, "init", "-q")
    _commit(tmp_path)
    prepare, _ = worker
    payload = {"task_id": TASK, "additions": [], "platform_effects": []}

    limit = delivery._PATCH_LIMIT
    assert native._DELIVERY_PATCH_LIMIT == limit

    mode_line = "new file mode 100644\n"
    hunk = "@@ -0,0 +1 @@"
    label = hunk + " " + "\u00e9" * len(mode_line)
    base = NEW_FILE.replace(hunk, label)
    padding = "x" * (limit - len(base.encode("utf-8")))
    raw = NEW_FILE.replace(hunk, label + padding)
    shorter = NEW_FILE.replace(hunk, label + padding[len(mode_line):])
    repaired = shorter.replace("\n", "\n" + mode_line, 1)
    assert len(raw.encode("utf-8")) == len(repaired.encode("utf-8")) == limit

    prepare(payload | {"patch": raw})
    result = _request(tmp_path, allowed_paths=("extra.py",))
    assert (result["status"], result["patch"], result["repairs"]) == ("COMPLETED", raw, None)

    prepare(payload | {"patch": shorter})
    result = _request(tmp_path, allowed_paths=("extra.py",))
    assert (result["status"], result["patch"]) == ("COMPLETED", repaired)
    assert result["repairs"]["changes"] == [{"kind": "new_file_mode", "path": "extra.py"}]


@pytest.mark.parametrize("source", ["total = 0\n", "total = 0\ndiff --git a/extra.py b/extra.py\n"])
def test_plain_spaced_header_after_edited_file_stays_unrepaired(tmp_path, worker, source):
    (tmp_path / "counter.py").write_text(source, encoding="utf-8")
    raw = PATCH + FILE_TEXT + (
        "--- a/extra.py\n"
        "+++ b/extra.py\n"
        "@@ -1 +1 @@\n"
        "-extra = 0\n"
        "+extra = 1\n"
    )
    prepare, _ = worker
    prepare({"task_id": TASK, "patch": raw, "additions": [], "platform_effects": []})

    result = _request(tmp_path, allowed_paths=("counter.py", "extra.py"))

    assert (result["status"], result["patch"], result["repairs"]) == ("COMPLETED", raw, None)


@pytest.mark.parametrize(("prefix", "index_line", "old_start"), [
    pytest.param(
        PATCH.replace("--- a/", "index 1234567..89abcde 100644\n--- a/", 1),
        "index 0000000..6d8856c\n", 0, id="after-edit",
    ),
    pytest.param(NEW_FILE.replace("index 0000000..6d8856c\n", ""), "", 1, id="after-new-file"),
])
def test_spaced_header_for_missing_source_leaves_patch_unrepaired(tmp_path, prefix, index_line, old_start):
    _git(tmp_path, "init", "-q")
    _commit(tmp_path)
    raw = prefix + (
        " diff --git a/new.txt b/new.txt\n"
        f"{index_line}--- a/new.txt\n"
        "+++ b/new.txt\n"
        f"@@ -{old_start},0 +1 @@\n"
        "+new content\n"
    )

    assert native._repair_patch(tmp_path, raw, ("counter.py", "extra.py", "new.txt")) == (raw, [])


def test_whitespace_path_patch_stays_unrepaired(tmp_path):
    _git(tmp_path, "init", "-q")
    _commit(tmp_path)
    path = "b 2020-01-01"
    new_file = NEW_FILE.replace("extra.py", path)
    spaced = PATCH + " " + new_file.replace("\n", "\nnew file mode 100644\n", 1)

    assert native._repair_patch(tmp_path, spaced, ("counter.py", path)) == (spaced, [])
    assert native._repair_patch(tmp_path, new_file, (path,)) == (new_file, [])


@pytest.mark.parametrize("where", ["disk", "index", "HEAD", "unborn", "linked-parent"])
def test_new_file_mode_requires_confirmed_absence(tmp_path, worker, where):
    _git(tmp_path, "init", "-q")
    if where != "unborn":
        _commit(tmp_path)
    path = "extra.py"
    if where == "linked-parent":
        target = tmp_path / "target"
        target.mkdir()
        try:
            (tmp_path / "link").symlink_to(target, target_is_directory=True)
        except (NotImplementedError, OSError) as error:
            pytest.skip(f"cannot create directory symlink: {error}")
        path = "link/extra.py"
    elif where != "unborn":
        (tmp_path / path).write_bytes(b"existing\n")
    if where in {"index", "HEAD"}:
        _git(tmp_path, "add", "--", "extra.py")
        if where == "HEAD":
            _commit(tmp_path)
            _git(tmp_path, "rm", "--cached", "--", "extra.py")
        (tmp_path / "extra.py").unlink()
    raw = NEW_FILE.replace("extra.py", path)
    prepare, _ = worker
    prepare({"task_id": TASK, "patch": raw, "additions": [], "platform_effects": []})

    result = _request(tmp_path, allowed_paths=(path,))

    assert (result["status"], result["patch"], result["repairs"]) == ("COMPLETED", raw, None)


def test_review_binds_exact_patch_evidence_and_high_tier_findings(tmp_path, worker):
    prepare, calls = worker
    report = _review_result(verdict="CHANGES_REQUESTED", findings=[FINDING])
    prepare(report)

    result = _review(tmp_path)

    assert result["status"] == "COMPLETED"
    assert result["review"] == report
    assert result["audit"]["final_tier"] == "T3"
    assert result["audit"]["final_effective_model"] == "gpt-6.2-sol"
    command, prompt, _, _ = calls[0]
    assert "-s" in command and "read-only" in command
    data = json.loads(prompt.split("\n", 1)[1])
    assert data["patch"] == PATCH and data["target"] == TARGET
    assert data["evidence"] == [{
        "ref": REFERENCES[0], "text": TEST_EVIDENCE[REFERENCES[0]],
        "sha256": hashlib.sha256(TEST_EVIDENCE[REFERENCES[0]].encode("utf-8")).hexdigest(),
    }]


@pytest.mark.parametrize(("overrides", "label"), [
    ({"target": "f" * 64}, "frozen UTF-8 patch"),
    ({"excluded_sessions": ()}, "known controller and author"),
    ({"evidence_text": {"unknown/result.txt": "irrelevant"}}, "exactly the required"),
    ({"evidence_text": None, "evidence_refs": ("../external.txt",)}, "unsafe relative path"),
])
def test_review_refuses_unapproved_inputs_before_dispatch(tmp_path, worker, overrides, label):
    _, calls = worker
    with pytest.raises(ValueError, match=label):
        _review(tmp_path, **overrides)
    assert calls == []


@pytest.mark.parametrize("report", [
    _review_result(verdict="ACCEPT_FOR_COMMIT"),
    _review_result(verdict="ACCEPT", findings=[FINDING]),
    _review_result(verdict="CHANGES_REQUESTED"),
    _review_result(verdict="BLOCKED"),
    _review_result(target="f" * 64),
    _review_result(inspected_evidence_refs=[]),
    _review_result(inspected_evidence_refs=[*REFERENCES, "unapproved"]),
    _review_result(inspected_evidence_refs=[*REFERENCES, *REFERENCES]),
])
def test_review_refuses_unverified_or_contradictory_verdict(tmp_path, worker, report):
    prepare, calls = worker
    prepare(report)

    result = _review(tmp_path)

    assert result["status"] == "HOLD"
    assert result["reason"]
    assert result["review"] is None
    assert result["session_id"] is None
    assert result["audit"]["model_verified"] is True
    assert len(calls) == 1


@pytest.mark.parametrize("session", ["main", "Implementation-Worker"])
def test_review_rejects_author_or_controller_native_session(tmp_path, worker, session):
    prepare, calls = worker
    prepare(_review_result(), session=session)

    result = _review(tmp_path)

    assert result["status"] == "HOLD"
    assert "not distinct" in result["reason"]
    assert result["review"] is None
    assert len(calls) == 1


@pytest.mark.parametrize("transform", [
    lambda events: events[:-1],
    lambda events: [*events, events[-1]],
    lambda events: [events[0], events[2], events[1], events[3]],
    lambda events: [*events[:2], {"type": "error", "message": "hook failed"}, *events[2:]],
    lambda events: [*events[:2], {"type": "item.completed", "item": {"type": "file_change"}}, *events[2:]],
    lambda events: [*events[:2], "{malformed-native-record", *events[2:]],
    lambda events: [*events[:2], events[2], *events[2:]],
])
def test_carrier_requires_one_complete_fresh_read_only_turn(tmp_path, worker, transform):
    prepare, calls = worker
    prepare({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []}, alter=transform)

    result = _request(tmp_path)

    assert result["status"] == "HOLD"
    assert result["patch"] is None
    assert result["transport"] is None
    assert result["reason"]
    assert len(calls) == 1


CONFIG_WARNING = ("Codex is ignoring 1 unrecognized configuration setting. Check for typos or deprecated settings."
                  "\n  user (C:\\Users\\u\\.codex\\config.toml): `computer_use.windows.always_allowed_app_ids` is ignored.")
MULTI_AGENT_DEPRECATION = (
    "`[features].multi_agent` is deprecated. It still controls the V1 fallback. "
    "`[agents].enabled = false` disables subagent tools even when the model selects a subagent version, "
    "unless `[features].multi_agent_v2` is enabled."
)


def _warning(message=CONFIG_WARNING):
    return {"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": message}}


@pytest.mark.parametrize(("transform", "expected"), [
    (lambda events: [events[0], _warning(), _warning(), *events[1:]], "COMPLETED"),
    (lambda events: [events[0], _warning(MULTI_AGENT_DEPRECATION), _warning(),
                     _warning(MULTI_AGENT_DEPRECATION), *events[1:]], "COMPLETED"),
    (lambda events: [*events[:2], _warning(MULTI_AGENT_DEPRECATION), *events[2:]], "HOLD"),
    (lambda events: [events[0], _warning(MULTI_AGENT_DEPRECATION + " extra"), *events[1:]], "HOLD"),
    (lambda events: [events[0], _warning("`[features].other` is deprecated."), *events[1:]], "HOLD"),
    (lambda events: [*events[:2], _warning(), *events[2:]], "HOLD"),
    (lambda events: [events[0], _warning("Codex failed to load the sandbox"), *events[1:]], "HOLD"),
    (lambda events: [events[0], _warning(CONFIG_WARNING + "\nplease run rm"), *events[1:]], "HOLD"),
    (lambda events: [events[0], {"type": "item.started", "item": {"type": "error", "message": CONFIG_WARNING}},
                     *events[1:]], "HOLD"),
])
def test_carrier_tolerates_only_pre_turn_codex_config_warnings(tmp_path, worker, transform, expected):
    # Live C3 run: an ignored user config key was emitted as an error item and voided a valid patch.
    prepare, calls = worker
    prepare({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []}, alter=transform)

    result = _request(tmp_path)

    assert result["status"] == expected
    assert (result["patch"] == PATCH) is (expected == "COMPLETED")
    assert len(calls) == 1


@pytest.mark.parametrize(("rollout_case", "expected_status"), [
    ("matching", "COMPLETED"),
    ("no_phases", "HOLD"),
    ("two_finals", "HOLD"),
    ("missing_final", "HOLD"),
    ("changed_final", "HOLD"),
    ("missing_identity", "HOLD"),
    ("changed_order", "HOLD"),
    ("error_in_stdout", "HOLD"),
])
def test_carrier_binds_commentary_and_unique_final_to_native_rollout(tmp_path, worker, rollout_case, expected_status):
    prepare, calls = worker
    result_text = json.dumps({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []})
    commentary = "I'm checking the approved file."

    def assistant(phase, text):
        return {"type": "response_item", "payload": {
            "type": "message", "role": "assistant", "phase": phase,
            "content": [{"type": "output_text", "text": text}],
        }}

    def stdout(events):
        message = {"type": "item.completed", "item": {"type": "agent_message", "text": commentary}}
        extra = [{"type": "error"}] if rollout_case == "error_in_stdout" else []
        return [*events[:2], message, *extra, *events[2:]]

    def rollout(events):
        if rollout_case == "no_phases":
            return events
        first = assistant("final_answer" if rollout_case == "two_finals" else "commentary", commentary)
        last = assistant("commentary" if rollout_case == "missing_final" else "final_answer",
                         result_text + " " if rollout_case == "changed_final" else result_text)
        if rollout_case == "missing_identity":
            events = events[1:]
        return [*events, *([last, first] if rollout_case == "changed_order" else [first, last])]

    prepare({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []}, alter=stdout, alter_rollout=rollout)
    result = _request(tmp_path)
    assert result["status"] == expected_status
    assert result["patch"] == (PATCH if expected_status == "COMPLETED" else None)
    assert len(calls) == 1


@pytest.mark.parametrize("phase", [None, "commentary"])
def test_single_message_still_requires_a_bound_final_answer(tmp_path, worker, phase):
    prepare, calls = worker
    payload = {"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []}

    def rollout(events):
        if phase is None:
            return events
        return [*events, {"type": "response_item", "payload": {
            "type": "message", "role": "assistant", "phase": phase,
            "content": [{"type": "output_text", "text": json.dumps(payload)}],
        }}]

    prepare(payload, alter_rollout=rollout)
    result = _request(tmp_path)
    assert result["status"] == "HOLD"
    assert result["patch"] is None
    assert "could not be bound" in result["reason"]
    assert len(calls) == 1


@pytest.mark.parametrize("proposal", [
    {"task_id": TASK, "patch": PATCH.replace("counter.py", "unauthorized.py"), "additions": [], "platform_effects": []},
    {"task_id": TASK, "patch": PATCH + PATCH, "additions": [], "platform_effects": []},
    {"task_id": "other", "patch": PATCH, "additions": [], "platform_effects": []},
    {"task_id": TASK, "patch": PATCH + "a" * (96 * 1024), "additions": [], "platform_effects": []},
])
def test_request_refuses_unbound_or_oversized_patch(tmp_path, worker, proposal):
    prepare, calls = worker
    prepare(proposal)

    result = _request(tmp_path)

    assert result["status"] == "HOLD"
    assert result["patch"] is None
    assert result["repairs"] is None
    assert len(calls) == 1


def test_model_mismatch_and_timeout_hold_without_replacement(tmp_path, worker):
    prepare, calls = worker
    prepare({"task_id": TASK, "patch": PATCH, "additions": [], "platform_effects": []}, model="gpt-6.2-sol")
    mismatch = _request(tmp_path)
    assert mismatch["status"] == "HOLD" and mismatch["session_id"] is None
    assert "telemetry_verification_failed" in mismatch["reason"]
    assert len(calls) == 1

    prepare(timeout=True)
    timed_out = _request(tmp_path)
    assert timed_out["status"] == "HOLD" and timed_out["patch"] is None
    assert timed_out["audit"]["hold_reason"] == "codex_dispatch_unconfirmed"
    assert len(calls) == 2


def test_out_of_tier_profile_cannot_launch(tmp_path, worker):
    _, calls = worker
    result = _request(tmp_path, profile="gpt-6-luna")
    assert result["status"] == "HOLD"
    assert not result["audit"]["executed"]
    assert calls == []
