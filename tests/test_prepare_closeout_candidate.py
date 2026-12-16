"""Preparation qualification in disposable, committed local submodule consumers.

No formal closeout, gate, promotion or consumer activation is executed here.
"""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from governance_tools import prepare_closeout_candidate as preparation
from governance_tools.prepare_closeout_candidate import render_inputs, PreparationError
from runtime_hooks.core._canonical_closeout import build_candidate_artifact, write_candidate

FRAMEWORK = Path(__file__).resolve().parents[1]
SUBMODULE = "SubModule/framework with spaces"
ENTRY = "governance_tools/prepare_closeout_candidate.py"
SOURCES = [ENTRY, "governance_tools/shared_closeout_ownership.py",
           "runtime_hooks/core/_git_environment.py",
           "governance_tools/framework_versioning.py", "runtime_hooks/core/_canonical_closeout.py",
           "runtime_hooks/adapters/codex/session_start.py", "runtime_hooks/core/_bound_session_start.py",
           "runtime_hooks/adapters/copilot/lifecycle.py", "governance_tools/session_end_hook.py"]
INPUT = dict(task_intent="Check summary delivery", work_summary="Inspected evidence.txt; 摘要保存。",
             tools_used=["read"], artifacts_referenced=["evidence.txt"], open_risks=[],
             checks_run="NONE", not_done="Consumer activation remains pending",
             recommended_memory_update="NO_UPDATE")
COPILOT_GIT_ENV = {
    "GIT_ASKPASS": "", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
    "GIT_EDITOR": "false", "GIT_PAGER": "cat", "GIT_CONFIG_COUNT": "3",
    "GIT_CONFIG_KEY_0": "safe.bareRepository", "GIT_CONFIG_VALUE_0": "explicit",
    "GIT_CONFIG_KEY_1": "credential.interactive", "GIT_CONFIG_VALUE_1": "never",
    "GIT_CONFIG_KEY_2": "core.fsmonitor", "GIT_CONFIG_VALUE_2": "false",
}
VSCODE_COPILOT_GIT_ENV = {
    **COPILOT_GIT_ENV,
    "GIT_ASKPASS": "/vscode/askpass.sh",
    "GIT_CONFIG_COUNT": "4",
    "GIT_CONFIG_KEY_3": "credential.interactive",
    "GIT_CONFIG_VALUE_3": "true",
}


@pytest.fixture(autouse=True)
def _isolate_inherited_git_env(monkeypatch):
    """Strip host GIT_* env vars so each test controls its own Git environment."""
    for key in list(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)


def environment():
    return {**{k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")},
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "core.hooksPath=NUL",
                           "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                           *args], check=True, capture_output=True, text=True, encoding="utf-8",
                          env=environment()).stdout.strip()


@pytest.fixture(scope="module")
def framework_source(tmp_path_factory):
    root = tmp_path_factory.mktemp("preparation-source")
    git(root, "init", "--quiet")
    for name in SOURCES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FRAMEWORK / name, root / name)
    (root / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "disposable preparation implementation")
    return root


