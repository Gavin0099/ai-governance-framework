"""Closeout preparation inside the Codex Windows sandbox: refusals must name the whole documented route."""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from tests.test_prepare_closeout_candidate import (  # noqa: F401 - fixtures
    INPUT, SUBMODULE, _isolate_inherited_git_env, consumer, environment, framework_source, invoke, runtime_bytes,
)


def _codex_sandbox_git_env(root):
    """The exact bundle Codex 0.179 injects on Windows, where another account owns the checkout (#327)."""
    return {"GIT_PAGER": "more.com", "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": str(root),
            "GIT_CONFIG_KEY_1": "safe.directory", "GIT_CONFIG_VALUE_1": f"{root}/*"}


SCOPED_TRUST_TERMS = ("safe.directory", "process-scoped HOME", "consumer root", "framework submodule",
                      "clear", "same process", "checkout you trust")


def test_trust_injected_for_this_checkout_is_discarded_and_preparation_continues(consumer):
    injected = {**environment(), **_codex_sandbox_git_env(consumer)}
    result = invoke(consumer, env=injected)
    report = json.loads(result.stdout)
    assert result.returncode == 0 and report["status"] == "PREPARED", report


def test_forward_slashes_and_a_single_entry_are_the_same_checkout(consumer):
    result = invoke(consumer, env={**environment(), "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "Safe.Directory",
                                   "GIT_CONFIG_VALUE_0": consumer.as_posix()})
    assert json.loads(result.stdout)["status"] == "PREPARED", result.stdout


def test_discarded_trust_never_reaches_git(consumer, tmp_path, monkeypatch, capsys):
    """Trust may come only from HOME: no Git child may see the injected entries."""
    from governance_tools import prepare_closeout_candidate as preparation

    for name, value in _codex_sandbox_git_env(consumer).items():
        monkeypatch.setenv(name, value)
    seen = []

    def refuse(argv, **kwargs):
        seen.append(sorted(k for k in kwargs["env"] if k.upper().startswith("GIT_")))
        raise subprocess.CalledProcessError(128, argv, "", "fatal: detected dubious ownership in repository at 'x'")

    monkeypatch.setattr(preparation.subprocess, "run", refuse)
    before = runtime_bytes(consumer)
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps(INPUT), encoding="utf-8")
    code = preparation.main(["--consumer-root", str(consumer), "--framework-root", str(consumer / SUBMODULE),
                             "--session-id", "session-A", "--input", str(inputs)])
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and report["status"] == "REJECTED" and "dubious ownership" in report["error"]
    assert seen and all(names == [] for names in seen)
    assert runtime_bytes(consumer) == before


BEYOND_THIS_CHECKOUT = [
    {"GIT_CONFIG_VALUE_1": "*"}, {"GIT_CONFIG_VALUE_1": "PARENT"}, {"GIT_CONFIG_VALUE_1": "PARENT/*"},
    {"GIT_CONFIG_VALUE_1": "SIBLING"}, {"GIT_CONFIG_VALUE_1": ""}, {"GIT_CONFIG_VALUE_1": None},
    {"GIT_CONFIG_COUNT": "1"}, {"GIT_CONFIG_COUNT": "3"}, {"GIT_CONFIG_COUNT": None},
    {"GIT_CONFIG_KEY_1": "core.hooksPath"}, {"GIT_DIR": "elsewhere"},
    {"GIT_CONFIG_KEY_1": "\u017fafe.directory"}, {"GIT_CONFIG_VALUE_1": "."}, {"GIT_CONFIG_VALUE_1": "CONSUMER/absent"},
    {"GIT_CONFIG_VALUE_1": "CONSUMER/."}, {"GIT_CONFIG_VALUE_1": "CONSUMER/governance/.."},
    {"GIT_CONFIG_VALUE_1": "CONSUMER/*/."}, {"GIT_CONFIG_VALUE_1": "CONSUMER/*/*"},
    {"GIT_CONFIG_PARAMETERS": "'safe.directory'='*'"}, {"GIT_CONFIG_GLOBAL": "elsewhere"},
]


