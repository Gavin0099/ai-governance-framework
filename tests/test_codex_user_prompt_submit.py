"""I334-2a stage A: §4B / §4B-1 report-only adapter acceptance tests."""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from governance_tools import task_level_detector as classifier
from runtime_hooks.adapters.codex import user_prompt_submit as adapter


PROMPT = "I334_DISTINCTIVE_PROMPT_873af92: adjust the button spacing — 中文 🐢"
KNOWN_RECORD_NAME = hashlib.sha256(b"known-session").hexdigest()[:32] + ".jsonl"
ERROR_CODES = {
    "invalid_json", "invalid_encoding", "wrong_event", "missing_prompt", "non_string_prompt",
    "invalid_prompt_encoding", "invalid_session_id", "invalid_turn_id",
    "classifier_error", "upgrade_error",
    "invalid_level_return", "invalid_upgrade_load", "write_error", "bootstrap_error",
}


def event(prompt=PROMPT, session_id="known-session"):
    return {
        "hook_event_name": "UserPromptSubmit", "session_id": session_id,
        "turn_id": "turn-1", "prompt": prompt,
    }


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "consumer's space path"
    root.mkdir()
    return root


@pytest.fixture
def submit(project, monkeypatch, capsys):
    def invoke(payload=None, *, raw=None):
        monkeypatch.setattr(sys, "argv", [
            "user_prompt_submit.py", "--project-root", str(project),
        ])
        data = json.dumps(payload) if raw is None else raw
        if isinstance(data, str):
            data = data.encode("utf-8")
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))
        assert adapter.main() == 0
        captured = capsys.readouterr()
        assert captured.out == ""
        assert PROMPT not in captured.err
        assert "I334_DISTINCTIVE_PROMPT_873af92" not in captured.err
        return captured
    return invoke


def identifier_digest(value):
    """The spec's hash oracle, independent of adapter validation."""
    if not isinstance(value, str):
        return None
    try:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()
    except UnicodeError:
        return None


def read_only_record(
    tmp_path, project, filename=KNOWN_RECORD_NAME, *, prompt=PROMPT,
    identifiers=("known-session", "turn-1"),
    levels=("L0", "L0"), loads=(), errors=(),
):
    """Check decoded fields and actual directory names, not just schema keys.

    Every free-text-capable field has an explicit expected value. Adding a
    field is not the confidentiality oracle: leaks through existing fields
    must fail these checks even when the set of keys is unchanged.
    """
    directory = project / "artifacts/runtime/level-floor"
    path = directory / filename
    assert path.resolve().is_relative_to(directory.resolve())
    expected = {project, project / "artifacts", project / "artifacts/runtime", directory, path}
    assert set(tmp_path.rglob("*")) == expected
    assert [entry.name for entry in directory.iterdir()] == [filename]
    assert filename == "invalid-session.jsonl" or re.fullmatch(r"[0-9a-f]{32}\.jsonl", filename)
    raw = path.read_bytes()
    assert PROMPT.encode("utf-8") not in raw
    assert b"I334_DISTINCTIVE_PROMPT_873af92" not in raw
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    # These fields were renamed/removed; their absence checks that migration,
    # while the explicit value checks below enforce confidentiality.
    assert "signals" not in record
    assert "error" not in record
    assert "elapsed_ms" not in record
    assert record["schema_version"] == "1.0"
    assert "session_id" not in record
    assert "turn_id" not in record
    assert record["session_id_sha256"] == identifier_digest(identifiers[0])
    assert record["turn_id_sha256"] == identifier_digest(identifiers[1])
    assert record["prompt_sha256"] == identifier_digest(prompt)
    assert record["prompt_len"] == (len(prompt) if prompt is not None else None)
    assert record["detector_level"] == levels[0]
    assert record["provisional_level"] == levels[1]
    assert record["provisional_level_basis"] == "text_heuristic_report_only"
    assert record["upgrade_additional_loads"] == list(loads)
    assert all(item in {"governance/ARCHITECTURE.md", "domain_summary"}
               for item in record["upgrade_additional_loads"])
    assert record["error_codes"] == list(errors)
    assert all(type(code) is str and code in ERROR_CODES for code in record["error_codes"])
    assert datetime.fromisoformat(record["recorded_at"]).utcoffset() == timedelta(0)
    assert record["framework_commit"] is None or re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", record["framework_commit"],
    )
    assert isinstance(record["handler_elapsed_ms"], float)
    assert record["handler_elapsed_ms"] >= 0
    return record


