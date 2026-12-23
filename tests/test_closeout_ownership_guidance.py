"""Closeout preparation inside the Codex Windows sandbox: refusals must name the whole documented route."""
from __future__ import annotations

import json

import pytest

from tests.test_prepare_closeout_candidate import (  # noqa: F401 - fixtures
    _isolate_inherited_git_env, consumer, environment, framework_source, invoke, runtime_bytes,
)


def _codex_sandbox_git_env(root):
    """The exact bundle Codex 0.179 injects on Windows, where another account owns the checkout (#327)."""
    return {"GIT_PAGER": "more.com", "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": str(root),
            "GIT_CONFIG_KEY_1": "safe.directory", "GIT_CONFIG_VALUE_1": f"{root}/*"}


SCOPED_TRUST_TERMS = ("safe.directory", "process-scoped HOME", "consumer root", "framework submodule",
                      "clear", "same process", "checkout you trust")


def test_injected_ownership_config_is_rejected_with_the_whole_documented_route(consumer):
    before = runtime_bytes(consumer)
    injected = {**environment(), **_codex_sandbox_git_env(consumer)}
    result = invoke(consumer, env=injected)
    report = json.loads(result.stdout)
    assert result.returncode == 1 and report["status"] == "REJECTED"
    assert "Git environment overrides unsupported: GIT_CONFIG_COUNT" in report["error"]
    # Clearing the variables alone only leads to the next refusal, so name both steps at once.
    assert all(term in report["error"] for term in SCOPED_TRUST_TERMS), report["error"]
    assert runtime_bytes(consumer) == before
    assert not (consumer / "artifacts/runtime/shared-closeout/owner.json").exists()


@pytest.mark.parametrize("overrides", [
    {"GIT_DIR": "elsewhere"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "/tmp/hooks"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"},
    {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "OTHER"},
    "mixed",
])
def test_other_overrides_get_no_trust_advice(consumer, tmp_path, overrides):
    if overrides == "mixed":
        overrides = {**_codex_sandbox_git_env(consumer), "GIT_DIR": "elsewhere"}
    elif overrides.get("GIT_CONFIG_VALUE_0") == "OTHER":
        overrides = {**overrides, "GIT_CONFIG_VALUE_0": str(tmp_path / "other")}
    result = invoke(consumer, env={**environment(), **overrides})
    report = json.loads(result.stdout)
    assert result.returncode == 1 and report["status"] == "REJECTED"
    assert "process-scoped HOME" not in report["error"]