def test_anything_beyond_this_checkout_is_still_refused(consumer):
    # One fixture for all cases: a refusal writes nothing, which is asserted after each.
    before = runtime_bytes(consumer)
    for change in BEYOND_THIS_CHECKOUT:
        env = {**environment(), **_codex_sandbox_git_env(consumer)}
        for name, value in change.items():
            if value is None:
                del env[name]
            else:
                env[name] = value.replace("PARENT", str(consumer.parent)).replace("SIBLING", f"{consumer}-other").replace("CONSUMER", str(consumer))
        result = invoke(consumer, env=env)
        report = json.loads(result.stdout)
        assert result.returncode == 1 and report["status"] == "REJECTED", change
        assert "Git environment overrides unsupported" in report["error"], change
        assert runtime_bytes(consumer) == before, change
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()


def test_checkout_identity_comes_from_the_filesystem_not_from_spelling(consumer, monkeypatch):
    """Two folders can differ only by letter case, so equal-looking text is not proof."""
    from governance_tools import prepare_closeout_candidate as preparation

    for name, value in _codex_sandbox_git_env(consumer).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(os.path, "samefile", lambda *a: False)
    before = runtime_bytes(consumer)
    code = preparation.main(["--consumer-root", str(consumer), "--framework-root", str(consumer / SUBMODULE),
                             "--session-id", "session-A", "--input", str(consumer / "absent.json")])
    assert code == 1 and "GIT_CONFIG_COUNT" in os.environ
    assert runtime_bytes(consumer) == before


@pytest.mark.parametrize("name", ["git_config_value_1", "G\u0131T_CONFIG_VALUE_1"])
def test_names_git_would_not_read_leave_the_bundle_incomplete(consumer, tmp_path, monkeypatch, capsys, name):
    """On case-sensitive hosts Git reads only the exact names."""
    from governance_tools import prepare_closeout_candidate as preparation

    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps(INPUT), encoding="utf-8")
    env = {**environment(), **_codex_sandbox_git_env(consumer)}
    env[name] = env.pop("GIT_CONFIG_VALUE_1")
    monkeypatch.setattr(os, "environ", env)
    code = preparation.main(["--consumer-root", str(consumer), "--framework-root", str(consumer / SUBMODULE),
                             "--session-id", "session-A", "--input", str(inputs)])
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and "Git environment overrides unsupported" in report["error"]
    assert env[name] and env["GIT_CONFIG_COUNT"] == "2"


def test_the_shared_check_used_by_other_platforms_is_unchanged(consumer):
    from runtime_hooks.core._git_environment import unsupported_git_overrides

    assert unsupported_git_overrides(_codex_sandbox_git_env(consumer)) == [
        "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_VALUE_1"]


@pytest.mark.parametrize("value", ["*", "OTHER"])
def test_any_trust_only_config_is_refused_and_advised_to_name_exact_roots(consumer, tmp_path, value):
    # The advice is fixed text: it grants nothing and never repeats the refused value.
    value = str(tmp_path / "other checkout") if value == "OTHER" else value
    result = invoke(consumer, env={**environment(), "GIT_CONFIG_COUNT": "1",
                                   "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": value})
    report = json.loads(result.stdout)
    assert result.returncode == 1 and report["status"] == "REJECTED"
    assert all(term in report["error"] for term in SCOPED_TRUST_TERMS), report["error"]
    assert "other checkout" not in report["error"] and "/*" not in report["error"]


@pytest.mark.parametrize("overrides", [
    {"GIT_DIR": "elsewhere"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/tmp/hooks"},
    {"GIT_CONFIG_PARAMETERS": "'safe.directory'='*'"},
    "extra key", "extra variable",
])
def test_other_overrides_get_no_trust_advice(consumer, overrides):
    injected = _codex_sandbox_git_env(consumer)
    if overrides == "extra key":
        overrides = {**injected, "GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_2": "core.hooksPath",
                     "GIT_CONFIG_VALUE_2": "/tmp/hooks"}
    elif overrides == "extra variable":
        overrides = {**injected, "GIT_DIR": "elsewhere"}
    result = invoke(consumer, env={**environment(), **overrides})
    report = json.loads(result.stdout)
    assert result.returncode == 1 and report["status"] == "REJECTED"
    assert "process-scoped HOME" not in report["error"]