@pytest.mark.parametrize("prompt, levels, loads", [
    (PROMPT, ("L0", "L0"), []),
    ("", ("UNKNOWN", "UNKNOWN"), []),
    ("  ", ("UNKNOWN", "UNKNOWN"), []),
    ("Change the schema", ("L1", "L1"), []),
    ("A breaking change", ("L2", "L2"), []),
    ("Fix typo in the kdc label", ("L0", "L1"), ["domain_summary"]),
])
def test_valid_prompt_records_fixed_levels_and_upgrade_load_examples(
    tmp_path, project, submit, prompt, levels, loads,
):
    """Spec examples: loads are L0 resource requests, never detector reasons."""
    assert submit(event(prompt)).err == ""
    read_only_record(tmp_path, project, prompt=prompt, levels=levels, loads=loads)
    if prompt:
        path = project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME
        assert prompt.encode("utf-8") not in path.read_bytes()


def test_classifier_receives_no_explicit_level_and_medium_risk(
    tmp_path, project, submit, monkeypatch,
):
    calls = []

    def detect(prompt):
        calls.append(("detect", prompt))
        return "L0"

    def upgrade(level, prompt, *, risk_level):
        calls.append(("upgrade", level, prompt, risk_level))
        return "L1", ["domain_summary"]

    monkeypatch.setattr(classifier, "detect_task_level", detect)
    monkeypatch.setattr(classifier, "apply_upgrade_triggers", upgrade)
    submit(event())
    assert calls == [("detect", PROMPT), ("upgrade", "L0", PROMPT, "medium")]
    read_only_record(tmp_path, project, levels=("L0", "L1"), loads=["domain_summary"])


@pytest.mark.parametrize("prompt_fields", [{}, {"prompt": []}, {"prompt": ""}, {"prompt": " \n"}])
def test_context_evidence_is_unknown_without_task_text(project, submit, prompt_fields):
    payload = event()
    del payload["prompt"]
    submit({**payload, **prompt_fields})
    record = json.loads((project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME).read_bytes())
    evidence = record["context_evidence"]
    assert evidence["level"] == evidence["selected"] == evidence["would_add"] == "UNKNOWN"
    assert evidence["unavailable_reason"] == "missing_task_text"


def test_context_evidence_survives_detector_failure(project, submit, monkeypatch):
    def fail(_):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(classifier, "detect_task_level", fail)
    assert submit(event()).err == ""
    record = json.loads((project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME).read_bytes())
    evidence = record["context_evidence"]
    assert evidence["level"] == evidence["selected"] == "UNKNOWN"
    assert evidence["unavailable_reason"] == "classification_unavailable"
    assert record["error_codes"] == ["classifier_error"]
    assert "private diagnostic" not in json.dumps(record)


def test_context_evidence_compares_full_l2_files_with_native_entry(project, submit, monkeypatch):
    from runtime_hooks.core import context_selection

    monkeypatch.delenv("AI_GOVERNANCE_CONTRACT", raising=False)
    (project / "governance").mkdir()
    authority = "---\ndefault_load: always\n---\nCore rules\n"
    (project / "governance/AGENT.md").write_text(authority, encoding="utf-8")
    entry = "Native instructions 🐢"
    (project / "AGENTS.md").write_text(entry, encoding="utf-8")
    contract = ("documents:\n  - preconditions.md\n  - AGENTS.md\n"
                "ai_behavior_override:\n  - override.md\n"
                "preconditions_missing_spec:\n  - admission checks\n")
    (project / "contract.yaml").write_text(contract, encoding="utf-8")
    (project / "preconditions.md").write_text("乾淨測試樣本", encoding="utf-8")
    (project / "override.md").write_text("Require reviewer action", encoding="utf-8")
    summary_file = project / "summary.md"
    summary_file.write_text("Short summary", encoding="utf-8")
    monkeypatch.setattr(context_selection, "load_domain_summary", lambda _: {
        "source": str(summary_file), "content": "Short summary",
    })

    submit(event("Change the work items"))
    submit(event("Change the login token signature validation logic"))
    submit(event("Fix typo in the kdc label"))
    path = project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME
    l1, l2, domain_upgrade = [json.loads(line)["context_evidence"] for line in path.read_bytes().splitlines()]
    assert l1["level"] == "L1"
    assert l1["selected"] == ["contract.yaml", "governance/AGENT.md", "summary.md"]
    assert l1["would_skip"] == ["AGENTS.md"] and l1["would_skip_chars"] == len(entry)
    assert l2["level"] == "L2" and l2["upgraded"] is True
    assert l2["upgrade_reasons"] == ["l2_risk_floor"]
    assert l2["selected"] == ["AGENTS.md", "contract.yaml", "governance/AGENT.md", "override.md", "preconditions.md"]
    assert l2["rendered"] == ["AGENTS.md"] and l2["would_skip"] == []
    assert l2["would_add"] == ["contract.yaml", "governance/AGENT.md", "override.md", "preconditions.md"]
    expected_added = len(contract + authority + "Require reviewer action" + "乾淨測試樣本")
    assert l2["would_add_chars"] == expected_added
    assert l2["selected_chars"] == expected_added + len(entry)
    assert domain_upgrade["level"] == "L1" and domain_upgrade["upgraded"] is True


