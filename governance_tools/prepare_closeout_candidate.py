"""Explicit preparation for the framework itself or a pinned submodule consumer.

This entry never runs closeout.

R1 establishes consumer/session identity. R2 owns shared text and exclusion.
Git identity is a correctness check, not protection against hostile local code
or concurrent, uncooperative Git/filesystem mutation.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governance_tools import shared_closeout_ownership as ownership
from governance_tools.framework_versioning import load_framework_lock
from runtime_hooks.core._canonical_closeout import (
    assess_session_closeout_binding, build_candidate_artifact,
)
from runtime_hooks.core._git_environment import (
    TOLERATED_GIT_ENV, isolated_git_environment, unsupported_git_overrides,
)

_FIELDS = {"task_intent", "work_summary", "tools_used", "artifacts_referenced", "open_risks"}
_LEGACY = {"checks_run": "CHECKS_RUN", "not_done": "NOT_DONE",
           "recommended_memory_update": "RECOMMENDED_MEMORY_UPDATE"}
GATE_POLICY_RELPATH = "governance/gate_policy.yaml"


class PreparationError(ValueError):
    pass


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PreparationError(message)


def inherited_git_overrides() -> list[str]:
    """Inherited Git overrides outside the exact host-only hardening allowlist."""
    return unsupported_git_overrides(os.environ)


def _drop_codex_checkout_config(consumer_root: Path) -> None:
    """Drop and never use Codex's own checkout entries; trust only process HOME."""
    names = {name for name in os.environ if name.startswith("GIT_CONFIG_")}
    n = (len(names) - 1) // 2
    if n < 1 or os.environ.get("GIT_CONFIG_COUNT") != str(n):
        return
    expected = {"GIT_CONFIG_COUNT"}
    for i in range(n):
        expected.update({f"GIT_CONFIG_KEY_{i}", f"GIT_CONFIG_VALUE_{i}"})
    if names != expected:
        return
    try:
        for i in range(n):
            key, value = os.environ[f"GIT_CONFIG_KEY_{i}"], os.environ[f"GIT_CONFIG_VALUE_{i}"]
            if not key.isascii() or key.lower() != "safe.directory":
                return
            value = value[:-2] if value.endswith("/*") else value
            if os.path.normcase(value) != os.path.normcase(str(consumer_root)) or not os.path.samefile(value, consumer_root):
                return
    except (OSError, ValueError):
        return
    for name in names:
        del os.environ[name]


def _git(root: Path, *args: str) -> str:
    child_env = isolated_git_environment()
    result = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root), "-c", "core.quotepath=false", *args], check=True,
                            capture_output=True, encoding="utf-8", timeout=15, env=child_env)
    return result.stdout.strip()


def _root(path: Path) -> Path:
    _require(path.is_absolute(), "absolute root required")
    root = path.resolve(strict=True)
    _require(root.is_dir() and Path(_git(root, "rev-parse", "--show-toplevel")).resolve() == root,
             "root must be the actual Git worktree top-level")
    return root


def _clean_control(root: Path, relative: str) -> Path:
    path = ownership._path(root, relative)
    staged = _git(root, "ls-files", "--stage", "--", relative)
    _require(bool(re.fullmatch(r"100644 [0-9a-f]{40,64} 0\t" + re.escape(relative), staged)),
             f"tracked regular control file required: {relative}")
    _require(not _git(root, "status", "--porcelain=v1", "--", relative),
             f"uncommitted control file: {relative}")
    return path


def validate_framework_binding(consumer_root: Path, framework_root: Path) -> tuple[Path, Path]:
    # R1/R2 also call Git. Reject inherited overrides rather than validating
    # one index here and letting those readers use a different one later.
    overrides = inherited_git_overrides()
    _require(not overrides, "Git environment overrides unsupported: " + ", ".join(overrides))
    consumer, framework = _root(consumer_root), _root(framework_root)
    _require(Path(__file__).resolve().parents[1] == framework,
             "execute the entry from the selected framework checkout")
    if framework == consumer:
        # The self-assessment lock is a baseline, not a gitlink pin to HEAD.
        return consumer, framework
    _require(framework != consumer and framework.is_relative_to(consumer),
             "framework must be a registered consumer submodule")
    modules = _clean_control(consumer, ".gitmodules")
    _clean_control(consumer, "governance/framework.lock.json")
    registrations = _git(consumer, "config", "--null", "--file", str(modules), "--get-regexp",
                         r"^submodule\..*\.path$")
    matches = []
    for record in registrations.rstrip("\0").split("\0"):
        _, relative = record.split("\n", 1)
        path = ownership._path(consumer, relative)
        if path.resolve() == framework:
            matches.append(relative)
    _require(len(matches) == 1, "framework path must have exactly one submodule registration")
    relative = matches[0]
    staged = _git(consumer, "ls-files", "--stage", "--", relative)
    match = re.fullmatch(r"160000 ([0-9a-f]{40,64}) 0\t" + re.escape(relative), staged)
    _require(match is not None, "unmerged or missing index gitlink")
    oid = match.group(1)
    _require(not _git(consumer, "diff", "--cached", "--name-only", "HEAD", "--", relative),
             "uncommitted gitlink")
    _require(_git(framework, "rev-parse", "HEAD") == oid, "checkout HEAD differs from index gitlink")
    _require(not _git(framework, "status", "--porcelain=v1", "--untracked-files=all"),
             "dirty framework checkout")
    try:
        lock = load_framework_lock(consumer)
    except TypeError as exc:
        raise PreparationError("framework lock must be a JSON object") from exc
    _require(isinstance(lock, dict) and lock.get("adopted_commit") == oid,
             "framework lock adopted_commit differs from index gitlink")
    return consumer, framework


