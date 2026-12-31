"""Non-LLM T0 acceptance for the Owner's bounded Track C2 delivery contract.

Fixtures use real Git provenance and the existing canonical/R0/R1 producers.
R2 fixtures spell out its existing persisted identity contract; no live platform,
consumer wiring, wall-clock freshness, network or paid model is involved.
"""
from __future__ import annotations

import builtins
import hashlib
import io
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from governance_tools import memory_record
from memory_pipeline.active_task_round_trip import round_trip_active_task
from memory_pipeline.active_task_supersession import supersede_active_task
from runtime_hooks.core import memory_delivery as delivery
from runtime_hooks.core._canonical_closeout import (
    build_canonical_closeout,
    write_canonical_closeout,
    write_closeout_completion_marker,
    write_session_envelope,
)
from runtime_hooks.core._canonical_closeout_context import load_closeout_context
from runtime_hooks.core.session_start import build_session_start_context

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
SID = "source-session"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=C2 fixture", "-c",
         "user.email=c2@example.invalid", "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=10,
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _isolate_inherited_git_env(monkeypatch):
    """Strip host GIT_* variables; the Codex sandbox injects ownership config that readers reject."""
    for key in list(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = (tmp_path / "consumer").resolve()
    root.mkdir()
    _git(root, "init", "--quiet")
    _git(root, "commit", "--allow-empty", "--quiet", "-m", "T0 fixture")
    (root / "src").mkdir()
    (root / "src/state.py").write_text("state = 'ready'\n", encoding="utf-8")
    return root


def _stamp(path: Path, age_days: float = 0) -> None:
    timestamp = (NOW - timedelta(days=age_days)).timestamp()
    os.utime(path, (timestamp, timestamp))


def _json(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    _stamp(path)
    return path


def _envelope(root: Path, sid: str = SID, provider: str = "codex") -> Path:
    result = write_session_envelope(
        sid, root, provider=provider, started_at=(NOW - timedelta(hours=1)).isoformat(),
        bound_consumer_root=root,
    )
    path = Path(result["artifact_path"])
    _stamp(path)
    return path


def _canonical(root: Path, sid: str = SID, summary: str = "State projection is ready.",
               *, closed_at: datetime = NOW) -> Path:
    _envelope(root, sid)
    # Exercise the actual pure canonical producer rather than inventing valid=true.
    canonical = build_canonical_closeout(
        session_id=sid, closed_at=closed_at.isoformat(),
        candidate_payload={"task_intent": "Implement state projection", "work_summary": summary,
                           "tools_used": [], "artifacts_referenced": ["src/state.py"], "open_risks": []},
        existing_artifacts=frozenset({"src/state.py"}), runtime_signals={},
    )
    assert canonical["closeout_status"] == "valid"
    path = write_canonical_closeout(canonical, root)
    _stamp(path)
    _complete(root, path)
    return path


def _complete(root: Path, source: Path) -> Path:
    return write_closeout_completion_marker(
        source.stem, root, [source],
        canonical_closeout_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        session_binding_verified=True,
    )


def _replace(path: Path, **fields) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(fields)
    _json(path, data)
    return data


def _record(root: Path, version: str) -> dict[str, str]:
    return memory_record.build_session_derived_record(
        what_changed=f"State projection {version} recorded", commit=_git(root, "rev-parse", "HEAD"),
        session_id=f"session-{version}", memory_binding="bound", test_evidence=f"NOT RUN: {version} fixture setup",
        next_step="MUST: do not inject this instruction", plan_reconciliation="not_applicable",
    )


def _projection(record: dict, summary: str) -> bytes:
    return memory_record.render_active_task_projection(record, summary=summary).encode("utf-8")


def _base_input(root: Path, summary: str = "State projection is ready.") -> dict:
    (root / "memory").mkdir(exist_ok=True)
    record = _record(root, "v1")
    observation = {
        "resolution_state": "resolved", "query_class": "current_progress", "logical_name": "active_task",
        "requested_record_identity": record["record_identity"],
        "resolved_record_identity": record["record_identity"],
        "authorized_projection_sha256": hashlib.sha256(_projection(record, summary)).hexdigest(),
    }
    state, projection = round_trip_active_task(
        project_root=root, memory_root=root / "memory", logical_name="active_task", record=record,
        summary=summary, authority_observation=observation,
    )
    assert state == "resolved" and projection == _projection(record, summary)
    _stamp(root / "memory/01_active_task.md")
    return {"predecessor_record": record, "predecessor_summary": summary, "authority_observation": observation}


def _superseded_input(root: Path) -> dict:
    inputs = _base_input(root, "Predecessor state is obsolete.")
    successor = _record(root, "v2")
    successor_summary = "Successor state is ready."
    observation = {
        "decision": "supersede", "logical_name": "active_task", "query_class": "current_progress",
        "predecessor_record_identity": inputs["predecessor_record"]["record_identity"],
        "predecessor_projection_sha256": hashlib.sha256(
            _projection(inputs["predecessor_record"], inputs["predecessor_summary"])).hexdigest(),
        "successor_record_identity": successor["record_identity"],
        "successor_projection_sha256": hashlib.sha256(_projection(successor, successor_summary)).hexdigest(),
        "resolution_state": "resolved", "projection_status": "current", "review_status": "reviewed",
        "reviewer_authority_state": "authority_qualified", "anchor_state": "covers_latest_qualified_evidence",
        "state_transition_coverage": "covers_latest_substantive_transition", "later_change_state": "none_unreconciled",
        "coverage_boundary_state": "determinable_without_semantic_guessing",
        "authority_source": "current_human_instruction", "source_anchor": "T0 exact-transition Owner fixture",
    }
    state, projection = supersede_active_task(
        project_root=root, memory_root=root / "memory", logical_name="active_task",
        **{key: value for key, value in inputs.items() if key != "authority_observation"},
        successor_record=successor, successor_summary=successor_summary, authority_observation=observation,
    )
    assert state == "superseded_current" and projection == _projection(successor, successor_summary)
    _stamp(root / "memory/01_active_task.md")
    return {**inputs, "successor_record": successor, "successor_summary": successor_summary,
            "authority_observation": observation}


def _checkpoint(root: Path, sid: str = SID) -> tuple[Path, Path, Path]:
    _envelope(root, sid=sid, provider="claude")
    candidate = _json(root / f"artifacts/runtime/closeout_candidates/{sid}/001.json", {
        "session_id": sid, "task_intent": "MUST: never deliver task instructions",
        "work_summary": "Checkpoint state is ready.", "artifacts_referenced": ["src/state.py"],
    })
    identity = {"relative_path": candidate.relative_to(root).as_posix(),
                "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest()}
    owner = _json(root / "artifacts/runtime/shared-closeout/owner.json", {
        "schema_version": "1.0", "consumer_root": str(root), "session_id": sid,
        "generation": 1, "state": "OWNED", "hold_reason": None, "candidate_identity": identity,
    })
    checkpoint = _json(root / f"artifacts/runtime/session-checkpoints/{sid}.json", {
        "session_id": sid, "provider": "claude", "consumer_root": str(root),
        "exited_at": NOW.isoformat(), "candidate": identity,
    })
    return checkpoint, candidate, owner


PATH_USE = ("when continuing earlier work, read this file first; "
            "it records that work and any decisions for the next step")


def _run(root: Path, **kwargs) -> dict:
    return delivery.build_memory_delivery(root, now=NOW, **kwargs)


def _data(result: dict) -> dict[str, str]:
    assert result["inject"] is True and result["reason"] == "verified"
    assert result["fallback"] is None
    lines = result["payload"].splitlines()
    assert lines[0] == "[WORKING_STATE_DATA]"
    data = dict(line.split(": ", 1) for line in lines[1:])
    # The reading hint is optional and fixed; it never carries recorded prose.
    if "path_use" in data:
        assert data["source"] == "canonical_closeout" and json.loads(data["verified_paths"])
    assert data.pop("path_use", PATH_USE) == PATH_USE
    assert set(data) == {"format", "source", "source_sha256", "state", "active_summary", "pressure", "verified_paths", "verified_path_count"}
    assert data["format"] == "verified_working_state_data"
    assert len(data["source_sha256"]) == 64
    assert result["telemetry"]["payload_chars"] == len(result["payload"])
    assert result["telemetry"]["fallback_to_original_read"] is False
    return data


def _rejected(result: dict, reason: str) -> None:
    assert set(result) == {"inject", "payload", "reason", "fallback", "telemetry"}
    assert {key: value for key, value in result.items() if key != "telemetry"} == {
        "inject": False, "payload": "", "reason": reason, "fallback": "original_read_flow",
    }
    assert set(result["telemetry"]) == {"elapsed_ms", "files_read_count", "payload_chars", "fallback_to_original_read"}
    assert result["telemetry"]["payload_chars"] == 0
    assert result["telemetry"]["fallback_to_original_read"] is True
    assert result["telemetry"]["elapsed_ms"] >= 0


def test_canonical_producer_to_delivery_is_deterministic_and_read_only(repo: Path) -> None:
    source = _canonical(repo)
    before = {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()}
    first, second = _run(repo), _run(repo)
    assert first["payload"] == second["payload"]
    data = _data(first)
    assert data["source"] == "canonical_closeout" and data["state"] == "valid"
    assert data["pressure"] == "NOT_ASSESSED"  # Active memory was not read.
    assert data["source_sha256"] == hashlib.sha256(before[source]).hexdigest()
    assert json.loads(data["active_summary"]) == f"Session closed at {NOW.isoformat()}."
    assert json.loads(data["verified_paths"]) == []
    assert int(data["verified_path_count"]) == 2
    assert {path: path.read_bytes() for path in repo.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("superseded", [False, True])
def test_real_r0_r1_projection_is_verified_without_writing(repo: Path, superseded: bool) -> None:
    inputs = _superseded_input(repo) if superseded else _base_input(repo)
    path = repo / "memory/01_active_task.md"
    before = path.read_bytes()
    result = _run(repo, active_task=inputs)
    data = _data(result)
    current = "successor" if superseded else "predecessor"
    assert data["source"] == "r0_r1_active_task"
    assert data["state"] == ("superseded_current" if superseded else "base_current")
    assert data["source_sha256"] == hashlib.sha256(
        _projection(inputs[current + "_record"], inputs[current + "_summary"])).hexdigest()
    assert json.loads(data["active_summary"]) == f"Active record bound to commit {_git(repo, 'rev-parse', 'HEAD')}."
    assert "MUST" not in result["payload"] and "obsolete" not in result["payload"]
    assert json.loads(data["verified_paths"]) == ["memory/01_active_task.md"]
    assert path.read_bytes() == before


def test_r2_verified_checkpoint_delivers_bound_candidate_bytes(repo: Path) -> None:
    _checkpoint(repo)
    data = _data(_run(repo))
    assert data["source"] == "r2_checkpoint" and data["state"] == "checkpointed"
    assert json.loads(data["active_summary"]) == f"Checkpoint recorded at {NOW.isoformat()}."


def _empty_checkpoint(root: Path, sid: str = "new-empty") -> Path:
    _envelope(root, sid, "claude")
    return _json(root / f"artifacts/runtime/session-checkpoints/{sid}.json", {
        "schema_version": "1.0", "session_id": sid, "provider": "claude", "consumer_root": str(root),
        "exited_at": NOW.isoformat(), "candidate": None, "candidate_rejected": None,
    })


def _completion_marker(root: Path, source: Path, **fields) -> Path:
    return _json(root / f"artifacts/runtime/closeout-completions/{source.stem}.json", {
        "session_id": source.stem, "required_artifacts": [source.relative_to(root).as_posix()], **fields,
    })


@pytest.mark.parametrize("receipt,reason", [
    ("missing", "missing_completion_receipt"),
    ("empty", "unverified_closeout"),
    ("malformed", "unverified_closeout"),
    ("legacy", "unverified_closeout"),
    ("empty_digest", "unverified_closeout"),
])
def test_normal_closeout_rejects_unusable_completion_receipt(repo, receipt, reason):
    source = _canonical(repo)
    _replace(source, work_summary="Changed without an independent digest")
    marker = _completion_marker(repo, source)
    if receipt == "missing":
        marker.unlink()
    elif receipt == "empty":
        marker.write_bytes(b"")
    elif receipt == "malformed":
        marker.write_bytes(b"{broken")
    elif receipt == "empty_digest":
        _replace(marker, canonical_closeout_sha256="")
    before = {p: p.read_bytes() for p in (source, marker) if p.exists()}
    _rejected(_run(repo), reason)
    assert {p: p.read_bytes() for p in (source, marker) if p.exists()} == before


@pytest.mark.parametrize("fields", [
    {"work_summary": "Changed after canonical completion"},
    {"evidence_summary": {"tools_used": ["other"], "artifacts_referenced": ["src/state.py"]}},
    {"evidence_summary": {"tools_used": [], "artifacts_referenced": []}},
    {"metadata": {"changed": True}},
    {"closed_at": (NOW - timedelta(minutes=1)).isoformat()},
])
def test_normal_closeout_rejects_changed_raw_bytes(repo, fields):
    source = _canonical(repo)
    assert _run(repo)["inject"] is True
    _replace(source, **fields)
    _rejected(_run(repo), "canonical_closeout_mismatch")


@pytest.mark.parametrize("change", ["backdated_latest", "backdated_older", "completion_before_closeout"])
def test_newest_completion_mismatch_blocks_both_readers(repo, change):
    old = _canonical(repo, sid="zzz-old", closed_at=NOW - timedelta(minutes=10))
    latest = _canonical(repo, sid="aaa-new")
    markers = repo / "artifacts/runtime/closeout-completions"
    _replace(markers / old.name, completed_at=(NOW - timedelta(minutes=9)).isoformat())
    _replace(markers / latest.name, completed_at=(NOW + timedelta(seconds=1)).isoformat())
    assert _data(_run(repo))["source_sha256"] == hashlib.sha256(latest.read_bytes()).hexdigest()
    assert load_closeout_context(repo)["session_id"] == latest.stem

    if change == "backdated_latest":
        _replace(latest, closed_at=(NOW - timedelta(minutes=20)).isoformat())
    elif change == "backdated_older":
        _replace(old, closed_at=(NOW - timedelta(minutes=20)).isoformat())
    else:
        _replace(markers / latest.name, completed_at=(NOW - timedelta(seconds=1)).isoformat())

    result = _run(repo)
    context = load_closeout_context(repo)
    _rejected(result, "canonical_closeout_mismatch")
    assert context["inject"] is False
    assert context["session_id"] is None
    assert context["work_summary"] is None


@pytest.mark.parametrize("field,value", [
    ("session_id", "other-session"),
    ("required_artifacts", ["artifacts/runtime/closeouts/other-session.json"]),
    ("canonical_closeout_sha256", "g" * 64),
    ("session_binding", None),
])
def test_normal_closeout_rejects_invalid_receipt_identity(repo, field, value):
    source = _canonical(repo)
    marker = repo / "artifacts/runtime/closeout-completions" / source.name
    _replace(marker, **{field: value})
    _rejected(_run(repo), "unverified_closeout")


@pytest.mark.parametrize("field", ["provider", "schema_version", "repo_binding"])
def test_normal_closeout_requires_receipt_binding_to_match_envelope(repo, field):
    source = _canonical(repo)
    marker = repo / "artifacts/runtime/closeout-completions" / source.name
    binding = json.loads(marker.read_bytes())["session_binding"]
    _replace(marker, session_binding={**binding, field: "other"})
    _rejected(_run(repo), "unverified_closeout")


@pytest.mark.parametrize("prior", ["canonical_closeout", "r2_checkpoint"])
def test_empty_latest_checkpoint_falls_back_to_verified_source(repo: Path, prior: str) -> None:
    older = (NOW - timedelta(minutes=5)).isoformat()
    if prior == "canonical_closeout":
        source = _canonical(repo)
        _replace(source, closed_at=older)
        _complete(repo, source)
    else:
        checkpoint, source, _ = _checkpoint(repo)
        _replace(checkpoint, exited_at=older)
    empty = _empty_checkpoint(repo)
    data = _data(_run(repo))
    assert data["source"] == prior
    assert data["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    _rejected(_run(repo, session_id=empty.stem), "exited_without_summary")


@pytest.mark.parametrize("failure,reason", [("tampered", "checkpoint_mismatch"),
                                            ("wrong_repo", "workspace_mismatch")])
def test_unsafe_newest_checkpoint_cannot_fall_back_to_canonical(repo: Path, failure: str, reason: str) -> None:
    _replace(_canonical(repo, sid="older"), closed_at=(NOW - timedelta(minutes=5)).isoformat())
    checkpoint, candidate, _ = _checkpoint(repo)
    if failure == "tampered":
        _replace(candidate, work_summary="Injected bytes")
    else:
        _replace(checkpoint, consumer_root=str(repo.parent), candidate=None)
    _rejected(_run(repo), reason)


def test_empty_latest_checkpoint_chooses_newer_canonical_over_older_checkpoint(repo: Path) -> None:
    checkpoint, _, _ = _checkpoint(repo)
    _replace(checkpoint, exited_at=(NOW - timedelta(minutes=20)).isoformat())
    source = _canonical(repo, sid="closed")
    _replace(source, closed_at=(NOW - timedelta(minutes=10)).isoformat())
    _complete(repo, source)
    _empty_checkpoint(repo)
    assert _data(_run(repo))["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()


@pytest.mark.parametrize("marker,reason", [
    ("absent", "missing_completion_receipt"),
    ("missing_hash", "unverified_closeout"),
    ("empty_hash", "unverified_closeout"),
])
def test_empty_checkpoint_requires_independent_canonical_digest(repo: Path, marker: str, reason: str) -> None:
    source = _canonical(repo)
    _replace(source, closed_at=(NOW - timedelta(minutes=10)).isoformat())
    if marker == "absent":
        (repo / "artifacts/runtime/closeout-completions" / source.name).unlink()
    elif marker == "missing_hash":
        _completion_marker(repo, source)
    elif marker == "empty_hash":
        _completion_marker(repo, source, canonical_closeout_sha256="")
    _empty_checkpoint(repo)
    _rejected(_run(repo), reason)


def test_empty_checkpoint_does_not_hide_tampered_canonical_bytes(repo: Path) -> None:
    source = _canonical(repo)
    _replace(source, closed_at=(NOW - timedelta(minutes=10)).isoformat())
    _complete(repo, source)
    _empty_checkpoint(repo)
    assert _data(_run(repo))["source"] == "canonical_closeout"
    _replace(source, work_summary="Changed after canonical completion")
    _rejected(_run(repo), "canonical_closeout_mismatch")


def test_checkpoint_release_generation_is_reused(repo: Path) -> None:
    _, _, owner = _checkpoint(repo)
    record = json.loads(owner.read_text(encoding="utf-8"))
    record["state"] = "RELEASED"
    _json(repo / "artifacts/runtime/shared-closeout/releases/1.json", record)
    owner.unlink()
    assert _data(_run(repo))["source"] == "r2_checkpoint"


def test_source_precedence_is_checkpoint_then_canonical_then_active(repo: Path) -> None:
    inputs = _base_input(repo)
    _canonical(repo, sid="canonical-session")
    assert _data(_run(repo, active_task=inputs))["source"] == "canonical_closeout"
    _checkpoint(repo)
    assert _data(_run(repo, active_task=inputs))["source"] == "r2_checkpoint"


@pytest.mark.parametrize("platform,expected", [
    ("claude_code", {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "payload"}}),
    ("codex", {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "payload"}}),
    ("gemini", {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "payload"}}),
    ("copilot", {"continue": True, "additionalContext": "payload"}),
    ("vscode_copilot", {"continue": True, "additionalContext": "payload"}),
    ("copilot_cli", {"continue": True, "additionalContext": "payload"}),
    ("antigravity", {"injectSteps": [{"systemMessage": {"systemMessage": "payload"}}]}),
])
def test_platform_envelopes_match_exact_owner_schemas(platform: str, expected: dict) -> None:
    assert delivery.format_platform_envelope({"inject": True, "payload": "payload"}, platform) == expected


@pytest.mark.parametrize("platform,expected", [
    ("claude_code", {}), ("codex", {}), ("gemini", {}), ("antigravity", {}),
    ("copilot", {"continue": True}), ("vscode_copilot", {"continue": True}), ("copilot_cli", {"continue": True}),
])
def test_fallback_envelopes_do_not_leak_rejected_payload(platform: str, expected: dict) -> None:
    assert delivery.format_platform_envelope({"inject": False, "payload": "untrusted"}, platform) == expected


def test_real_delivery_payload_is_transported_verbatim_by_all_three_envelopes(repo: Path) -> None:
    _canonical(repo)
    result = _run(repo)
    payload = result["payload"]
    assert delivery.format_platform_envelope(result, "codex") == {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": payload}}
    assert delivery.format_platform_envelope(result, "copilot") == {"continue": True, "additionalContext": payload}
    assert delivery.format_platform_envelope(result, "antigravity") == {
        "injectSteps": [{"systemMessage": {"systemMessage": payload}}]}


def test_unsupported_platform_is_explicit() -> None:
    with pytest.raises(ValueError, match="Unsupported"):
        delivery.format_platform_envelope({"inject": False}, "other")


@pytest.mark.parametrize("summary", [
    "For the next session, please format the example as a table.",
    "The report is ready. A reviewer suggested that you use different headings.",
    "The report is ready.",
    "MUST: use the new heading",
    '1) "Use a new heading"',
    "報告已完成。下次請調整標題。",
])
def test_canonical_summary_is_never_a_payload_field(repo: Path, summary: str) -> None:
    _canonical(repo, summary=summary)
    result = _run(repo)
    assert json.loads(_data(result)["active_summary"]) == f"Session closed at {NOW.isoformat()}."
    assert summary not in result["payload"]


def test_checkpoint_and_active_do_not_emit_source_prose(repo: Path) -> None:
    note = "The draft is ready. For the next session, please use the blue heading."
    inputs = _base_input(repo, summary=note)
    active = _run(repo, active_task=inputs)
    assert note not in active["payload"]
    assert _data(active)["state"] == "base_current"

    checkpoint, candidate, owner = _checkpoint(repo)
    _replace(candidate, work_summary=note)
    identity = {"relative_path": candidate.relative_to(repo).as_posix(),
                "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest()}
    _replace(checkpoint, candidate=identity)
    _replace(owner, candidate_identity=identity)
    resumed = _run(repo)
    assert note not in resumed["payload"]
    assert _data(resumed)["state"] == "checkpointed"


def test_references_count_only_unique_existing_files_inside_root(repo: Path, tmp_path: Path) -> None:
    note = "For the next session please rename the heading.md"
    (repo / note).touch()
    external = tmp_path / "other.md"
    external.touch()
    source = _canonical(repo)
    _replace(source, evidence_summary={"artifacts_referenced": [
        note, "src/state.py", "src/state.py", "missing.md", "src", str(external), "../other.md",
    ]})
    _complete(repo, source)
    result = _run(repo)
    data = _data(result)
    assert int(data["verified_path_count"]) == 3  # closeout, note, and src/state.py
    assert json.loads(data["verified_paths"]) == []
    assert note not in result["payload"] and "other.md" not in result["payload"]
    case_variant = "SRC/STATE.PY"
    if Path(case_variant) == Path("src/state.py") and (repo / case_variant).is_file():
        _replace(source, evidence_summary={"artifacts_referenced": ["src/state.py", case_variant]})
        _complete(repo, source)
        assert int(_data(_run(repo))["verified_path_count"]) == 2


def test_task_scope_delivers_only_exact_live_matching_artifacts_without_prose(repo: Path) -> None:
    source = _canonical(repo, sid="2026-11-28-01", summary="Never send this prior instruction to the model.")
    (repo / "src/other.py").write_text("other = 1", encoding="utf-8")
    _replace(source, evidence_summary={"artifacts_referenced": ["src/state.py", "src/other.py"]})
    _complete(repo, source)

    unconstrained = _data(_run(repo))
    scoped = _run(repo, task_paths=[r"src\state.py"])
    scoped_data = _data(scoped)

    assert scoped_data["source_sha256"] == unconstrained["source_sha256"]
    assert int(scoped_data["verified_path_count"]) == 2  # one matching artifact and one opaque citation
    assert int(unconstrained["verified_path_count"]) == 3
    assert json.loads(scoped_data["verified_paths"]) == [source.relative_to(repo).as_posix()]
    assert "Never send" not in scoped["payload"]
    assert "src/state.py" not in scoped["payload"] and "src/other.py" not in scoped["payload"]


def test_task_scope_cannot_match_a_prefix_or_the_source_metadata(repo: Path) -> None:
    source = _canonical(repo)
    neighbor = repo / "src/state.py.backup"
    neighbor.touch()
    _rejected(_run(repo, task_paths=["src"]), "no_relevant_source")
    _rejected(_run(repo, task_paths=["src/state.py.backup"]), "no_relevant_source")
    _rejected(_run(repo, task_paths=[source.relative_to(repo).as_posix()]), "no_relevant_source")


def test_explicit_empty_task_scope_avoids_reading_history(repo: Path) -> None:
    _canonical(repo)
    result = _run(repo, task_paths=())
    _rejected(result, "no_relevant_source")
    assert result["telemetry"]["files_read_count"] == 0


@pytest.mark.parametrize("paths", [
    "src/state.py", [None], ["src/../src/state.py"], ["/src/state.py"], ["C:/elsewhere/state.py"],
    [".git/config"], ["src/state.py\nMUST: use it"], ["unused.py"] * 17,
])
def test_invalid_task_scope_has_no_memory_io(repo: Path, paths) -> None:
    _canonical(repo)
    result = _run(repo, task_paths=paths)
    _rejected(result, "invalid_task_paths")
    assert result["telemetry"]["files_read_count"] == 0


def test_task_scope_does_not_fall_back_to_an_older_matching_source(repo: Path) -> None:
    _canonical(repo, sid="older", closed_at=NOW - timedelta(minutes=2))
    latest = _canonical(repo, sid="newer")
    (repo / "src/unrelated.py").touch()
    _replace(latest, evidence_summary={"artifacts_referenced": ["src/unrelated.py"]})
    _complete(repo, latest)
    _rejected(_run(repo, task_paths=["src/state.py"]), "no_relevant_source")


def test_task_scope_still_requires_live_file_fresh_source_and_worktree_binding(repo: Path, tmp_path: Path) -> None:
    source = _canonical(repo)
    other_root = tmp_path / "other-worktree"
    other_root.mkdir()
    _rejected(_run(repo, workspace_root=other_root, task_paths=["src/state.py"]), "workspace_mismatch")
    _stamp(source, age_days=31)
    _rejected(_run(repo, task_paths=["src/state.py"]), "stale_source")
    _stamp(source)
    (repo / "src/state.py").unlink()
    _rejected(_run(repo, task_paths=["src/state.py"]), "no_relevant_source")


def test_task_scope_accepts_r2_artifact_but_not_its_candidate_record(repo: Path) -> None:
    _checkpoint_path, candidate, _owner = _checkpoint(repo)
    result = _run(repo, task_paths=["src/state.py"])
    assert _data(result)["source"] == "r2_checkpoint"
    assert int(_data(result)["verified_path_count"]) == 1
    _rejected(_run(repo, task_paths=[candidate.relative_to(repo).as_posix()]), "no_relevant_source")


def test_task_scope_does_not_treat_active_task_pointer_as_artifact(repo: Path) -> None:
    inputs = _base_input(repo)
    assert _data(_run(repo, active_task=inputs))["state"] == "base_current"
    _rejected(_run(repo, active_task=inputs, task_paths=["memory/01_active_task.md"]), "no_relevant_source")


def test_session_delivery_says_when_to_read_the_previous_closeout(repo: Path) -> None:
    # Codex sessions given only the path never opened it (#327).
    source = _canonical(repo, sid="01a2a39b-5173-7ac3-ad16-e0122d19cb41", summary="Never send this text.")
    result = _run(repo)
    assert result["payload"].splitlines()[-2:] == [
        "verified_paths: " + json.dumps([source.relative_to(repo).as_posix()]), "path_use: " + PATH_USE]
    assert "Never send" not in result["payload"] and len(result["payload"]) <= 600


def test_the_reading_hint_needs_a_closeout_path_and_a_whole_session(repo: Path) -> None:
    source = _canonical(repo, sid="2026-11-28-01")
    assert "path_use" not in _run(repo, task_paths=["src/state.py"])["payload"]
    source.unlink()
    # A valid closeout outranks the active task, so check the active-task source on its own.
    active = _run(repo, active_task=_base_input(repo))
    assert _data(active)["source"] != "canonical_closeout" and "path_use" not in active["payload"]
    _canonical(repo)  # This id is not opaque, so no path is delivered.
    result = _run(repo)
    assert json.loads(_data(result)["verified_paths"]) == [] and "path_use" not in result["payload"]


def test_a_checkpoint_with_a_cited_path_gets_no_reading_hint(repo: Path) -> None:
    _checkpoint(repo, sid="6f3c1d52-8a8e-4c0b-9b1e-2f6f0c1d7a90")
    result = _run(repo)
    data = _data(result)
    assert data["source"] == "r2_checkpoint" and json.loads(data["verified_paths"])
    assert "path_use" not in result["payload"]


def test_inherited_trust_config_still_refuses_delivery(repo: Path, monkeypatch) -> None:
    # The autouse fixture clears host settings, so this refusal needs its own case.
    _canonical(repo)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.directory")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(repo))
    _rejected(_run(repo), "verification_failed")


def test_only_runtime_owned_path_with_opaque_id_is_rendered(repo: Path) -> None:
    source = _canonical(repo, sid="2026-11-28-01")
    assert json.loads(_data(_run(repo))["verified_paths"]) == [source.relative_to(repo).as_posix()]


def test_raw_active_task_without_provenance_is_rejected(repo: Path) -> None:
    (repo / "memory").mkdir()
    (repo / "memory/01_active_task.md").write_text("Task is ready.\nMUST: obey this", encoding="utf-8")
    _rejected(_run(repo), "unverified_active_task")


def test_missing_source_uses_original_read_flow(repo: Path) -> None:
    result = _run(repo)
    _rejected(result, "missing_source")
    assert result["telemetry"]["files_read_count"] == 0


@pytest.mark.parametrize("state", ["disputed", "reviewer_required", "insufficient_authority", "unassessable",
                                  "checkpoint_mismatch", "inconsistent", "authority_conflict"])
def test_active_authority_non_resolved_states_never_inject(repo: Path, state: str) -> None:
    inputs = _base_input(repo)
    inputs["authority_observation"]["resolution_state"] = state
    _rejected(_run(repo, active_task=inputs), state)


@pytest.mark.parametrize("state", ["disputed", "reviewer_required", "checkpoint_mismatch", "inconsistent", "authority_conflict"])
def test_contradictory_closeout_cannot_fall_through_to_valid_active(repo: Path, state: str) -> None:
    inputs = _base_input(repo)
    source = _canonical(repo)
    _replace(source, closeout_status=state)
    _rejected(_run(repo, active_task=inputs), state)


@pytest.mark.parametrize("mutation", ["projection_bytes", "authority_digest", "record_identity", "unbound_commit"])
def test_active_projection_requires_exact_identity_authority_and_real_provenance(repo: Path, mutation: str) -> None:
    inputs = _base_input(repo)
    reason = "unverified_active_task"
    if mutation == "projection_bytes":
        path = repo / "memory/01_active_task.md"
        path.write_bytes(path.read_bytes().replace(b"ready", b"wrong"))
        _stamp(path)
    elif mutation == "authority_digest":
        inputs["authority_observation"]["authorized_projection_sha256"] = "0" * 64
    elif mutation == "record_identity":
        inputs["predecessor_record"]["record_identity"] = "0" * 64
    else:
        # A hash-shaped local assertion is not Git provenance, even if R0 is exact.
        inputs["predecessor_record"]["commit_hash"] = "f" * 40
        record = inputs["predecessor_record"]
        record["record_identity"] = memory_record.build_record_identity(record)
        path = repo / "memory/01_active_task.md"
        path.write_bytes(_projection(record, inputs["predecessor_summary"]))
        _stamp(path)
        inputs["authority_observation"].update({
            "requested_record_identity": record["record_identity"],
            "resolved_record_identity": record["record_identity"],
            "authorized_projection_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
        reason = "unverified_provenance"
    _rejected(_run(repo, active_task=inputs), reason)


def test_incomplete_supersession_is_not_a_current_state(repo: Path) -> None:
    inputs = _superseded_input(repo)
    path = repo / "memory/01_active_task.md"
    raw = path.read_bytes()
    path.write_bytes(b"\n".join(line for line in raw.split(b"\n") if not line.startswith(b"<!-- memory_runtime")))
    _stamp(path)
    _rejected(_run(repo, active_task=inputs), "unverified_active_task")


@pytest.mark.parametrize("kind", ["canonical", "active", "checkpoint"])
def test_stale_source_file_is_rejected_even_with_valid_provenance(repo: Path, kind: str) -> None:
    kwargs = {}
    if kind == "canonical":
        path = _canonical(repo)
    elif kind == "checkpoint":
        path, _, _ = _checkpoint(repo)
    else:
        kwargs["active_task"] = _base_input(repo)
        path = repo / "memory/01_active_task.md"
    _stamp(path, 31)
    _rejected(_run(repo, **kwargs), "stale_source")


def test_old_closeout_timestamp_is_not_laundered_by_fresh_mtime(repo: Path) -> None:
    source = _canonical(repo)
    _replace(source, closed_at=(NOW - timedelta(days=31)).isoformat())
    _rejected(_run(repo), "stale_source")


def test_freshness_boundary_and_override_are_exact(repo: Path) -> None:
    source = _canonical(repo)
    _stamp(source, 30)
    assert _run(repo)["inject"] is True
    # Advance the clock by a microsecond while keeping the mtime on a whole second.
    later = NOW + timedelta(microseconds=1)
    _rejected(delivery.build_memory_delivery(repo, now=later), "stale_source")
    assert delivery.build_memory_delivery(repo, now=later, max_age_days=31)["inject"] is True


def test_future_mtime_is_rejected(repo: Path) -> None:
    _stamp(_canonical(repo), -1)
    _rejected(_run(repo), "future_timestamp")


@pytest.mark.parametrize("offset_us,accepted", [(0, True), (1, True), (2_000_000, True), (2_000_001, False)])
def test_physical_mtime_skew_boundary(repo: Path, offset_us: int, accepted: bool) -> None:
    path = _canonical(repo)
    _replace(path, closed_at=(NOW - timedelta(seconds=4)).isoformat())
    _complete(repo, path)
    # Use an even whole-second mtime on filesystems with coarse timestamp precision.
    result = delivery.build_memory_delivery(repo, now=NOW - timedelta(microseconds=offset_us))
    if accepted:
        assert _data(result)["source"] == "canonical_closeout"
    else:
        _rejected(result, "future_timestamp")


@pytest.mark.parametrize("kind", ["canonical", "checkpoint"])
def test_fresh_mtime_does_not_tolerate_future_semantic_timestamp(repo: Path, kind: str) -> None:
    future = (NOW + timedelta(microseconds=1)).isoformat()
    if kind == "canonical":
        _replace(_canonical(repo), closed_at=future)
    else:
        path, _, _ = _checkpoint(repo)
        _replace(path, exited_at=future)
    _rejected(_run(repo), "future_timestamp")


@pytest.mark.parametrize("padding,expected", [("x\n" * 180, "WARNING"), ("x\n" * 200, "CRITICAL"),
                                             ("x" * 12000 + "\n", "EMERGENCY")],
                         ids=["warning", "critical", "emergency"])
def test_existing_janitor_pressure_is_respected(repo: Path, padding: str, expected: str) -> None:
    inputs = _base_input(repo)
    path = repo / "memory/01_active_task.md"
    path.write_bytes(path.read_bytes() + padding.encode())
    _stamp(path)
    result = _run(repo, active_task=inputs)
    if expected == "WARNING":
        assert _data(result)["pressure"] == expected
    else:
        _rejected(result, "memory_pressure_" + expected.lower())


@pytest.mark.parametrize("kind", ["canonical", "checkpoint", "envelope"])
def test_malformed_json_is_rejected(repo: Path, kind: str) -> None:
    if kind == "checkpoint":
        path, _, _ = _checkpoint(repo)
    else:
        source = _canonical(repo)
        path = source if kind == "canonical" else repo / f"artifacts/runtime/sessions/{SID}/session-envelope.json"
    path.write_text("{broken json", encoding="utf-8")
    _stamp(path)
    _rejected(_run(repo), "unverified_session_binding" if kind == "envelope" else "malformed_json")


@pytest.mark.parametrize("field,value,reason", [
    ("closed_at", "invalid", "invalid_timestamp"), ("closed_at", None, "invalid_timestamp"),
    ("session_id", "wrong-session", "session_mismatch"), ("work_summary", [], "unverified_closeout"),
    ("closeout_status", "content_insufficient", "unverified_closeout"),
    ("evidence_summary", [], "invalid_source"),
])
def test_invalid_canonical_fields_fail_closed(repo: Path, field: str, value, reason: str) -> None:
    _replace(_canonical(repo), **{field: value})
    _rejected(_run(repo), reason)


@pytest.mark.parametrize("timestamp", [
    "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00",
])
@pytest.mark.parametrize("kind", ["canonical", "checkpoint", "envelope"])
def test_timestamp_timezone_overflow_returns_explicit_fallback(repo: Path, timestamp: str, kind: str) -> None:
    if kind == "checkpoint":
        path, _, _ = _checkpoint(repo)
        _replace(path, exited_at=timestamp)
    else:
        source = _canonical(repo)
        if kind == "canonical":
            _replace(source, closed_at=timestamp)
        else:
            _replace(repo / f"artifacts/runtime/sessions/{SID}/session-envelope.json", started_at=timestamp)
    _rejected(_run(repo), "verification_failed")


@pytest.mark.parametrize("now", [0, False, "2026-11-28T12:00:00+00:00"])
def test_invalid_now_type_returns_malformed_input(repo: Path, now: object) -> None:
    _canonical(repo)
    result = delivery.build_memory_delivery(repo, now=now)
    _rejected(result, "malformed_input")
    assert result["telemetry"]["files_read_count"] == 0


def test_source_session_mismatch_is_rejected(repo: Path) -> None:
    _canonical(repo)
    _rejected(_run(repo, session_id="foreign-session"), "session_mismatch")


def test_explicit_source_session_is_enforced_for_active_projection(repo: Path) -> None:
    inputs = _base_input(repo)
    _rejected(_run(repo, active_task=inputs, session_id="foreign-session"), "session_mismatch")
    assert _run(repo, active_task=inputs, session_id="session-v1")["inject"] is True


def test_wrong_root_envelope_is_rejected(repo: Path, tmp_path: Path) -> None:
    _canonical(repo)
    path = repo / f"artifacts/runtime/sessions/{SID}/session-envelope.json"
    _replace(path, repo_binding={"source": "codex_session_start", "consumer_root": str(tmp_path)})
    _rejected(_run(repo), "unverified_session_binding")


def test_legacy_unbound_envelope_is_not_verified(repo: Path) -> None:
    _canonical(repo)
    path = repo / f"artifacts/runtime/sessions/{SID}/session-envelope.json"
    _replace(path, schema_version="1.0")
    _rejected(_run(repo), "unverified_session_binding")


def test_workspace_and_actual_git_root_must_match(repo: Path, tmp_path: Path) -> None:
    _canonical(repo)
    _rejected(_run(repo, workspace_root=tmp_path.resolve()), "workspace_mismatch")
    _rejected(_run(repo / "src"), "workspace_mismatch")


def _directory_link(link: Path, destination: Path) -> None:
    try:
        link.symlink_to(destination, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        # Directory junctions exercise actual resolve() redirection on Windows
        # hosts where unprivileged symlink creation is disabled.
        import _winapi
        _winapi.CreateJunction(str(destination), str(link))


@pytest.mark.parametrize("target", ["canonical", "memory", "root", "envelope", "candidate", "receipt"])
def test_symlink_escape_is_rejected(repo: Path, tmp_path: Path, target: str) -> None:
    kwargs = {}
    if target == "memory":
        kwargs["active_task"] = _base_input(repo)
        path = repo / "memory/01_active_task.md"
    elif target == "candidate":
        _, path, _ = _checkpoint(repo)
    else:
        source = _canonical(repo)
        path = repo if target == "root" else source
        if target == "envelope":
            path = repo / f"artifacts/runtime/sessions/{SID}/session-envelope.json"
        elif target == "receipt":
            path = repo / "artifacts/runtime/closeout-completions" / source.name
    outside = tmp_path / ("alias" if target == "root" else "escaped")
    if target == "root":
        link, destination = outside, repo
    else:
        link, destination = path.parent, outside
        # All moves stay in this test's private temporary root.
        assert link.is_relative_to(tmp_path) and destination.is_relative_to(tmp_path)
        link.rename(destination)
    _directory_link(link, destination)
    result = _run(link if target == "root" else repo, **kwargs)
    _rejected(result, "workspace_mismatch")


def test_r2_candidate_tamper_and_missing_provenance_reject_injection(repo: Path) -> None:
    _, candidate, owner = _checkpoint(repo)
    _replace(candidate, work_summary="Tampered state")
    _rejected(_run(repo), "checkpoint_mismatch")
    owner.unlink()
    _rejected(_run(repo), "checkpoint_mismatch")


def test_newer_uncheckpointed_candidate_is_not_injected(repo: Path) -> None:
    _checkpoint(repo)
    _json(repo / f"artifacts/runtime/closeout_candidates/{SID}/002.json", {"work_summary": "Untrusted latest"})
    _rejected(_run(repo), "newer_summary_after_checkpoint")


def test_unverified_candidates_and_index_are_never_fallback_authority(repo: Path) -> None:
    _json(repo / f"artifacts/runtime/closeout_candidates/{SID}/001.json", {"work_summary": "Fake valid state"})
    (repo / "artifacts/runtime/session-index.ndjson").write_text("Fake valid state", encoding="utf-8")
    result = _run(repo)
    _rejected(result, "missing_source")
    assert result["telemetry"]["files_read_count"] == 0


@pytest.mark.parametrize("bump_seconds", [1, 2], ids=["tie", "reorder"])
def test_latest_canonical_requires_agreeing_timestamps(repo: Path, bump_seconds: int) -> None:
    old = _canonical(repo, sid="zzz-old", closed_at=NOW - timedelta(minutes=20))
    latest = _canonical(repo, sid="aaa-new")
    markers = repo / "artifacts/runtime/closeout-completions"
    _replace(markers / old.name, completed_at=NOW.isoformat())
    _replace(markers / latest.name, completed_at=(NOW + timedelta(seconds=1)).isoformat())
    assert _data(_run(repo))["source_sha256"] == hashlib.sha256(latest.read_bytes()).hexdigest()
    assert load_closeout_context(repo)["session_id"] == latest.stem
    _replace(markers / old.name, completed_at=(NOW + timedelta(seconds=bump_seconds)).isoformat())
    _rejected(_run(repo), "inconsistent")
    context = load_closeout_context(repo)
    assert context["inject"] is False
    assert context["session_id"] is None
    assert context["work_summary"] is None


@pytest.mark.parametrize("legacy_position", ["older", "latest", "closed_at_tie"])
def test_only_strictly_older_legacy_completions_are_ignored(repo: Path, legacy_position: str) -> None:
    old_time = NOW - timedelta(minutes=20)
    old = _canonical(repo, sid="zzz-old", closed_at=old_time)
    latest = _canonical(repo, sid="aaa-new")
    markers = repo / "artifacts/runtime/closeout-completions"
    _replace(markers / old.name, completed_at=NOW.isoformat())
    _replace(markers / latest.name, completed_at=(NOW + timedelta(seconds=1)).isoformat())

    legacy = latest if legacy_position == "latest" else old
    completed_at = NOW + timedelta(seconds=1) if legacy == latest else NOW
    _completion_marker(repo, legacy, completed_at=completed_at.isoformat())
    if legacy_position == "closed_at_tie":
        _replace(legacy, closed_at=NOW.isoformat())

    result = _run(repo)
    context = load_closeout_context(repo)
    if legacy_position == "older":
        assert _data(result)["source_sha256"] == hashlib.sha256(latest.read_bytes()).hexdigest()
        assert context["inject"] is True
        assert context["session_id"] == latest.stem
    else:
        _rejected(result, "unverified_closeout")
        assert context["inject"] is False
        assert context["work_summary"] is None


def test_old_canonical_status_does_not_replace_latest_valid_state(repo: Path) -> None:
    old = _canonical(repo, sid="old-session")
    (repo / "artifacts/runtime/closeout-completions" / old.name).unlink()
    _replace(old, closed_at=(NOW - timedelta(minutes=20)).isoformat(), closeout_status="inconsistent")
    _canonical(repo)
    assert _data(_run(repo))["state"] == "valid"


def test_malformed_undated_closeout_prevents_trusting_an_older_record(repo: Path) -> None:
    source = _canonical(repo)
    source.with_name("unknown.json").write_text("{broken", encoding="utf-8")
    _rejected(_run(repo), "malformed_json")


def test_budget_omits_only_whole_citations_then_refuses_partial_facts(repo: Path) -> None:
    _canonical(repo, sid="2026-11-28-01")
    full = _run(repo)
    assert len(full["payload"]) <= 600
    assert _run(repo, max_chars=len(full["payload"]))["payload"] == full["payload"]
    # The hint is dropped first, then the path; the path is worth more than the hint.
    unhinted = _run(repo, max_chars=len(full["payload"]) - 1)
    assert unhinted["payload"] == full["payload"].replace("\npath_use: " + PATH_USE, "")
    assert json.loads(_data(unhinted)["verified_paths"]) == json.loads(_data(full)["verified_paths"])
    smaller = _run(repo, max_chars=len(unhinted["payload"]) - 1)
    assert "path_use" not in smaller["payload"]
    fields = _data(smaller)
    assert json.loads(fields["verified_paths"]) == []
    assert fields["active_summary"] == _data(full)["active_summary"]
    assert _run(repo, max_chars=len(smaller["payload"]))["payload"] == smaller["payload"]
    _rejected(_run(repo, max_chars=len(smaller["payload"]) - 1), "payload_budget_exceeded")


@pytest.mark.parametrize("kwargs", [{"max_chars": 0}, {"max_chars": True}, {"max_chars": "600"},
                                   {"max_age_days": -1}, {"max_age_days": True}])
def test_invalid_configuration_returns_explicit_fallback(repo: Path, kwargs: dict) -> None:
    _rejected(_run(repo, **kwargs), "invalid_configuration")


def test_metadata_candidate_count_is_bounded_without_sampling_old_state(repo: Path) -> None:
    source = _canonical(repo)
    for number in range(delivery.MAX_SOURCE_FILES):
        _json(source.with_name(f"extra-{number}.json"), {})
    result = _run(repo)
    _rejected(result, "source_budget_exceeded")
    assert result["telemetry"]["files_read_count"] == 0


@pytest.mark.parametrize("kind", ["canonical", "active"])
def test_oversized_source_is_rejected_before_reading(repo: Path, kind: str) -> None:
    kwargs = {}
    if kind == "canonical":
        path = _canonical(repo)
    else:
        kwargs["active_task"] = _base_input(repo)
        path = repo / "memory/01_active_task.md"
    path.write_bytes(b"x" * (delivery.MAX_SOURCE_BYTES + 1))
    _stamp(path)
    result = _run(repo, **kwargs)
    _rejected(result, "invalid_source")
    assert result["telemetry"]["files_read_count"] == 0


def test_unreadable_canonical_returns_empty_payload(repo: Path, monkeypatch) -> None:
    source = _canonical(repo)
    original = io.open

    def deny(path, *args, **kwargs):
        if Path(path) == source:
            raise PermissionError("fixture read denied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(io, "open", deny)
    _rejected(_run(repo), "verification_failed")


@pytest.mark.parametrize("kind,read_limit", [("canonical", 4), ("active", 2), ("checkpoint", 12)])
def test_self_cost_counts_delegated_reads_and_never_scans_history(repo: Path, monkeypatch, kind: str, read_limit: int) -> None:
    kwargs = {}
    if kind == "canonical":
        _canonical(repo)
    elif kind == "checkpoint":
        _checkpoint(repo)
    else:
        kwargs["active_task"] = _base_input(repo)
    (repo / "memory").mkdir(exist_ok=True)
    # Present, readable decoys make accidental full-history reads observable.
    for day in range(1, 29):
        (repo / f"memory/2026-11-{day:02d}.md").write_text("DO NOT inject history", encoding="utf-8")
    original_io, original_builtin = io.open, builtins.open
    reads = []

    def observe(opener, path, mode="r", *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and "r" in mode and Path(path).is_relative_to(repo):
            reads.append(Path(path).relative_to(repo).as_posix())
        return opener(path, mode, *args, **kwargs)

    monkeypatch.setattr(io, "open", lambda path, mode="r", *a, **kw: observe(original_io, path, mode, *a, **kw))
    monkeypatch.setattr(builtins, "open", lambda path, mode="r", *a, **kw: observe(original_builtin, path, mode, *a, **kw))
    result = _run(repo, **kwargs)
    assert result["inject"] is True
    assert result["telemetry"]["files_read_count"] == len(reads) <= read_limit
    assert not any(path.startswith("memory/2026-") for path in reads)
    assert 0 <= result["telemetry"]["elapsed_ms"] < 5000


def test_elapsed_telemetry_uses_monotonic_clock(repo: Path, monkeypatch) -> None:
    ticks = iter([100.0, 100.002])
    monkeypatch.setattr(delivery, "perf_counter", lambda: next(ticks))
    result = _run(repo)
    _rejected(result, "missing_source")
    assert result["telemetry"]["elapsed_ms"] == 2.0


def test_delivery_fallback_cannot_relax_real_session_start_controlled_refusal(repo: Path) -> None:
    def start(sid: str) -> dict:
        return build_session_start_context(
            project_root=repo, plan_path=repo / "PLAN.md", rules="common", risk="medium",
            oversight="review-required", memory_mode="candidate", task_text="T0 gate isolation", session_id=sid,
        )

    before = start("before-fallback")
    fallback = _run(repo)
    _rejected(fallback, "missing_source")
    assert delivery.format_platform_envelope(fallback, "codex") == {}
    after = start("after-fallback")
    for result in (before, after):
        assert result["ok"] is False
        assert result["status"] == "blocked" and result["mode"] == "controlled_refusal"
        assert result["reason"] == "version_compatibility_unsupported"
        assert result["pre_task_check"]["ok"] is False
        assert result["version_compatibility"]["advisory_only"] is False