def test_context_evidence_applies_risk_floor_and_disables_summary(project, submit, monkeypatch, tmp_path):
    from governance_tools import framework_versioning
    from governance_tools.framework_risk_signal import write_risk_signal
    from runtime_hooks.core import context_selection

    monkeypatch.delenv("AI_GOVERNANCE_CONTRACT", raising=False)
    framework = tmp_path / "framework"
    write_risk_signal(framework, ["summary_first_gate"], "critical", "test")
    monkeypatch.setattr(framework_versioning, "repo_root_from_tooling", lambda: framework)
    (project / "governance").mkdir()
    (project / "governance/AGENT.md").write_text("---\ndefault_load: on-demand\n---\nRules", encoding="utf-8")
    (project / "contract.yaml").write_text("documents:\n  - full.md\n", encoding="utf-8")
    (project / "full.md").write_text("Full document", encoding="utf-8")
    summary = project / "summary.md"
    summary.write_text("Summary", encoding="utf-8")
    monkeypatch.setattr(context_selection, "load_domain_summary", lambda _: {
        "source": str(summary), "content": "Summary",
    })

    assert submit(event("Fix typo")).err == ""
    evidence = json.loads((project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME).read_bytes())["context_evidence"]
    assert evidence["level"] == "L1" and evidence["upgraded"] is True
    assert evidence["upgrade_reasons"] == ["risk_signal:min_task_level=L1"]
    assert "governance/AGENT.md" in evidence["selected"]
    assert "full.md" in evidence["selected"] and "summary.md" not in evidence["selected"]


def test_context_evidence_signal_read_failure_is_unknown_and_hook_succeeds(project, submit, monkeypatch):
    from governance_tools import framework_risk_signal

    def fail(_):
        raise OSError("private signal error")

    monkeypatch.setattr(framework_risk_signal, "read_risk_signal", fail)
    assert submit(event()).err == ""
    record = json.loads((project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME).read_bytes())
    evidence = record["context_evidence"]
    assert evidence["level"] == evidence["selected"] == evidence["upgraded"] == "UNKNOWN"
    assert evidence["unavailable_reason"] == "risk_signal_unavailable"
    assert "private signal error" not in json.dumps(record)


def test_context_evidence_upgrade_without_loads_has_reason(project, submit, monkeypatch):
    from governance_tools import framework_risk_signal

    monkeypatch.setattr(framework_risk_signal, "read_risk_signal", lambda _: None)
    monkeypatch.setattr(classifier, "detect_task_level", lambda _: "L0")
    monkeypatch.setattr(classifier, "apply_upgrade_triggers", lambda *args, **kwargs: ("L1", []))
    (project / "governance").mkdir()
    (project / "governance/AGENT.md").write_text("---\ndefault_load: always\n---\nRules", encoding="utf-8")
    assert submit(event()).err == ""
    evidence = json.loads((project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME).read_bytes())["context_evidence"]
    assert evidence["level"] == "L1" and evidence["upgraded"] is True
    assert evidence["upgrade_reasons"] == ["upgrade_trigger_without_additional_loads"]


def test_context_evidence_is_unknown_on_missing_l2_document(project, submit, monkeypatch):
    monkeypatch.delenv("AI_GOVERNANCE_CONTRACT", raising=False)
    (project / "contract.yaml").write_text("documents:\n  - missing.md\n", encoding="utf-8")
    submit(event("A breaking change"))
    record = json.loads((project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME).read_bytes())
    assert record["context_evidence"]["level"] == record["context_evidence"]["selected"] == "UNKNOWN"
    assert record["context_evidence"]["unavailable_reason"] == "selection_unavailable"


def test_classifier_output_and_untrusted_metadata_cannot_leak_prompt(
    tmp_path, project, submit, monkeypatch,
):
    def detect(prompt):
        print(prompt)
        print(prompt, file=sys.stderr)
        return "L0"

    monkeypatch.setattr(classifier, "detect_task_level", detect)
    monkeypatch.setattr(classifier, "apply_upgrade_triggers", lambda *args, **kwargs: ("L0", [PROMPT]))
    assert submit({**event(), "turn_id": PROMPT}).err == ""
    read_only_record(
        tmp_path, project, identifiers=("known-session", PROMPT),
        errors=["invalid_upgrade_load"],
    )


@pytest.mark.parametrize("prompt_fields", [{}, {"prompt": None}, {"prompt": 123},
                                             {"prompt": []}, {"prompt": {}}, {"prompt": False}])
def test_missing_or_non_string_prompt_is_unknown(tmp_path, project, submit, monkeypatch, prompt_fields):
    def unexpected_detector(*args, **kwargs):
        pytest.fail("non-string prompts must not reach the detector")

    monkeypatch.setattr(classifier, "detect_task_level", unexpected_detector)
    payload = event()
    payload.pop("prompt")
    payload.update(prompt_fields)
    assert submit(payload).err == ""
    read_only_record(
        tmp_path, project, prompt=None, levels=("UNKNOWN", "UNKNOWN"),
        errors=["non_string_prompt" if "prompt" in prompt_fields else "missing_prompt"],
    )