@pytest.fixture
def consumer(tmp_path, framework_source, request):
    root = tmp_path / getattr(request, "param", "consumer with spaces")
    root.mkdir()
    git(root, "init", "--quiet")
    git(root, "-c", "protocol.file.allow=always", "submodule", "add", "--quiet",
        str(framework_source), SUBMODULE)
    (root / "governance").mkdir()
    (root / "governance/framework.lock.json").write_text(
        json.dumps({"adopted_commit": git(root / SUBMODULE, "rev-parse", "HEAD")}), encoding="utf-8")
    (root / "evidence.txt").write_text("fixture evidence", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-qm", "registered consumer")
    start(root)
    return root.resolve()


def script(root, code, *args, env=None):
    return subprocess.run([sys.executable, "-B", "-S", "-c",
                           "import sys; sys.path.insert(0, sys.argv[1]); " + code,
                           str(root / SUBMODULE), *map(str, args)], cwd=root,
                          capture_output=True, text=True, encoding="utf-8", timeout=30,
                          env=env or environment())


def start(root, sid="session-A"):
    result = script(root,
        "from pathlib import Path; from runtime_hooks.adapters.codex.session_start import run; "
        "run(dict(hook_event_name='SessionStart',source='startup',session_id=sys.argv[3],"
        "cwd=sys.argv[2]),Path(sys.argv[2]))", root, sid)
    assert result.returncode == 0, result.stderr


def clear_runtime(root):
    shutil.rmtree(root / "artifacts")


def start_vscode(root, sid):
    result = script(root,
        "import json; from runtime_hooks.adapters.copilot.lifecycle import run_lifecycle_event; "
        "r=run_lifecycle_event(dict(session_id=sys.argv[3],cwd=sys.argv[2],hook_event_name='SessionStart'),"
        "event_type='session_start',surface='vscode'); print(json.dumps(r)); sys.exit(0 if r['ok'] else 1)",
        root, sid)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def invoke(root, *, sid="session-A", inputs=None, framework=None, target=None, env=None):
    return subprocess.run([sys.executable, "-B", "-S", str(root / SUBMODULE / ENTRY),
                           "--consumer-root", str(target or root), "--framework-root",
                           str(framework or root / SUBMODULE), "--session-id", sid],
                          input=json.dumps(INPUT if inputs is None else inputs), cwd=root,
                          capture_output=True, text=True, encoding="utf-8", timeout=30,
                          env=env or environment())


def owner(root):
    return json.loads((root / "artifacts/runtime/shared-closeout/owner.json").read_bytes())


def runtime_bytes(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in (root / "artifacts").rglob("*") if p.is_file()}


@pytest.fixture
def self_hosted(tmp_path, framework_source):
    root = (tmp_path / "self hosted framework").resolve()
    subprocess.run(["git", "clone", "--quiet", str(framework_source), str(root)],
                   check=True, capture_output=True, env=environment())
    (root / "AGENTS.md").write_text("# fixture\n", encoding="utf-8")
    (root / "governance").mkdir()
    (root / "evidence.txt").write_text("fixture evidence", encoding="utf-8")
    return root


def invoke_self(root, sid="session-A", inputs=None):
    return subprocess.run([sys.executable, "-B", "-S", str(root / ENTRY),
                           "--consumer-root", str(root), "--framework-root", str(root),
                           "--session-id", sid], input=json.dumps(INPUT if inputs is None else inputs), cwd=root,
                          capture_output=True, text=True, encoding="utf-8", timeout=30,
                          env=environment())


def start_self(root, sid="session-A"):
    from runtime_hooks.adapters.codex.session_start import run
    run(dict(hook_event_name="SessionStart", source="startup", session_id=sid, cwd=str(root)), root)


def test_self_hosted_preparation_uses_bound_session_and_existing_r2(self_hosted):
    start_self(self_hosted)
    result = invoke_self(self_hosted)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["state"] == owner(self_hosted)["state"] == "OWNED"
    candidate = json.loads((self_hosted / report["candidate_identity"]["relative_path"]).read_bytes())
    assert candidate["session_id"] == "session-A"
    binding = candidate["framework_binding"]
    assert binding["layout"] == "self_hosted" and binding["relative_path"] == "."
    assert binding["checkout_head"] == git(self_hosted, "rev-parse", "HEAD")
    assert len(bytes.fromhex(binding["controls_sha256"])) == 32
    assert candidate["gate_policy_binding"]["relative_path"] == "governance/gate_policy.yaml"
    assert report["closeout_executed"] is False


def test_self_hosted_preparation_to_native_stop_releases(self_hosted, monkeypatch, capsys):
    from governance_tools import session_closeout_entry as entry
    start_self(self_hosted)
    result = invoke_self(self_hosted, inputs={**INPUT, "tools_used": []})
    assert result.returncode == 0, result.stdout + result.stderr
    monkeypatch.setattr(entry, "_FRAMEWORK_ROOT", self_hosted)
    monkeypatch.setattr(preparation, "__file__", str(self_hosted / ENTRY))
    monkeypatch.setattr(sys, "argv", ["closeout", "--project-root", str(self_hosted),
                                     "--agent-id", "codex", "--trigger-mode", "native_hook",
                                     "--session-id", "session-A", "--format", "json", "--no-ledger-write"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert entry.main() == 0
    assert capsys.readouterr().out == ""
    assert owner(self_hosted)["state"] == "RELEASED"
    assert (self_hosted / "artifacts/runtime/closeout-completions/session-A.json").is_file()
    canonical = json.loads((self_hosted / "artifacts/runtime/closeouts/session-A.json").read_bytes())
    assert canonical["closeout_status"] == "valid"
    assert canonical["work_summary"] == INPUT["work_summary"]


def test_self_hosted_missing_identity_does_not_prepare(self_hosted):
    result = invoke_self(self_hosted)
    assert result.returncode != 0
    assert not (self_hosted / "artifacts").exists()


@pytest.mark.parametrize("invalid", ["legacy", "wrong-root", "consumed"])
def test_self_hosted_rejects_invalid_or_consumed_identity(self_hosted, tmp_path, invalid):
    start_self(self_hosted)
    envelope = self_hosted / "artifacts/runtime/sessions/session-A/session-envelope.json"
    if invalid == "consumed":
        completion = self_hosted / "artifacts/runtime/closeout-completions/session-A.json"
        completion.parent.mkdir(parents=True)
        completion.write_text(json.dumps({"session_id": "session-A", "required_artifacts": ["evidence.txt"]}))
    else:
        value = json.loads(envelope.read_bytes())
        if invalid == "legacy":
            value["schema_version"] = "1.0"
            value.pop("repo_binding")
        else:
            value["repo_binding"]["consumer_root"] = str(tmp_path)
        envelope.write_text(json.dumps(value), encoding="utf-8")
    before = runtime_bytes(self_hosted)
    assert invoke_self(self_hosted).returncode != 0
    assert runtime_bytes(self_hosted) == before


def test_self_hosted_legacy_shared_text_remains_untouched(self_hosted):
    start_self(self_hosted)
    text = self_hosted / "artifacts/session-closeout.txt"
    text.write_text("legacy evidence", encoding="utf-8")
    result = invoke_self(self_hosted)
    assert result.returncode != 0
    assert "AMBIGUOUS_LEGACY_STATE" in result.stdout
    assert text.read_text(encoding="utf-8") == "legacy evidence"
    assert not (self_hosted / "artifacts/runtime/shared-closeout/owner.json").exists()


def test_external_cli_reports_unsupported_without_consumer_writes(tmp_path, framework_source):
    root = tmp_path / "external consumer"
    root.mkdir()
    git(root, "init", "--quiet")
    (root / "existing.txt").write_text("prior state", encoding="utf-8")

    def snapshot():
        return {p.relative_to(root).as_posix(): ("directory" if p.is_dir() else p.read_bytes())
                for p in root.rglob("*")}

    before = snapshot()
    result = subprocess.run(
        [sys.executable, "-B", "-S", str(framework_source / ENTRY),
         "--consumer-root", str(root), "--framework-root", str(framework_source),
         "--session-id", "external"], input=json.dumps(INPUT), cwd=root,
        capture_output=True, text=True, encoding="utf-8", timeout=30, env=environment())
    report = json.loads(result.stdout)
    assert result.returncode != 0
    assert report == {"status": "UNSUPPORTED", "capability": "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK",
                      "reason": "external framework binding not admitted: framework is outside consumer root",
                      "writes_attempted_by_this_invocation": False, "prior_state_not_inspected": True,
                      "retry": "do_not_retry_same_layout"}
    assert snapshot() == before


def test_cli_preflight_error_falls_through_to_prepare(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability",
                        lambda *_: {"status": "R2_PREFLIGHT_ERROR", "reason": "uncertain"})
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(INPUT)))

    def old_path(*_args):
        raise PreparationError("old validation ran")

    monkeypatch.setattr(preparation, "prepare", old_path)
    assert preparation.main(["--consumer-root", str(tmp_path), "--framework-root", str(tmp_path),
                             "--session-id", "session-A"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "REJECTED" and report["error"] == "old validation ran"


def test_external_cli_with_git_dir_override_still_rejects(tmp_path, framework_source):
    root = tmp_path / "external consumer"
    root.mkdir()
    git(root, "init", "--quiet")
    env = {**environment(), "GIT_DIR": str(root / ".git")}
    result = subprocess.run(
        [sys.executable, "-B", "-S", str(framework_source / ENTRY),
         "--consumer-root", str(root), "--framework-root", str(framework_source),
         "--session-id", "external"], input=json.dumps(INPUT), cwd=root,
        capture_output=True, text=True, encoding="utf-8", timeout=30, env=env)
    report = json.loads(result.stdout)
    assert result.returncode != 0 and report["status"] == "REJECTED"
    assert "GIT_DIR" in report["error"]


@pytest.mark.parametrize(("stderr", "ownership_error"), [
    ("fatal: detected dubious ownership in repository at 'consumer'", True),
    ("To add an exception for this directory, call:\n\n"
     "\tgit config --global --add safe.directory consumer", True),
    ("fatal: not a git repository", False),
    pytest.param("fatal: bad config line 3 in file C:/config/safe.directory", False, id="invalid-config"),
])
def test_git_failure_rejection_preserves_fail_closed_and_explains_ownership(
    tmp_path, monkeypatch, capsys, stderr, ownership_error
):
    for name in list(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(INPUT)))

    def reject_git(args, **kwargs):
        assert args[0] == "git" and args[-2:] == ["rev-parse", "--show-toplevel"]
        raise subprocess.CalledProcessError(128, args, stderr=stderr)

    monkeypatch.setattr(subprocess, "run", reject_git)
    assert preparation.main([
        "--consumer-root", str(tmp_path), "--framework-root", str(tmp_path / "framework"),
        "--session-id", "session-A",
    ]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "REJECTED"
    if not ownership_error:
        assert "exit status 128" in report["error"]
        assert "safe.directory" not in report["error"]
    else:
        assert all(term in report["error"] for term in (
            "dubious ownership", "safe.directory", "consumer root", "framework submodule",
            "process-scoped HOME", "user-level Git config",
        ))
    assert not list(tmp_path.iterdir())


def test_submodule_entry_reserves_exact_utf8_bytes_and_only_prepares(consumer):
    before_envelope = runtime_bytes(consumer)
    result = invoke(consumer)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    record = owner(consumer)
    assert report["state"] == record["state"] == "OWNED"
    assert report["closeout_executed"] is False
    candidate = consumer / report["candidate_identity"]["relative_path"]
    text = (consumer / "artifacts/session-closeout.txt").read_bytes()
    assert hashlib.sha256(candidate.read_bytes()).hexdigest() == record["candidate_identity"]["sha256"]
    assert hashlib.sha256(text).hexdigest() == record["text_digest"]
    assert b"\r" not in candidate.read_bytes() and b"\r" not in text
    payload = json.loads(candidate.read_bytes())
    for name in ("task_intent", "work_summary", "tools_used", "artifacts_referenced", "open_risks"):
        assert payload[name] == INPUT[name]
    assert payload["session_id"] == "session-A"
    assert "WORK_COMPLETED: Inspected evidence.txt; 摘要保存。" in text.decode()
    from governance_tools.session_end_hook import _parse_fields, _assess_candidate_content_binding, _check_schema
    fields = _parse_fields(text.decode())
    assert _assess_candidate_content_binding(fields, payload)["status"] == "valid"
    assert _check_schema(fields)[0] == "valid"
    after = runtime_bytes(consumer)
    assert all(after[name] == data for name, data in before_envelope.items())
    assert not (consumer / SUBMODULE / "artifacts").exists()
    assert not (consumer / "artifacts/runtime/closeouts").exists()
    assert not (consumer / "artifacts/runtime/closeout-receipts").exists()


@pytest.mark.parametrize("mutation", ["head", "index", "lock", "source", "modules", "registration"])
def test_invalid_framework_binding_rejects_before_runtime_writes(consumer, mutation):
    if mutation in ("head", "index"):
        git(consumer / SUBMODULE, "commit", "--allow-empty", "-qm", "changed HEAD")
        if mutation == "index":
            git(consumer, "add", SUBMODULE)
    elif mutation == "lock":
        (consumer / "governance/framework.lock.json").write_text('{"adopted_commit":"bad"}')
        git(consumer, "add", "governance/framework.lock.json")
        git(consumer, "commit", "-qm", "wrong lock")
    elif mutation == "source":
        with (consumer / SUBMODULE / "runtime_hooks/core/_canonical_closeout.py").open("a") as stream:
            stream.write("\n# dirty source\n")
    elif mutation == "modules":
        with (consumer / ".gitmodules").open("a") as stream:
            stream.write("\n# uncommitted registration\n")
    else:
        git(consumer, "config", "--file", ".gitmodules", f"submodule.{SUBMODULE}.path", "elsewhere")
        git(consumer, "add", ".gitmodules")
        git(consumer, "commit", "-qm", "mismatched registration")
    before = runtime_bytes(consumer)
    result = invoke(consumer)
    assert result.returncode == 1, result.stdout
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("kind", ["framework-root", "consumer-root", "legacy", "wrong-binding", "consumed", "missing"])
def test_identity_rejects_without_mutation(consumer, tmp_path, kind):
    envelope = consumer / "artifacts/runtime/sessions/session-A/session-envelope.json"
    options = {}
    if kind == "framework-root":
        options["framework"] = consumer
    elif kind == "consumer-root":
        options["target"] = consumer / "governance"
    elif kind == "missing":
        envelope.unlink()
    elif kind in ("legacy", "wrong-binding"):
        payload = json.loads(envelope.read_bytes())
        if kind == "legacy":
            payload["schema_version"] = "1.0"
            payload.pop("repo_binding")
        else:
            payload["repo_binding"]["consumer_root"] = str(tmp_path)
        envelope.write_text(json.dumps(payload), encoding="utf-8")
    else:
        path = consumer / "artifacts/runtime/closeout-completions/session-A.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"session_id": "session-A", "required_artifacts": ["evidence.txt"]}))
    before = runtime_bytes(consumer)
    result = invoke(consumer, **options)
    assert result.returncode == 1, result.stdout
    assert runtime_bytes(consumer) == before


def test_unconsumed_session_without_envelope_rejects_before_writes(consumer):
    def tree():
        return {path.relative_to(consumer): path.read_bytes() if path.is_file() else None
                for path in consumer.rglob("*")}

    runtime = consumer / "artifacts/runtime"
    assert (runtime / "sessions/session-A/session-envelope.json").is_file()
    assert not (runtime / "sessions/session-B/session-envelope.json").exists()
    assert not (runtime / "closeout-completions/session-B.json").exists()
    before = tree()

    result = invoke(consumer, sid="session-B")

    assert result.returncode == 1, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "REJECTED"
    assert report["error"] == "INVALID_OWNER: qualified R1 binding required"
    assert report["error"] != "consumed session cannot prepare"
    assert tree() == before


def test_other_session_cannot_replace_prepared_owner(consumer):
    assert invoke(consumer).returncode == 0
    start(consumer, "session-B")
    before = runtime_bytes(consumer)
    result = invoke(consumer, sid="session-B")
    assert result.returncode == 1 and "OWNER_CONFLICT" in result.stdout
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("failure_point", ["candidate", "text"])
def test_partial_write_retains_hold_and_retry_appends(consumer, failure_point):
    code = """
from pathlib import Path
import json
from governance_tools import prepare_closeout_candidate as p
real = p._write_payload
def fail_text(path, data, *, exclusive):
    o = json.loads((Path(sys.argv[2])/'artifacts/runtime/shared-closeout/owner.json').read_bytes())
    import hashlib
    assert o['state'] == 'HOLD' and o['hold_reason'] == 'preparation_pending'
    assert hashlib.sha256(data).hexdigest() == (o['candidate_identity']['sha256'] if exclusive else o['text_digest'])
    if exclusive == (sys.argv[4] == 'candidate'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data[:12])
        raise OSError('injected partial payload write')
    real(path, data, exclusive=exclusive)
p._write_payload = fail_text
try:
    p.prepare(Path(sys.argv[2]), Path(sys.argv[1]), 'session-A', json.loads(sys.argv[3]))
except OSError:
    pass
else:
    raise AssertionError('injection did not run')
"""
    failure = script(consumer, code, consumer, json.dumps(INPUT), failure_point)
    assert failure.returncode == 0, failure.stderr
    partial = owner(consumer)
    assert partial["state"] == "HOLD" and partial["hold_reason"] == "preparation_pending"
    old_candidate = consumer / partial["candidate_identity"]["relative_path"]
    old_bytes = old_candidate.read_bytes()
    if failure_point == "text":
        assert len((consumer / "artifacts/session-closeout.txt").read_bytes()) == 12
    else:
        assert len(old_bytes) == 12
        assert not (consumer / "artifacts/session-closeout.txt").exists()
    result = invoke(consumer)
    assert result.returncode == 0, result.stdout + result.stderr
    assert owner(consumer)["state"] == "OWNED"
    assert owner(consumer)["generation"] == partial["generation"] + 1
    assert owner(consumer)["candidate_identity"]["relative_path"] != partial["candidate_identity"]["relative_path"]
    assert old_candidate.read_bytes() == old_bytes


def test_git_environment_cannot_substitute_an_index(consumer):
    before = runtime_bytes(consumer)
    result = invoke(consumer, env={**environment(), "GIT_INDEX_FILE": str(consumer / "fake-index")})
    assert result.returncode == 1 and "Git environment overrides" in result.stdout
    assert runtime_bytes(consumer) == before


def test_inherited_editor_override_does_not_block_preparation(consumer):
    """An agent harness sets GIT_EDITOR; the declared command must still run (#257)."""
    result = invoke(consumer, env={**environment(), "GIT_EDITOR": "true"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert owner(consumer)["state"] == "OWNED"


def test_observed_copilot_git_environment_allows_preparation(consumer):
    result = invoke(consumer, env={**environment(), **COPILOT_GIT_ENV,
                                   "GIT_ASKPASS": "C:/VS Code/resources/app/extensions/git/dist/askpass.sh"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["status"] == "PREPARED"
    assert owner(consumer)["state"] == "OWNED"


def test_observed_copilot_environment_is_stripped_from_all_closeout_git_children(consumer, monkeypatch):
    from governance_tools import session_closeout_entry as entry
    from runtime_hooks.adapters.copilot import lifecycle
    from runtime_hooks.core import _canonical_closeout as core, _bound_session_start as bound

    for key, value in COPILOT_GIT_ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("F4_NON_GIT_SENTINEL", "preserved")
    parent = dict(os.environ)
    real_run = subprocess.run
    commands = []

    def checked_run(command, **kwargs):
        assert command[0] == "git"
        assert not any(key.upper().startswith("GIT_") for key in kwargs["env"])
        assert "--no-optional-locks" in command and "core.fsmonitor=false" in command
        assert kwargs["env"]["F4_NON_GIT_SENTINEL"] == "preserved"
        commands.append(command)
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", checked_run)
    expected_head = preparation._git(consumer, "rev-parse", "HEAD")
    assert core._consumer_worktree_root(consumer) == consumer
    assert core._resolve_head_commit(consumer) == expected_head
    assert entry._resolve_head_commit(consumer) == expected_head
    assert bound.git_toplevel(consumer) == consumer
    assert lifecycle._git_hook_config_path(consumer) is not None
    lifecycle._require_installed_root(consumer, consumer)
    assert len(commands) == 7
    assert dict(os.environ) == parent


@pytest.mark.parametrize("bundle", [
    {"GIT_CONFIG_COUNT": "0"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "CORE.FSMONITOR", "GIT_CONFIG_VALUE_0": "FALSE"},
    COPILOT_GIT_ENV,
    VSCODE_COPILOT_GIT_ENV,
])
def test_exact_host_hardening_bundles_are_tolerated(bundle, monkeypatch):
    for key, value in bundle.items():
        monkeypatch.setenv(key, value)
    assert preparation.inherited_git_overrides() == []


def test_vscode_copilot_four_entry_git_config_strips_and_preserves_consumer_and_external(
    consumer, framework_source, tmp_path, monkeypatch
):
    from runtime_hooks.core._git_environment import isolated_git_environment

    for key, value in VSCODE_COPILOT_GIT_ENV.items():
        monkeypatch.setenv(key, value)
    child_env = isolated_git_environment()
    assert not any(key.upper().startswith("GIT_") for key in child_env)

    # Valid submodule consumer still prepares cleanly under the 4-entry VS Code bundle
    injected = {**environment(), **VSCODE_COPILOT_GIT_ENV}
    prepared = invoke(consumer, env=injected)
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    assert json.loads(prepared.stdout)["status"] == "PREPARED"
    assert owner(consumer)["state"] == "OWNED"

    # External framework still reports UNSUPPORTED cleanly under the 4-entry VS Code bundle
    external_root = tmp_path / "external-consumer"
    external_root.mkdir()
    git(external_root, "init", "--quiet")
    ext_result = subprocess.run(
        [sys.executable, "-B", "-S", str(framework_source / ENTRY),
         "--consumer-root", str(external_root), "--framework-root", str(framework_source),
         "--session-id", "external-vscode"], input=json.dumps(INPUT), cwd=external_root,
        capture_output=True, text=True, encoding="utf-8", timeout=30, env=injected)
    ext_report = json.loads(ext_result.stdout)
    assert ext_result.returncode != 0
    assert ext_report == {
        "status": "UNSUPPORTED",
        "capability": "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK",
        "reason": "external framework binding not admitted: framework is outside consumer root",
        "writes_attempted_by_this_invocation": False,
        "prior_state_not_inspected": True,
        "retry": "do_not_retry_same_layout",
    }


@pytest.mark.parametrize("overrides", [
    {"GIT_TERMINAL_PROMPT": "1"}, {"GIT_OPTIONAL_LOCKS": "1"},
    *({name: "elsewhere"} for name in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS")),
    *({"GIT_CONFIG_COUNT": count} for count in ("", "-1", "+1", " 1", "1 ", "1.0", "01", "\u0661", "9" * 5000)),
    {"GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": "false"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": "false"},
    {"GIT_CONFIG_COUNT": "0", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": "false"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_1": "core.fsmonitor", "GIT_CONFIG_VALUE_1": "false"},
    {**COPILOT_GIT_ENV, "GIT_CONFIG_KEY_3": "safe.bareRepository"},
    {**COPILOT_GIT_ENV, "GIT_CONFIG_VALUE_3": "explicit"},
    *({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": value}
      for key, value in (
          ("core.worktree", "/tmp/other"), ("core.gitdir", "/tmp/other"), ("core.bare", "true"),
          ("core.hooksPath", "/tmp/hooks"), ("safe.directory", "*"),
          ("core.fsmonitor", "true"), ("core.fsmonitor", "/bin/sh"),
          ("safe.bareRepository", "all"), ("credential.interactive", "always"),
          ("include.path", "/tmp/config"), ("core.fsmonitor ", "false"),
          ("core.fsmonitor", "false\n"),
      )),
])
def test_unsafe_or_malformed_host_settings_reject_before_git_or_runtime_writes(tmp_path, monkeypatch, overrides):
    from runtime_hooks.core._git_environment import isolated_git_environment

    for key, value in overrides.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: pytest.fail("unsafe input reached a child"))
    assert preparation.inherited_git_overrides()
    with pytest.raises(PreparationError, match="Git environment overrides unsupported"):
        preparation.validate_framework_binding(tmp_path, tmp_path / "framework")
    with pytest.raises(ValueError, match="Git environment overrides unsupported"):
        isolated_git_environment()
    assert not list(tmp_path.iterdir())


def test_git_override_failure_leaves_no_residue_and_retry_succeeds(consumer):
    before = runtime_bytes(consumer)
    injected = {**environment(), **COPILOT_GIT_ENV, "GIT_ASKPASS": "/vscode/askpass.sh"}
    rejected = invoke(consumer, env={**injected, "GIT_COMMON_DIR": str(consumer / "other")})
    assert rejected.returncode == 1 and "GIT_COMMON_DIR" in rejected.stdout
    assert runtime_bytes(consumer) == before
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()
    result = invoke(consumer, env=injected)
    assert result.returncode == 0, result.stdout + result.stderr
    assert owner(consumer)["state"] == "OWNED"


def test_case_aliased_git_names_are_rejected():
    from runtime_hooks.core._git_environment import unsupported_git_overrides

    assert unsupported_git_overrides({"GIT_ASKPASS": "one", "git_askpass": "two"}) == [
        "GIT_ASKPASS", "git_askpass"]
    assert unsupported_git_overrides({"GIT_CONFIG_COUNT": "0", "git_config_count": "0"}) == [
        "GIT_CONFIG_COUNT", "git_config_count"]


def test_tolerated_override_is_dropped_from_every_git_child(consumer, monkeypatch):
    """Tolerating a name in the parent must not change what a child Git call does.

    `git var` exits 1 when the variable has no value, so a headless runner with
    no `core.editor`, `VISUAL` or `EDITOR` would fail this test even though the
    filtering is correct. Pin a fallback: the assertion is about dropping the
    sentinel, not about the runner's editor configuration.
    """
    from governance_tools import prepare_closeout_candidate as prepare
    monkeypatch.setenv("EDITOR", "true")
    monkeypatch.setenv("VISUAL", "true")
    monkeypatch.setenv("GIT_EDITOR", "governance-sentinel-editor")
    assert "GIT_EDITOR" not in prepare.inherited_git_overrides()
    assert prepare._git(consumer, "var", "GIT_EDITOR") == "true"


@pytest.mark.parametrize("name", ["GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER"])
def test_interactive_helper_selectors_are_tolerated(name, monkeypatch):
    from governance_tools import prepare_closeout_candidate as prepare
    monkeypatch.setenv(name, "sentinel")
    assert name not in prepare.inherited_git_overrides()


@pytest.mark.parametrize("name", ["GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE",
                                  "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
                                  "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES",
                                  "GIT_NAMESPACE", "GIT_SUPER_PREFIX", "GIT_CONFIG",
                                  "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_PARAMETERS",
                                  "GIT_CONFIG_NOSYSTEM", "GIT_OPTIONAL_LOCKS"])
def test_repository_and_object_selectors_stay_rejected(name, monkeypatch):
    from governance_tools import prepare_closeout_candidate as prepare
    monkeypatch.setenv(name, "x")
    assert name in prepare.inherited_git_overrides()


def test_completion_appearing_during_lock_acquisition_rejects_before_owner(consumer):
    code = """
from pathlib import Path
import json
from contextlib import contextmanager
from governance_tools import prepare_closeout_candidate as p
real = p.ownership.execution_exclusion
@contextmanager
def consume_before_lease(root):
    path = root/'artifacts/runtime/closeout-completions/session-A.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(session_id='session-A', required_artifacts=['evidence.txt'])))
    with real(root) as lease:
        yield lease
p.ownership.execution_exclusion = consume_before_lease
try:
    p.prepare(Path(sys.argv[2]),Path(sys.argv[1]),'session-A',json.loads(sys.argv[3]))
except ValueError as e:
    assert 'consumed' in str(e)
else:
    raise AssertionError('consumed during acquisition was accepted')
"""
    result = script(consumer, code, consumer, json.dumps(INPUT))
    assert result.returncode == 0, result.stderr
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()
    assert not (consumer / "artifacts/runtime/closeout_candidates").exists()
    assert not (consumer / "artifacts/session-closeout.txt").exists()


def test_held_os_lock_rejects_separate_preparation_process(consumer):
    code = """
from pathlib import Path
import subprocess,json
from governance_tools.shared_closeout_ownership import execution_exclusion
root=Path(sys.argv[2])
with execution_exclusion(root):
    result=subprocess.run([sys.executable,'-B','-S',str(Path(sys.argv[1])/'governance_tools/prepare_closeout_candidate.py'),
        '--consumer-root',str(root),'--framework-root',sys.argv[1],'--session-id','session-A'],
        input=sys.argv[3],text=True,capture_output=True,encoding='utf-8')
    assert result.returncode == 1 and 'R2_BUSY' in result.stdout, result.stdout + result.stderr
"""
    result = script(consumer, code, consumer, json.dumps(INPUT))
    assert result.returncode == 0, result.stderr
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()
    assert not (consumer / "artifacts/runtime/closeout_candidates").exists()


def test_legacy_shared_text_is_not_adopted(consumer):
    path = consumer / "artifacts/session-closeout.txt"
    path.write_bytes(b"historical shared text")
    result = invoke(consumer)
    assert result.returncode == 1 and "AMBIGUOUS_LEGACY_STATE" in result.stdout
    assert path.read_bytes() == b"historical shared text"
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()


@pytest.mark.parametrize("reason", ["closeout_pending", "failed"])
def test_closeout_recovery_hold_cannot_be_reset_by_preparation(consumer, reason):
    assert invoke(consumer).returncode == 0
    code = """
from pathlib import Path
from governance_tools import shared_closeout_ownership as o
with o.execution_exclusion(Path(sys.argv[2])) as lease:
    pending = o.begin_closeout(lease,'session-A')
    if sys.argv[3] == 'failed':
        pending['hold_reason'] = 'failed'
        o._publish(lease,o.AREA+'/owner.json',pending,replace=True)
"""
    result = script(consumer, code, consumer, reason)
    assert result.returncode == 0, result.stderr
    before = runtime_bytes(consumer)
    assert owner(consumer)["receipt_identity"] is not None
    result = invoke(consumer)
    assert result.returncode == 1 and "recovery HOLD" in result.stdout
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("reference", ["../outside.txt", "C:/outside.txt"])
def test_artifact_reference_escape_rejects_before_writes(consumer, reference):
    # Absolute Windows paths are relevant only on Windows.
    if reference.startswith("C:") and os.name != "nt":
        reference = "/outside.txt"
    before = runtime_bytes(consumer)
    result = invoke(consumer, inputs={**INPUT, "artifacts_referenced": [reference]})
    assert result.returncode == 1
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("sid", ["../escape", "A/B", "C:escape"])
def test_session_path_escape_rejects_before_writes(consumer, sid):
    before = runtime_bytes(consumer)
    assert invoke(consumer, sid=sid).returncode == 1
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("field,value", [("work_summary", "text\nOPEN_RISKS: NONE"),
    ("open_risks", ["one,two"]), ("artifacts_referenced", ["NONE"]),
    ("tools_used", "pytest"), ("generated_at", "caller time")])
def test_unrepresentable_input_rejects(field, value):
    candidate = {**INPUT, field: value}
    with pytest.raises(PreparationError):
        render_inputs(candidate)


def test_missing_legacy_metadata_does_not_invent_test_success():
    _, data = render_inputs({key: value for key, value in INPUT.items()
                             if key not in ("checks_run", "not_done", "recommended_memory_update")})
    assert b"CHECKS_RUN: NOT PROVIDED\n" in data
    assert b"NOT_DONE: NOT PROVIDED\n" in data


@pytest.mark.parametrize("checks,expected_content,expected_tier", [
    (None, "insufficient", "no_update"),
    ("NONE", "sufficient", "verified_state_update"),
    ("python -m pytest tests/test_example.py -q: 1 passed", "sufficient", "working_state_update"),
    ("python -m pytest tests/test_example.py -q: 1 failed", "sufficient", "working_state_update"),
])
def test_checks_observability_keeps_legacy_and_canonical_verdicts_separate(
    consumer, checks, expected_content, expected_tier
):
    from governance_tools.session_end_hook import classify_closeout
    from runtime_hooks.core._canonical_closeout import build_canonical_closeout

    inputs = {key: value for key, value in INPUT.items()
              if key not in ("checks_run", "not_done", "recommended_memory_update")}
    if checks is not None:
        inputs["checks_run"] = checks
    result = invoke(consumer, inputs=inputs)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "PREPARED" and report["closeout_executed"] is False
    assert report["omitted_legacy_fields"] == (
        ["checks_run", "not_done", "recommended_memory_update"] if checks is None
        else ["not_done", "recommended_memory_update"]
    )
    assert bool(report["advisories"]) == (checks is None)
    if checks is None:
        assert all(term in report["advisories"][0] for term in (
            "no_observable_anchor", "NONE", "failures", "does not determine",
            "canonical closeout_status", "memory promotion",
        ))
    text_path = consumer / "artifacts/session-closeout.txt"
    text = text_path.read_text(encoding="utf-8")
    assert f"CHECKS_RUN: {checks if checks is not None else 'NOT PROVIDED'}\n" in text
    assert "NOT_DONE: NOT PROVIDED\n" in text
    assert "RECOMMENDED_MEMORY_UPDATE: NOT PROVIDED\n" in text
    legacy = classify_closeout(text_path, consumer)
    assert legacy["schema_validity"] == "valid"
    assert legacy["content_sufficiency"] == expected_content
    assert legacy["memory_tier"] == expected_tier
    issues = legacy["per_layer_results"]["content_issues"]
    assert any(i["field"] == "CHECKS_RUN" and i["type"] == "no_observable_anchor"
               for i in issues) == (checks is None)
    candidate = json.loads((consumer / report["candidate_identity"]["relative_path"]).read_bytes())
    canonical = build_canonical_closeout(
        session_id="session-A", closed_at="2026-01-01T00:00:00Z",
        candidate_payload=candidate, existing_artifacts=frozenset({"evidence.txt"}),
        runtime_signals={},
    )
    assert canonical["closeout_status"] == "valid"


def test_explicit_not_provided_warns_without_claiming_field_was_omitted(consumer):
    result = invoke(consumer, inputs={**INPUT, "checks_run": "NOT PROVIDED"})
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["omitted_legacy_fields"] == []
    assert "no_observable_anchor" in report["advisories"][0]


def test_builder_is_pure_and_legacy_writer_preserves_existing_serialization(tmp_path):
    candidate = {"task_intent": "摘要", "session_id": "existing", "generated_at": "existing time"}
    before = copy.deepcopy(candidate)
    rel, payload, data = build_candidate_artifact("session-A", candidate,
                                                 timestamp="fixed", generated_at="ignored")
    expected = b'{\n  "task_intent": "\xe6\x91\x98\xe8\xa6\x81",\n  "session_id": "existing",\n  "generated_at": "existing time"\n}\n'
    assert data == expected and payload == before and candidate == before
    assert rel.as_posix() == "artifacts/runtime/closeout_candidates/session-A/fixed.json"
    assert list(tmp_path.iterdir()) == []
    path = write_candidate("session-A", tmp_path, candidate, timestamp="fixed")
    assert path.read_bytes() == expected.replace(b"\n", os.linesep.encode())


@pytest.mark.parametrize("consumer", ["consumer 測試 with spaces"], indirect=True)
def test_ascii_stdout_reports_success_after_owned(consumer):
    result = invoke(consumer, env={**environment(), "PYTHONIOENCODING": "ascii"})
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "PREPARED" and report["state"] == "OWNED"
    assert report["consumer_root"] == str(consumer)
    assert owner(consumer)["state"] == "OWNED"


@pytest.mark.parametrize("consumer", ["consumer 測試 with spaces"], indirect=True)
def test_ascii_stdout_reports_unicode_rejection_as_json(consumer):
    before = runtime_bytes(consumer)
    result = invoke(consumer, env={**environment(), "PYTHONIOENCODING": "ascii",
                                   "GIT_TEST_測試": "1"})
    assert result.returncode == 1
    assert "GIT_TEST_測試" in json.loads(result.stdout)["error"]
    assert "Traceback" not in result.stderr
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("lock_value", [[], 42, "not an object", None, True])
def test_non_object_lock_returns_json_rejection_before_mutation(consumer, lock_value):
    path = consumer / "governance/framework.lock.json"
    path.write_text(json.dumps(lock_value), encoding="utf-8")
    git(consumer, "add", "governance/framework.lock.json")
    git(consumer, "commit", "-qm", "malformed lock fixture")
    before = runtime_bytes(consumer)
    result = invoke(consumer)
    assert result.returncode == 1
    assert json.loads(result.stdout)["status"] == "REJECTED"
    assert "Traceback" not in result.stderr
    assert runtime_bytes(consumer) == before


def test_vscode_session_prepares_through_official_command(consumer):
    clear_runtime(consumer)
    started = start_vscode(consumer, "vscode-A")
    assert started["session_envelope_binding"] == "root_bound"
    envelope = json.loads((consumer / "artifacts/runtime/sessions/vscode-A/session-envelope.json").read_bytes())
    assert envelope["provider"] == "github-copilot-vscode"
    assert envelope["repo_binding"]["source"] == "vscode_session_start"
    result = invoke(consumer, sid="vscode-A")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["state"] == owner(consumer)["state"] == "OWNED"
    assert report["session_id"] == "vscode-A" and report["closeout_executed"] is False
    candidate = json.loads((consumer / report["candidate_identity"]["relative_path"]).read_bytes())
    assert candidate["session_id"] == "vscode-A" and candidate["work_summary"] == INPUT["work_summary"]


def test_vscode_other_or_unstarted_session_is_rejected_without_mutation(consumer):
    clear_runtime(consumer)
    start_vscode(consumer, "vscode-A")
    assert invoke(consumer, sid="vscode-A").returncode == 0
    start_vscode(consumer, "vscode-B")
    for sid in ("vscode-B", "vscode-never-started"):
        before = runtime_bytes(consumer)
        result = invoke(consumer, sid=sid)
        assert result.returncode == 1, result.stdout
        assert runtime_bytes(consumer) == before
        if sid == "vscode-never-started":
            assert "qualified R1 binding required" in result.stdout


def test_vscode_identity_copied_to_other_worktree_is_rejected(consumer, tmp_path):
    clear_runtime(consumer)
    start_vscode(consumer, "vscode-A")
    other = tmp_path / "second worktree"
    git(tmp_path, "-c", "protocol.file.allow=always", "clone", "--quiet", "--recurse-submodules",
        str(consumer), str(other))
    other = other.resolve()
    copied = other / "artifacts/runtime/sessions/vscode-A/session-envelope.json"
    copied.parent.mkdir(parents=True)
    copied.write_bytes((consumer / "artifacts/runtime/sessions/vscode-A/session-envelope.json").read_bytes())
    before = runtime_bytes(other)
    result = invoke(other, sid="vscode-A")
    assert result.returncode == 1, result.stdout
    assert "qualified R1 binding required" in result.stdout
    assert runtime_bytes(other) == before
    assert not (other / "artifacts/runtime/shared-closeout/owner.json").exists()
    # The source worktree keeps working with the same identity.
    assert invoke(consumer, sid="vscode-A").returncode == 0


def test_vscode_missing_summary_input_is_rejected_without_mutation(consumer):
    clear_runtime(consumer)
    start_vscode(consumer, "vscode-A")
    before = runtime_bytes(consumer)
    result = invoke(consumer, sid="vscode-A", inputs={})
    assert result.returncode == 1, result.stdout
    assert runtime_bytes(consumer) == before
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()
