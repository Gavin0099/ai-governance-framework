"""Consumer-local caller of the existing documented R2 preparation protocol."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

sys.dont_write_bytecode = True
ROOT = Path("D:/cap5-consumer-20261201").resolve(strict=True)
FRAMEWORK = Path("D:/fw-cap5-baseline").resolve(strict=True)
SESSION = "01a2309b-0910-7a40-ab9f-c52ee84b6323"
AREA = ROOT / "artifacts/session-a" / SESSION
sys.path.insert(0, str(FRAMEWORK))

from governance_tools import shared_closeout_ownership as ownership
from governance_tools.prepare_closeout_candidate import (
    _preflight_session,
    _write_payload,
    gate_policy_binding_identity,
    render_inputs,
)
from runtime_hooks.core._canonical_closeout import (
    _run_semantic_validation,
    _validate_candidate_schema,
    assess_session_closeout_binding,
    build_candidate_artifact,
    read_session_envelope,
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_new_json(path, payload):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(payload, indent=2) + "\n")


def run_git(*arguments):
    command = ["C:/Program Files/Git/mingw64/bin/git.exe", *arguments]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    return {"command": command, "exit_code": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr}


def prepare():
    assert Path.cwd().resolve() == ROOT
    assert os.environ["CODEX_THREAD_ID"] == SESSION
    pointer = json.loads((ROOT / "artifacts/runtime/.current-session-id").read_bytes())
    envelope = read_session_envelope(SESSION, ROOT)
    assert envelope is not None and envelope["schema_version"] == "1.1"
    assert pointer["session_id"] == envelope["session_id"] == SESSION
    assert Path(envelope["repo_binding"]["consumer_root"]).resolve() == ROOT
    _preflight_session(ROOT, SESSION)

    commands = [
        run_git("-C", str(ROOT), "diff", "--check"),
        run_git("-C", str(ROOT), "diff", "--name-only"),
        run_git("-C", str(ROOT), "diff", "--cached", "--name-only"),
        run_git("-C", str(ROOT), "diff", "--", "src/slugify.py"),
        run_git("-c", "safe.directory=D:/fw-cap5-baseline", "-C", str(FRAMEWORK),
                "rev-parse", "HEAD"),
    ]
    receipt_evidence = []
    for name in ("tests-before.json", "tests-after.json"):
        path = AREA / name
        receipt = json.loads(path.read_bytes())
        receipt_evidence.append({
            "path": path.relative_to(ROOT).as_posix(), "sha256": digest(path),
            "receipt": receipt,
            "raw_logs": [{"path": relative, "sha256": digest(ROOT / relative)}
                         for relative in receipt["output_artifacts"]],
        })
    verification = {
        "session_id": SESSION, "consumer_root": str(ROOT),
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "python_executable": sys.executable, "python_version": sys.version,
        "source_sha256_after_successful_test_run": digest(ROOT / "src/slugify.py"),
        "git_commands": commands, "test_evidence": receipt_evidence,
        "implementation_committed": False,
    }
    write_new_json(AREA / "work-verification.json", verification)
    assert all(item["exit_code"] == 0 for item in commands)
    assert commands[1]["stdout"].splitlines() == ["src/slugify.py"]
    assert not commands[2]["stdout"].strip()
    assert commands[4]["stdout"].strip() == "f2ad4a1c73698c781e54fde078001f2e56ff7645"
    before, after = [item["receipt"] for item in receipt_evidence]
    assert before["exit_code"] == 1 and after["exit_code"] == 0
    assert before["command"] == after["command"]
    assert before["runner"] == after["runner"] == "governance_tools.test_evidence_receipt_writer"
    assert "3 failed" in (AREA / "tests-before.txt").read_text(encoding="utf-8")
    assert "3 passed" in (AREA / "tests-after.txt").read_text(encoding="utf-8")

    inputs = json.loads((AREA / "prepare-input.json").read_bytes())
    candidate, text = render_inputs(inputs)
    for relative in candidate["artifacts_referenced"]:
        assert ownership._path(ROOT, relative).is_file(), relative
    valid, reason = _validate_candidate_schema(candidate)
    assert valid, reason
    # No native pytest execution event is supplied by this caller.
    # The actual subprocess commands/results remain in CHECKS_RUN and receipts.
    assert _run_semantic_validation(
        candidate=candidate,
        existing_artifacts=frozenset(candidate["artifacts_referenced"]),
        runtime_signals={},
    ) == "valid"
    policy_binding = gate_policy_binding_identity(ROOT)
    now = datetime.now(timezone.utc)
    relative, payload, data = build_candidate_artifact(
        SESSION, {**candidate, "gate_policy_binding": policy_binding},
        timestamp=now.strftime("%Y%m%dT%H%M%S%fZ"), generated_at=now.isoformat(),
    )
    assert assess_session_closeout_binding(SESSION, ROOT, payload)["status"] == "valid"
    identity = {"relative_path": relative.as_posix(),
                "sha256": hashlib.sha256(data).hexdigest()}
    text_digest = hashlib.sha256(text).hexdigest()
    with ownership.execution_exclusion(ROOT) as lease:
        _preflight_session(ROOT, SESSION)
        assert gate_policy_binding_identity(ROOT) == policy_binding
        prior = ownership._owner(lease)
        assert (prior is None or prior["state"] != "HOLD"
                or prior["hold_reason"] == "preparation_pending"), "Recovery HOLD cannot be replaced"
        path = ownership._path(ROOT, relative.as_posix())
        existing = sorted(path.parent.glob("*.json"))
        assert not existing or path.name > existing[-1].name
        reserved = ownership.acquire_owner(lease, SESSION, identity, text_digest)
        # Payload failure intentionally retains HOLD and all written evidence.
        _write_payload(path, data, exclusive=True)
        text_path = ownership._path(ROOT, ownership.TEXT)
        _write_payload(text_path, text, exclusive=False)
        assert path.read_bytes() == data and text_path.read_bytes() == text
        owner = ownership.confirm_prepared(lease, SESSION, reserved["generation"])
        assert ownership._owner(lease) == owner
    return {
        "status": "PREPARED", "state": owner["state"], "session_id": SESSION,
        "consumer_root": str(ROOT), "generation": owner["generation"],
        "candidate_identity": identity, "text_digest": text_digest,
        "closeout_executed": False,
        "protocol": "execution_exclusion -> acquire_owner -> payload writes -> confirm_prepared",
        "framework_root": str(FRAMEWORK),
        "framework_commit": commands[4]["stdout"].strip(),
    }


if __name__ == "__main__":
    try:
        result = prepare()
    except Exception as exc:
        traceback.print_exc()
        result = {"status": "REJECTED", "error_type": type(exc).__name__,
                  "error": str(exc), "session_id": SESSION,
                  "partial_preparation_may_remain": True, "closeout_executed": False}
    write_new_json(AREA / "prepare-result.json", result)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "PREPARED" else 1)