def test_non_utf8_prompt_records_only_length_and_fixed_error(tmp_path, project, submit, monkeypatch):
    def unexpected_detector(*args, **kwargs):
        pytest.fail("non-UTF-8 prompts must not reach the detector")

    monkeypatch.setattr(classifier, "detect_task_level", unexpected_detector)
    assert submit(event("\ud800")).err == ""
    read_only_record(
        tmp_path, project, prompt="\ud800", levels=("UNKNOWN", "UNKNOWN"),
        errors=["invalid_prompt_encoding"],
    )


@pytest.mark.parametrize("raw", ["", "not-json " + PROMPT, '{"prompt": "' + PROMPT])
def test_non_json_stdin_records_error_without_leaking_prompt(tmp_path, project, submit, raw):
    assert submit(raw=raw).err == ""
    read_only_record(
        tmp_path, project, "invalid-session.jsonl", prompt=None,
        identifiers=(None, None), levels=("UNKNOWN", "UNKNOWN"),
        errors=["invalid_json", "wrong_event", "invalid_session_id", "invalid_turn_id", "missing_prompt"],
    )


@pytest.mark.parametrize("raw", [b"\xff", b"\xed\xa0\x80", b'{"prompt": "\xff"}'])
def test_invalid_utf8_stdin_records_fixed_encoding_error_and_exits_zero(
    tmp_path, project, submit, monkeypatch, raw,
):
    def unexpected_detector(*args, **kwargs):
        pytest.fail("invalid UTF-8 must not reach the detector")

    monkeypatch.setattr(classifier, "detect_task_level", unexpected_detector)
    assert submit(raw=raw).err == ""
    read_only_record(
        tmp_path, project, "invalid-session.jsonl", prompt=None,
        identifiers=(None, None), levels=("UNKNOWN", "UNKNOWN"),
        errors=["invalid_encoding", "wrong_event", "invalid_session_id", "invalid_turn_id", "missing_prompt"],
    )


@pytest.mark.parametrize("payload", [None, [], 42, PROMPT, {**event(), "hook_event_name": "Stop"},
                                     {key: value for key, value in event().items() if key != "hook_event_name"}])
def test_invalid_payload_or_event_records_error(tmp_path, project, submit, payload, monkeypatch):
    def unexpected_detector(*args, **kwargs):
        pytest.fail("invalid hook events must not reach the detector")

    monkeypatch.setattr(classifier, "detect_task_level", unexpected_detector)
    assert submit(payload).err == ""
    if isinstance(payload, dict):
        read_only_record(tmp_path, project, levels=("UNKNOWN", "UNKNOWN"), errors=["wrong_event"])
    else:
        read_only_record(
            tmp_path, project, "invalid-session.jsonl", prompt=None,
            identifiers=(None, None), levels=("UNKNOWN", "UNKNOWN"),
            errors=["wrong_event", "invalid_session_id", "invalid_turn_id", "missing_prompt"],
        )


@pytest.mark.parametrize("function", ["detect_task_level", "apply_upgrade_triggers"])
@pytest.mark.parametrize("prompt, leaked_text", [
    (PROMPT, PROMPT), (PROMPT, PROMPT[:3]), (PROMPT, PROMPT[5:9]),
    (PROMPT, PROMPT[5:12]), (PROMPT, PROMPT.casefold()),
    ("SensitiveCanary", "ＳｅｎｓｉｔｉｖｅＣａｎａｒｙ"),
    ("ABCD\nEFGH\nIJKL", repr("ABCD\nEFGH\nIJKL")),
])
@pytest.mark.parametrize("exception_type", [RuntimeError, SystemExit])
def test_classifier_exception_redacts_prompt_and_fragments(
    tmp_path, project, submit, monkeypatch, function, prompt, leaked_text, exception_type,
):
    def fail(*args, **kwargs):
        raise exception_type("classification failed for " + leaked_text)

    monkeypatch.setattr(classifier, function, fail)
    if function == "apply_upgrade_triggers":
        monkeypatch.setattr(classifier, "detect_task_level", lambda prompt: "L0")
    assert submit(event(prompt)).err == ""
    record = read_only_record(
        tmp_path, project, prompt=prompt,
        levels=("UNKNOWN", "UNKNOWN") if function == "detect_task_level" else ("L0", "UNKNOWN"),
        errors=["classifier_error" if function == "detect_task_level" else "upgrade_error"],
    )
    assert leaked_text not in json.dumps(record)


def test_classifier_exception_discards_even_safe_messages(
    tmp_path, project, submit, monkeypatch,
):
    def fail(prompt):
        raise RuntimeError("classification\nfailed\tplease retry")

    monkeypatch.setattr(classifier, "detect_task_level", fail)
    assert submit(event()).err == ""
    read_only_record(tmp_path, project, levels=("UNKNOWN", "UNKNOWN"), errors=["classifier_error"])