def preflight_r2_consumer_capability(consumer_root: Path, framework_root: Path) -> dict[str, str]:
    """Read-only classification; uncertainty never grants or denies a binding."""
    try:
        overrides = inherited_git_overrides()
        _require(not overrides, "Git environment overrides unsupported: " + ", ".join(overrides))
        consumer, framework = _root(consumer_root), _root(framework_root)
        _require(Path(__file__).resolve().parents[1] == framework,
                 "execute the entry from the selected framework checkout")
        if consumer == framework:
            return {"status": "R2_SUPPORTED", "reason": "framework self"}
        if not framework.is_relative_to(consumer):
            return {"status": "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK",
                    "reason": "external framework binding not admitted: framework is outside consumer root"}
        validate_framework_binding(consumer, framework)
        return {"status": "R2_SUPPORTED", "reason": "qualified pinned submodule"}
    except Exception as exc:
        return {"status": "R2_PREFLIGHT_ERROR", "reason": f"{type(exc).__name__}: {exc}"}


def _self_hosted_digest(root: Path) -> str:
    # The project can have ongoing work (including closeout artifacts). Bind
    # the index and exact live implementation/control bytes independently of it.
    controls = {".gitmodules", "governance/framework.lock.json", "schemas/closeout_receipt.schema.json",
                "governance/runtime/runtime_phase_policy.yaml"}
    # Whole directories, not only *.py: closeout also executes non-Python
    # bytes such as codeburn/phase1/schema.sql. Ignored files stay excluded.
    # governance/runtime holds policy read at closeout, including the stdlib
    # JSON twin of runtime_phase_policy used when PyYAML is absent.
    sources = ("governance_tools", "runtime_hooks", "codeburn", "memory_pipeline", "schemas",
               "governance/runtime", "governance/governance_decision_model.*.json")
    paths = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *sources)
    index = _git(root, "ls-files", "-z", "--stage", "--", *sources, *sorted(controls))
    digests = {}
    for relative in sorted(controls.union(filter(None, paths.split("\0")))):
        path = ownership._path(root, relative)
        digests[relative] = ownership._digest(path) if path.exists() else None
    data = json.dumps([index, digests], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _validated_binding_fields(consumer: Path, framework: Path) -> dict[str, str]:
    if consumer == framework:
        return {"layout": "self_hosted", "relative_path": ".",
                "checkout_head": _git(framework, "rev-parse", "--verify", "HEAD"),
                "controls_sha256": _self_hosted_digest(framework)}
    relative = framework.relative_to(consumer).as_posix()
    return {
        "relative_path": relative,
        "gitlink_oid": _git(consumer, "rev-parse", ":" + relative),
        "checkout_head": _git(framework, "rev-parse", "HEAD"),
        "adopted_commit": json.loads((consumer / "governance/framework.lock.json").read_bytes())["adopted_commit"],
        "registration_blob": _git(consumer, "rev-parse", ":.gitmodules"),
        "lock_blob": _git(consumer, "rev-parse", ":governance/framework.lock.json"),
    }


def framework_binding_identity(consumer_root: Path, framework_root: Path) -> dict[str, str]:
    """Return the self-hosted identity or the consumer's three-way submodule binding.

    Cooperative correctness boundary (not tamper protection against hostile local writers).
    """
    consumer, framework = validate_framework_binding(consumer_root, framework_root)
    return _validated_binding_fields(consumer, framework)


def gate_policy_binding_identity(consumer_root: Path) -> dict[str, Any]:
    """Return the canonical Prepare-to-Stop binding for consumer governance/gate_policy.yaml.

    Captures presence and exact SHA-256 digest (None when absent) without requiring
    a repo-local policy file to exist. Rejects symlinks and path escapes fail-closed.
    """
    _require(consumer_root.is_absolute(), "absolute consumer root required")
    root = consumer_root.resolve(strict=True)
    _require(root.is_dir(), "consumer root must be an existing directory")
    path = ownership._path(root, GATE_POLICY_RELPATH)
    if not path.exists() and not path.is_symlink():
        return {
            "relative_path": GATE_POLICY_RELPATH,
            "present": False,
            "sha256": None,
        }
    _require(path.is_file() and not path.is_symlink(), "gate_policy.yaml must be a regular file")
    return {
        "relative_path": GATE_POLICY_RELPATH,
        "present": True,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _single_line(value: Any, name: str) -> str:
    _require(isinstance(value, str) and bool(value.strip()), f"{name} must be a nonempty string")
    _require(all(ord(c) >= 32 and c not in "\x7f\x85\u2028\u2029" for c in value),
             f"{name} must be a single line without control characters")
    return value


def render_inputs(value: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    """One explicit source for candidate and legacy text, without invented results."""
    _require(isinstance(value, dict) and _FIELDS <= value.keys()
             and not value.keys() - _FIELDS - _LEGACY.keys(), "unexpected or missing input fields")
    candidate = {name: value[name] for name in ("task_intent", "work_summary", "tools_used",
                                               "artifacts_referenced", "open_risks")}
    for name in ("task_intent", "work_summary"):
        _single_line(candidate[name], name)
    for name in ("tools_used", "artifacts_referenced", "open_risks"):
        items = candidate[name]
        _require(isinstance(items, list), f"{name} must be a list")
        for item in items:
            _single_line(item, name)
            _require("," not in item and item.strip().upper() != "NONE",
                     f"{name} contains an unrepresentable legacy list item")
        candidate[name] = list(items)
    text = [f'TASK_INTENT: {candidate["task_intent"]}',
            f'WORK_COMPLETED: {candidate["work_summary"]}',
            'FILES_TOUCHED: ' + (", ".join(candidate["artifacts_referenced"]) or "NONE"),
            'OPEN_RISKS: ' + (", ".join(candidate["open_risks"]) or "NONE")]
    for key, label in _LEGACY.items():
        text.append(label + ": " + _single_line(value.get(key, "NOT PROVIDED"), key))
    return candidate, ("\n".join(text) + "\n").encode("utf-8")


def _preflight_session(root: Path, session_id: str) -> None:
    ownership._identity(root, session_id)
    envelope = ownership.read_session_envelope(session_id, root) or {}
    _require(envelope.get("provider") != "antigravity",
             "Antigravity has no formal closeout; use python "
             f"{shlex.quote((Path(__file__).resolve().parent / 'manage_agent_closeout.py').as_posix())} "
             f"--project-root {shlex.quote(root.as_posix())} handoff --agent antigravity --session-id {session_id}")
    _require(not ownership._completion(root, session_id), "consumed session cannot prepare")


def _write_payload(path: Path, data: bytes, *, exclusive: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb" if exclusive else "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    _require(path.read_bytes() == data, "payload read-back differs from reserved bytes")


def prepare(consumer_root: Path, framework_root: Path, session_id: str,
            inputs: dict[str, Any]) -> dict[str, Any]:
    root, framework = validate_framework_binding(consumer_root, framework_root)
    binding = (
        _validated_binding_fields(root, framework)
        if framework.is_relative_to(root)
        else None
    )
    policy_binding = gate_policy_binding_identity(root)
    _preflight_session(root, session_id)
    candidate, text = render_inputs(inputs)
    for relative in candidate["artifacts_referenced"]:
        ownership._path(root, relative)
    now = datetime.now(timezone.utc)
    candidate_with_binding: dict[str, Any] = {
        **candidate,
        "gate_policy_binding": policy_binding,
    }
    if binding is not None:
        candidate_with_binding["framework_binding"] = binding
    relative, payload, data = build_candidate_artifact(
        session_id,
        candidate_with_binding,
        timestamp=now.strftime("%Y%m%dT%H%M%S%fZ"),
        generated_at=now.isoformat(),
    )
    _require(assess_session_closeout_binding(session_id, root, payload)["status"] == "valid",
             "candidate does not bind to the existing session")
    candidate_path = ownership._path(root, relative.as_posix())
    text_path = ownership._path(root, ownership.TEXT)
    identity = {"relative_path": relative.as_posix(), "sha256": hashlib.sha256(data).hexdigest()}
    text_digest = hashlib.sha256(text).hexdigest()
    with ownership.execution_exclusion(root) as lease:
        # Recheck after exclusion; no caller can supply a second root assertion
        # as a substitute for the existing envelope or registered Git identity.
        locked_root, locked_framework = validate_framework_binding(root, framework)
        if binding is not None:
            _require(
                locked_framework.is_relative_to(locked_root)
                and _validated_binding_fields(locked_root, locked_framework) == binding,
                "framework binding drifted before candidate reservation",
            )
        _require(
            gate_policy_binding_identity(locked_root) == policy_binding,
            "gate policy binding drifted before candidate reservation",
        )
        _preflight_session(root, session_id)
        prior = ownership._owner(lease)
        _require(prior is None or prior["state"] != "HOLD"
                 or prior["hold_reason"] == "preparation_pending",
                 "closeout recovery HOLD cannot be replaced by preparation")
        existing = sorted(candidate_path.parent.glob("*.json"))
        _require(not existing or candidate_path.name > existing[-1].name,
                 "retry must append a newer candidate; clock/path collision")
        reserved = ownership.acquire_owner(lease, session_id, identity, text_digest)
        # Deliberately no rollback: failed writes retain HOLD and partial bytes.
        _write_payload(ownership._path(root, relative.as_posix()), data, exclusive=True)
        _write_payload(ownership._path(root, ownership.TEXT), text, exclusive=False)
        _require(candidate_path.read_bytes() == data and text_path.read_bytes() == text,
                 "reserved payload changed before confirmation")
        owner = ownership.confirm_prepared(lease, session_id, reserved["generation"])
    omitted = [key for key in _LEGACY if key not in inputs]
    advisories = []
    if inputs.get("checks_run", "NOT PROVIDED").strip().upper() == "NOT PROVIDED":
        advisories.append(
            "CHECKS_RUN: NOT PROVIDED fails legacy content sufficiency "
            "(no_observable_anchor) and blocks memory promotion. Explicitly provide "
            "NONE only if no checks genuinely ran, or record actual check commands "
            "and results, including failures. This advisory does not determine "
            "canonical closeout_status."
        )
    return {"status": "PREPARED", "state": owner["state"], "session_id": session_id,
            "consumer_root": str(root), "generation": owner["generation"],
            "candidate_identity": identity, "text_digest": text_digest,
            "closeout_executed": False, "omitted_legacy_fields": omitted,
            "advisories": advisories}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer-root", type=Path, required=True)
    parser.add_argument("--framework-root", type=Path, required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--input", type=Path, help="JSON input file; omit to read stdin")
    args = parser.parse_args(argv)
    try:
        _drop_codex_checkout_config(args.consumer_root)
        capability = preflight_r2_consumer_capability(args.consumer_root, args.framework_root)
        if capability["status"] == "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK":
            print(json.dumps({"status": "UNSUPPORTED", "capability": capability["status"],
                              "reason": capability["reason"],
                              "writes_attempted_by_this_invocation": False,
                              "prior_state_not_inspected": True,
                              "retry": "do_not_retry_same_layout"}, ensure_ascii=True))
            return 1
        if args.input:
            raw = args.input.read_text(encoding="utf-8-sig")
        elif isinstance(sys.stdin, io.StringIO):
            raw = sys.stdin.read()
        else:
            raw = sys.stdin.buffer.read().decode("utf-8-sig")
        result = prepare(args.consumer_root, args.framework_root, args.session_id, json.loads(raw))
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        error = str(exc)
        overrides = inherited_git_overrides()
        keys = [name for name in overrides if re.fullmatch(r"GIT_CONFIG_KEY_\d+", name)]
        if (keys and error == "Git environment overrides unsupported: " + ", ".join(overrides)
                and all(name == "GIT_CONFIG_COUNT" or re.fullmatch(r"GIT_CONFIG_(?:KEY|VALUE)_\d+", name)
                        for name in overrides)
                and all(os.environ[name].casefold() == "safe.directory" for name in keys)):
            error += ". To retry for a checkout you trust, clear the inherited GIT_* variables and, in the same process, use a process-scoped HOME whose .gitconfig sets safe.directory for the consumer root and its framework submodule"
        if isinstance(exc, subprocess.CalledProcessError):
            stderr = (exc.stderr or "").casefold()
            if re.search(r"(?m)^(?:fatal: )?detected dubious ownership\b"
                         r"|^[ \t]*git config --global --add safe\.directory[ \t]+\S", stderr):
                error = ("Git refused the checkout due to dubious ownership. Configure safe.directory for the "
                         "consumer root and its framework submodule in the account running prepare, using "
                         "a process-scoped HOME with a .gitconfig or the account's user-level Git config. "
                         + error)
        print(json.dumps({"status": "REJECTED", "error": error,
                          "partial_preparation_may_remain": True}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