@pytest.mark.parametrize("session_fields", [
    {"session_id": "\ud800"}, {"session_id": "\udfff"}, {"session_id": None},
    {"session_id": 12}, {"session_id": False}, {"session_id": []}, {"session_id": {}}, {},
])
def test_invalid_session_id_stays_inside_level_floor(tmp_path, project, submit, session_fields):
    payload = event()
    payload.pop("session_id")
    payload.update(session_fields)
    assert submit(payload).err == ""
    session_id = session_fields.get("session_id")
    digest = identifier_digest(session_id)
    filename = digest[:32] + ".jsonl" if digest is not None else "invalid-session.jsonl"
    read_only_record(
        tmp_path, project, filename, identifiers=(session_id, "turn-1"),
        errors=["invalid_session_id"],
    )


@pytest.mark.parametrize("session_id", [
    "z", "A_9.valid-session", "x" * 128, "..", "a..b", "../x", "a/b", "a\\b",
    "", "x" * 129, "a b", "中文 🐢", "a\x00b", "a\nb",
])
def test_utf8_session_identifiers_use_digest_filenames_without_validation_errors(
    tmp_path, project, submit, session_id,
):
    assert submit(event(session_id=session_id)).err == ""
    read_only_record(
        tmp_path, project, identifier_digest(session_id)[:32] + ".jsonl",
        identifiers=(session_id, "turn-1"),
    )


@pytest.mark.parametrize("identifier_field", ["session_id", "turn_id"])
@pytest.mark.parametrize("prompt, identifier, injected_load", [
    ("PIN", "id-PIN-123", None),
    ("SensitiveCanary123", "xxCanyy", None),
    ("SecretPIN", "Sec-ret-PIN", "sec_ret_pin"),
])
def test_round2_counterexamples_store_only_identifier_digests_and_allowlisted_loads(
    tmp_path, project, submit, monkeypatch, identifier_field, prompt, identifier, injected_load,
):
    payload = {**event(prompt), identifier_field: identifier}
    loads = ["domain_summary"] + ([injected_load] if injected_load is not None else [])
    monkeypatch.setattr(classifier, "detect_task_level", lambda prompt: "L0")
    monkeypatch.setattr(classifier, "apply_upgrade_triggers", lambda *args, **kwargs: ("L1", loads))
    assert submit(payload).err == ""
    filename = identifier_digest(payload["session_id"])[:32] + ".jsonl"
    record = read_only_record(
        tmp_path, project, filename, prompt=prompt,
        identifiers=(payload["session_id"], payload["turn_id"]),
        levels=("L0", "L1"), loads=["domain_summary"],
        errors=["invalid_upgrade_load"] if injected_load is not None else [],
    )
    directory = project / "artifacts/runtime/level-floor"
    raw = (directory / filename).read_bytes()
    decoded = json.dumps(record, ensure_ascii=False)
    for raw_identifier in (payload["session_id"], payload["turn_id"]):
        assert raw_identifier.encode("utf-8") not in raw
        assert raw_identifier not in decoded
        assert all(raw_identifier not in entry.name for entry in directory.iterdir())
    if injected_load is not None:
        assert injected_load.encode("utf-8") not in raw
        assert injected_load not in decoded
        assert all(injected_load not in entry.name for entry in directory.iterdir())


@pytest.mark.parametrize("identifier", [
    PROMPT, "ABCD\nEFGH\nIJKL", repr("ABCD\nEFGH\nIJKL"),
])
def test_non_ascii_multiline_and_escaped_identifiers_preserve_only_exact_digests(
    tmp_path, project, submit, identifier,
):
    assert submit({**event(session_id=identifier), "turn_id": identifier}).err == ""
    record = read_only_record(
        tmp_path, project, identifier_digest(identifier)[:32] + ".jsonl",
        identifiers=(identifier, identifier),
    )
    assert record["session_id_sha256"] == record["turn_id_sha256"]
    assert identifier not in json.dumps(record, ensure_ascii=False)


@pytest.mark.parametrize("session_id", ["NUL", "CON", "COM1", "NUL.note", "con", "com1.notes"])
def test_windows_device_identifiers_persist_only_as_digest_named_regular_files(
    tmp_path, project, submit, session_id,
):
    assert submit(event(session_id=session_id)).err == ""
    filename = identifier_digest(session_id)[:32] + ".jsonl"
    read_only_record(
        tmp_path, project, filename, identifiers=(session_id, "turn-1"),
    )
    directory = project / "artifacts/runtime/level-floor"
    assert (directory / filename).is_file()
    assert all(entry.name.split(".")[0].upper() not in {"NUL", "CON", "COM1"}
               for entry in directory.iterdir())


@pytest.mark.parametrize("turn_id", [None, 12, False, [], {}, "\ud800", "\udfff"])
def test_invalid_turn_identifier_has_null_digest_and_fixed_error(
    tmp_path, project, submit, turn_id,
):
    assert submit({**event(), "turn_id": turn_id}).err == ""
    read_only_record(
        tmp_path, project, identifiers=("known-session", turn_id),
        errors=["invalid_turn_id"],
    )


@pytest.mark.parametrize("turn_id", ["", "x" * 129, "a b", "../x", "a/b", "a\\b", "中文 🐢"])
def test_utf8_turn_identifiers_have_full_digests_without_validation_errors(
    tmp_path, project, submit, turn_id,
):
    assert submit({**event(), "turn_id": turn_id}).err == ""
    read_only_record(tmp_path, project, identifiers=("known-session", turn_id))


def test_json_decoder_prompt_bearing_diagnostics_are_fixed_codes(
    tmp_path, project, submit, monkeypatch,
):
    prompt = "ABCD\nEFGH\nIJKL"

    def fail(text):
        raise json.JSONDecodeError("bad prompt: " + repr(prompt), prompt, 0)

    with monkeypatch.context() as decoder_patch:
        decoder_patch.setattr(adapter.json, "loads", fail)
        assert submit(raw=prompt).err == ""
    read_only_record(
        tmp_path, project, "invalid-session.jsonl", prompt=None,
        identifiers=(None, None), levels=("UNKNOWN", "UNKNOWN"),
        errors=["invalid_json", "wrong_event", "invalid_session_id", "invalid_turn_id", "missing_prompt"],
    )


@pytest.mark.parametrize("function", ["detect_task_level", "apply_upgrade_triggers"])
@pytest.mark.parametrize("value", [PROMPT, "l0", "UNKNOWN", "L3", None, 1, [], {}])
def test_invalid_level_returns_cannot_leak_through_either_existing_level_field(
    tmp_path, project, submit, monkeypatch, function, value,
):
    if function == "detect_task_level":
        monkeypatch.setattr(classifier, function, lambda prompt: value)

        def unexpected_upgrade(*args, **kwargs):
            pytest.fail("invalid detector levels must not reach upgrade")

        monkeypatch.setattr(classifier, "apply_upgrade_triggers", unexpected_upgrade)
        levels = ("UNKNOWN", "UNKNOWN")
    else:
        monkeypatch.setattr(classifier, "detect_task_level", lambda prompt: "L0")
        monkeypatch.setattr(classifier, function, lambda *args, **kwargs: (value, []))
        levels = ("L0", "UNKNOWN")
    assert submit(event()).err == ""
    read_only_record(tmp_path, project, levels=levels, errors=["invalid_level_return"])


@pytest.mark.parametrize("untrusted_load", [
    PROMPT, "z", "z" * 64, "a" * 65, "resource_42", "sec_ret_pin",
    "governance/architecture.md", "governance/ARCHITECTURE.md\n", "domain_summary ",
    "bad\nload", None, 1, True, {}, [],
])
def test_upgrade_loads_drop_every_value_outside_the_exact_allowlist(
    tmp_path, project, submit, monkeypatch, untrusted_load,
):
    monkeypatch.setattr(classifier, "detect_task_level", lambda prompt: "L0")
    monkeypatch.setattr(classifier, "apply_upgrade_triggers",
                        lambda *args, **kwargs: ("L1", ["domain_summary", untrusted_load]))
    assert submit(event()).err == ""
    read_only_record(
        tmp_path, project, levels=("L0", "L1"), loads=["domain_summary"],
        errors=["invalid_upgrade_load"],
    )


@pytest.mark.parametrize("loads", [PROMPT, None, {}, ("domain_summary",)])
def test_upgrade_loads_require_a_list(tmp_path, project, submit, monkeypatch, loads):
    monkeypatch.setattr(classifier, "apply_upgrade_triggers", lambda *args, **kwargs: ("L0", loads))
    assert submit(event()).err == ""
    read_only_record(tmp_path, project, errors=["invalid_upgrade_load"])


def test_upgrade_load_allowlist_matches_the_classifier_trigger_table():
    classifier_loads = {
        resource
        for trigger in classifier.get_l0_context_limits()["upgrade_triggers"]
        for resource in trigger["load_addition"]
    }
    assert adapter._ALLOWED_UPGRADE_LOADS == {"governance/ARCHITECTURE.md", "domain_summary"}
    assert adapter._ALLOWED_UPGRADE_LOADS == classifier_loads


@pytest.mark.parametrize("prompt", [PROMPT, "domain_summary", "governance/ARCHITECTURE.md"])
def test_upgrade_loads_accept_both_classifier_constants_regardless_of_prompt(
    tmp_path, project, submit, monkeypatch, prompt,
):
    loads = ["governance/ARCHITECTURE.md", "domain_summary"]
    monkeypatch.setattr(classifier, "detect_task_level", lambda prompt: "L0")
    monkeypatch.setattr(classifier, "apply_upgrade_triggers", lambda *args, **kwargs: ("L1", loads))
    assert submit(event(prompt)).err == ""
    read_only_record(tmp_path, project, prompt=prompt, levels=("L0", "L1"), loads=loads)


def test_each_turn_appends_one_record_and_measures_handler_elapsed_ms(project, submit, monkeypatch):
    ticks = iter([10.0, 10.125, 20.0, 20.25])
    monkeypatch.setattr(adapter, "perf_counter", lambda: next(ticks))
    submit(event())
    submit({**event(), "turn_id": "turn-2"})
    path = project / "artifacts/runtime/level-floor" / KNOWN_RECORD_NAME
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["turn_id_sha256"] for record in records] == [
        identifier_digest("turn-1"), identifier_digest("turn-2"),
    ]
    assert all("session_id" not in record and "turn_id" not in record for record in records)
    assert [record["handler_elapsed_ms"] for record in records] == [125.0, 250.0]


def test_handler_elapsed_ms_includes_serialization_and_open_but_excludes_final_write(
    tmp_path, project, submit, monkeypatch,
):
    ticks = [10.0]
    operations = []
    original_dumps = json.dumps
    original_open = Path.open

    def clock():
        operations.append("clock")
        return ticks[0]

    def serialize(value, *args, **kwargs):
        if isinstance(value, dict) and "handler_elapsed_ms" in value:
            operations.append("serialize")
            ticks[0] += 0.25
        return original_dumps(value, *args, **kwargs)

    class RecordStream:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            operations.append("open")
            ticks[0] += 0.125
            self.stream.__enter__()
            return self

        def write(self, text):
            operations.append("write")
            ticks[0] += 10.0
            return self.stream.write(text)

        def __exit__(self, *args):
            operations.append("close")
            ticks[0] += 10.0
            return self.stream.__exit__(*args)

    def open_record(path, *args, **kwargs):
        stream = original_open(path, *args, **kwargs)
        return RecordStream(stream) if path.suffix == ".jsonl" else stream

    monkeypatch.setattr(adapter, "perf_counter", clock)
    monkeypatch.setattr(adapter.json, "dumps", serialize)
    monkeypatch.setattr(Path, "open", open_record)
    assert submit(event()).err == ""
    assert operations == ["clock", "open", "serialize", "clock", "write", "close"]
    monkeypatch.setattr(Path, "open", original_open)
    assert read_only_record(tmp_path, project)["handler_elapsed_ms"] == 375.0


def test_write_failure_is_zero_and_emits_one_short_sanitized_line(project, submit, monkeypatch):
    original_open = Path.open

    def fail_record_write(path, *args, **kwargs):
        if path.suffix == ".jsonl":
            raise OSError("cannot write " + PROMPT)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_record_write)
    captured = submit(event())
    assert captured.err == "UserPromptSubmit: record write failed\n"
    assert not list(project.rglob("*.jsonl"))
    assert not (project / "docs").exists()


@pytest.mark.parametrize("link_kind", ["directory", "record"])
def test_resolved_symlink_escape_never_writes_outside_level_floor(
    tmp_path, project, submit, link_kind,
):
    directory = project / "artifacts/runtime/level-floor"
    outside = tmp_path / "outside"
    outside.mkdir()
    directory.parent.mkdir(parents=True)
    try:
        if link_kind == "directory":
            directory.symlink_to(outside, target_is_directory=True)
        else:
            directory.mkdir()
            (directory / KNOWN_RECORD_NAME).symlink_to(outside / "escaped.jsonl")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable on this host")
    before = set(tmp_path.rglob("*"))
    assert submit(event()).err == "UserPromptSubmit: record write failed\n"
    assert set(tmp_path.rglob("*")) == before
    assert not list(outside.iterdir())


@pytest.mark.parametrize("layout", ["detached", "loose", "packed", "worktree", "missing"])
def test_framework_commit_reads_git_files_best_effort(tmp_path, monkeypatch, layout):
    framework = tmp_path / "framework"
    framework.mkdir()
    monkeypatch.setattr(adapter, "FRAMEWORK_ROOT", framework)
    if layout == "missing":
        assert adapter._framework_commit() is None
        return
    sha = "a1" * 20
    git_dir = framework / ".git"
    if layout == "worktree":
        git_dir = tmp_path / "git-common/worktrees/fixture"
        git_dir.mkdir(parents=True)
        (framework / ".git").write_text("gitdir: ../git-common/worktrees/fixture\n", encoding="utf-8")
        (git_dir / "commondir").write_text("../..\n", encoding="utf-8")
        (tmp_path / "git-common/packed-refs").write_text(sha + " refs/heads/topic\n", encoding="utf-8")
    else:
        git_dir.mkdir()
    (git_dir / "HEAD").write_text(
        sha + "\n" if layout == "detached" else "ref: refs/heads/topic\n", encoding="utf-8",
    )
    if layout == "loose":
        ref = git_dir / "refs/heads/topic"
        ref.parent.mkdir(parents=True)
        ref.write_text(sha + "\n", encoding="utf-8")
    elif layout == "packed":
        (git_dir / "packed-refs").write_text("# pack-refs\n" + sha + " refs/heads/topic\n", encoding="utf-8")
    assert adapter._framework_commit() == sha


def test_cli_reads_stdin_with_empty_stdout_and_no_other_files(tmp_path, project):
    entry = Path(adapter.__file__).resolve()
    result = subprocess.run(
        [sys.executable, "-B", str(entry), "--project-root", str(project)],
        cwd=tmp_path, input=json.dumps(event()), text=True, encoding="utf-8",
        capture_output=True, timeout=10,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
    assert PROMPT not in result.stdout + result.stderr
    read_only_record(tmp_path, project)


@pytest.mark.parametrize("stdin_encoding", ["cp1252", "cp950"])
def test_cli_decodes_raw_utf8_bytes_independently_of_stdin_text_encoding(
    tmp_path, project, stdin_encoding,
):
    entry = Path(adapter.__file__).resolve()
    prompt = "Fix typo: 中文 🐢"
    payload = json.dumps(event(prompt), ensure_ascii=False).encode("utf-8")
    assert prompt.encode("utf-8") in payload
    result = subprocess.run(
        [sys.executable, "-B", str(entry), "--project-root", str(project)],
        cwd=tmp_path, input=payload, env={**os.environ, "PYTHONIOENCODING": stdin_encoding},
        capture_output=True, timeout=10,
    )
    assert result.returncode == 0
    assert result.stdout == b""
    assert result.stderr == b""
    read_only_record(tmp_path, project, prompt=prompt)


@pytest.mark.parametrize("failure", ["ImportError", "RuntimeError", "SystemExit"])
def test_cli_bootstrap_import_failure_exits_zero_without_stdout_and_records_fixed_error(
    tmp_path, project, failure,
):
    entry = Path(adapter.__file__).resolve()
    child = """
import builtins
import runpy
import sys

entry, project_root, failure = sys.argv[1:]
original_import = builtins.__import__

def blocked_import(name, *args, **kwargs):
    if name == "governance_tools.task_level_detector":
        print("BOOTSTRAP_PROMPT_CANARY")
        print("BOOTSTRAP_PROMPT_CANARY", file=sys.stderr)
        error = {"ImportError": ImportError, "RuntimeError": RuntimeError, "SystemExit": SystemExit}[failure]
        raise error("BOOTSTRAP_PROMPT_CANARY")
    return original_import(name, *args, **kwargs)

builtins.__import__ = blocked_import
sys.argv = [entry, "--project-root", project_root]
runpy.run_path(entry, run_name="__main__")
"""
    prompt = "BOOTSTRAP_PROMPT_CANARY"
    result = subprocess.run(
        [sys.executable, "-B", "-c", child, str(entry), str(project), failure],
        cwd=tmp_path, input=json.dumps(event(prompt)), text=True, encoding="utf-8",
        capture_output=True, timeout=10,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == "UserPromptSubmit: bootstrap failed\n"
    record = read_only_record(
        tmp_path, project, prompt=prompt, levels=("UNKNOWN", "UNKNOWN"), errors=["bootstrap_error"],
    )
    assert prompt not in json.dumps(record)


@pytest.mark.parametrize("exception_type", [RuntimeError, SystemExit])
def test_handler_setup_failure_is_guarded_and_writes_best_effort_record(
    tmp_path, project, submit, monkeypatch, exception_type,
):
    def fail():
        raise exception_type(PROMPT)

    monkeypatch.setattr(adapter, "_framework_commit", fail)
    assert submit(event()).err == "UserPromptSubmit: bootstrap failed\n"
    read_only_record(
        tmp_path, project, "invalid-session.jsonl", prompt=None,
        identifiers=(None, None), levels=("UNKNOWN", "UNKNOWN"),
        errors=["bootstrap_error"],
    )


def test_record_initialization_failure_still_exits_zero_without_free_text(
    tmp_path, project, submit, monkeypatch,
):
    def fail():
        raise RuntimeError(PROMPT)

    monkeypatch.setattr(adapter, "_empty_record", fail)
    assert submit(event()).err == "UserPromptSubmit: bootstrap failed\n"
    assert set(tmp_path.rglob("*")) == {project}


@pytest.mark.parametrize("arguments", [[], ["--help"], ["--unexpected", PROMPT]])
def test_argument_errors_also_keep_stdout_empty_and_exit_zero(
    tmp_path, project, monkeypatch, capsys, arguments,
):
    monkeypatch.setattr(sys, "argv", ["user_prompt_submit.py", *arguments])
    assert adapter.main() == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "UserPromptSubmit: invalid arguments\n"
    assert set(tmp_path.rglob("*")) == {project}
