"""Batch projection must prove the accepted correction without rewriting the failed attempt."""
import hashlib
import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from governance_tools import orchestrator_delivery as delivery, orchestrator_status as status
from tests.test_orchestrator_delivery import (  # noqa: F401  (product is a fixture)
    accept_review, advance, make_plan, native_completed, patch, product,
)


@pytest.fixture
def repaired(product, monkeypatch, request):
    root, worktree, head = product
    variant = getattr(request, "param", None)
    if variant == "alias":
        from tests import test_orchestrator_delivery as helper

        original_route = helper.route

        def route(*args, **kwargs):
            row = original_route(*args, **kwargs)
            if row["tier"] != "T0":
                row["candidates"][0]["id"] = "worker-medium"
            return row

        monkeypatch.setattr(helper, "route", route)
    packet = make_plan(product, repair=True, repair_on_test_failure=True)
    path = Path(packet["task_packet"])
    calls = []

    def propose(*, task, task_id, **_):
        correction = "verified product test failures" in task
        calls.append("correct" if correction else "implement")
        value = patch(0, 2) if correction else patch(1, 0)
        obj = native_completed(calls[-1], patch=value)
        raw = value
        if variant == "normalized" and correction:
            from governance_tools.orchestrator_native_work import _repair_patch

            raw = " " + value
            normalized, changes = _repair_patch(worktree, raw, ("counter.txt",))
            assert changes and normalized == value
            obj["repairs"] = {"raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                              "patch_sha256": hashlib.sha256(value.encode()).hexdigest(), "changes": changes}
        # Bind the synthetic transport to the original model output, before normalization.
        payload = json.dumps({"task_id": task_id, "patch": raw, "additions": [], "platform_effects": []})
        events = [{"type": "thread.started", "thread_id": calls[-1]}, {"type": "turn.started"},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": payload}},
                  {"type": "turn.completed"}]
        obj["transport"] = {"thread_started": events[0], "turn_completed": events[3],
                            "thread_started_index": 0, "turn_completed_index": 3}
        obj["audit"]["attempts"] = [{"model_verified": True, "stdout": "\n".join(map(json.dumps, events)),
            "model_evidence": {"provider": "codex", "session_id": calls[-1],
                "assistant_phases": [["final_answer", hashlib.sha256(payload.encode()).hexdigest()]]}}]
        return obj

    def approve(*, task_id, target, evidence_refs, **_):
        calls.append("rereview")
        return accept_review("independent", task_id, target, evidence_refs)

    # Only the disposable counter is integrated. No CLI or product tests are launched.
    execute = delivery._run_bounded_codex

    def recorded_oracle(cmd, *_args, **_kwargs):
        if cmd[0] != "fixture-oracle":
            return execute(cmd, *_args, **_kwargs)
        if "pytest" not in cmd:
            return CompletedProcess(cmd, 0, head + "\n", "")
        if (worktree / "counter.txt").read_bytes() == b"0\n":
            return CompletedProcess(cmd, 1, "=== short test summary info ===\n"
                                    "FAILED test_counter.py::test_counter_increases - assert 0 > 1\n"
                                    "1 failed in 0.02s\n", "")
        return CompletedProcess(cmd, 0, "1 passed in 0.02s\n", "")

    monkeypatch.setattr(delivery, "request_patch", propose)
    monkeypatch.setattr(delivery, "review_patch", approve)
    monkeypatch.setattr(delivery, "_run_bounded_codex", recorded_oracle)
    monkeypatch.setattr(delivery, "_sandbox", lambda _w, _g, cmd=None, **_: ["fixture-oracle", *(cmd or [])])
    monkeypatch.setattr(delivery, "_clear_scratch", lambda _w, _g, _p, scratch: scratch.rmdir() is None)
    paths = ("counter.txt", "extra.txt") if variant == "wider-allowlist" else ("counter.txt",)
    result = advance(product, packet, allow_repair=True, paths=paths)
    assert calls == ["implement", "correct", "rereview"]
    assert result["review"]["candidate_for_commit"]
    return root, path, packet, calls, result


def test_successful_repair_is_terminal_but_keeps_the_first_attempt(product, repaired):
    _, path, packet, calls, result = repaired
    original = {p: p.read_bytes() for p in path.parent.iterdir() if p.is_file()}
    name = result["task_id"]
    batch = status.evaluate_many([path])
    assert batch["summary"] == {"total": 1, "by_status": {"COMPLETED": 1},
                                "next": [], "terminal": [name], "errors": []}
    assert list(status.inspect_inventory({name: path})) == [(name, "COMPLETED", "")]
    assert list(status.inspect_inventory({"other": path}))[0][1] == "UNKNOWN"
    assert not batch["packets"][0]["commit_authorized"]
    assert not batch["packets"][0]["push_authorized"]
    assert [a["status"] for a in result["advance"]["attempts"]] == [
        "COMPLETED", "FAILED", "COMPLETED", "COMPLETED", "COMPLETED"]
    assert advance(product, packet, allow_repair=True) == result
    assert calls == ["implement", "correct", "rereview"]
    assert all(p.read_bytes() == raw for p, raw in original.items())


@pytest.mark.parametrize("repaired", ["wider-allowlist"], indirect=True)
def test_repaired_inventory_uses_packet_scope_with_a_wider_allowlist(repaired):
    _, path, _, _, result = repaired
    assert list(status.inspect_inventory({result["task_id"]: path})) == [(result["task_id"], "COMPLETED", "")]


@pytest.mark.parametrize("repaired", ["alias", "normalized"], indirect=True)
def test_repaired_inventory_verifies_selected_model_and_normalized_proposal(repaired):
    _, path, _, _, result = repaired
    assert list(status.inspect_inventory({result["task_id"]: path})) == [(result["task_id"], "COMPLETED", "")]


def test_mutations_cannot_clear_the_original_failure(repaired):
    root, path, _, _, result = repaired
    name = result["task_id"]
    run = path.parent / "run-state.md"
    original = run.read_bytes()
    text = original.decode()
    block = status._section_match(text, "routing observations")[1]
    raw = status._json_block_match(block)[1].rstrip("\r\n")
    ledger = json.loads(raw)["advance"]
    attempts = ledger["attempts"]
    refs = {a["stage"]: root / a["evidence_ref"] for a in attempts}

    def check(case):
        observed = list(status.inspect_inventory({name: path}))[0][1]
        assert observed in {"FAILED", "UNKNOWN", "HOLD", "RUNNING"}, (case, observed)
        assert not status.evaluate_many([path])["summary"]["next"]

    def change(case, modify):
        data = json.loads(raw)
        modify(data)
        run.write_bytes(text.replace(raw, json.dumps(data, indent=2)).encode())
        try:
            assert status._json_block(status._section(run, "routing observations")) == data
            check(case)
        finally:
            run.write_bytes(original)

    assert list(status.inspect_inventory({name: path}))[0][1] == "COMPLETED"
    for stage, receipt in refs.items():
        saved = receipt.read_bytes()
        receipt.write_bytes(saved + b" ")
        check("digest-" + stage)
        receipt.write_bytes(saved)
    def inject_parallel(data):
        item = dict(data["dispatches"][0], dispatch_id="a" * 32, thread_id="parallel")
        item.pop("ack")
        item.pop("result")
        data["dispatches"].append(item)

    changes = {
        "parallel-dispatch": inject_parallel,
        "missing-worktree": lambda d: d["advance"]["authority"].pop("worktree"),
        "wrong-worktree": lambda d: d["advance"]["authority"].update(worktree=str(root)),
        "wider-scope": lambda d: d["advance"]["authority"]["paths"].append("fixed.txt"),
        "overlapping-test": lambda d: d["advance"]["authority"]["paths"].append("test_counter.py"),
        "wrong-ack": lambda d: d["dispatches"][-1]["ack"].update(evidence_ref="other.json"),
        "wrong-controller": lambda d: d["advance"]["authority"].update(controller=str(root.parent)),
        "wrong-model": lambda d: d["advance"]["attempts"][-1].update(profile="undeclared"),
        "other-session": lambda d: d["advance"]["main"].update(thread_id="other"),
        "old-packet": lambda d: d["advance"].update(packet_sha256="0" * 64),
        "wrong-base": lambda d: d["advance"]["authority"].update(head="0" * 40),
        "wrong-scope": lambda d: d["advance"]["authority"].update(paths=["other.txt"]),
        "revoked": lambda d: d["advance"]["authority"].update(allow_repair=False),
        "replay": lambda d: d["advance"]["attempts"].append(attempts[-1]),
        "parallel": lambda d: d["advance"]["attempts"][-1].update(status="RESERVED"),
        "hold": lambda d: d["advance"]["attempts"][-1].update(status="HOLD", reason="held"),
        "cancelled": lambda d: d["advance"]["attempts"][-1].update(status="CANCELLED"),
        "failed-retest": lambda d: d["advance"]["attempts"][-2].update(status="FAILED"),
        "unknown-review": lambda d: d["advance"]["attempts"][-1].update(review_decision=None),
        "late-review": lambda d: d["advance"]["attempts"][-1].update(reserved_at=attempts[0]["reserved_at"]),
        "author-review": lambda d: d["dispatches"][-1].update(thread_id="correct"),
    }
    for case, modify in changes.items():
        change(case, modify)

    def rewrite_receipt(stage, modify):
        receipt = refs[stage]
        saved = receipt.read_bytes()
        data = json.loads(saved)
        modify(data)
        receipt.write_text(json.dumps(data), encoding="utf8")
        digest = hashlib.sha256(receipt.read_bytes()).hexdigest()
        try:
            change(stage, lambda d: next(a for a in d["advance"]["attempts"] if a["stage"] == stage)
                   .update(receipt_sha256=digest))
        finally:
            receipt.write_bytes(saved)

    rewrite_receipt("correct", lambda r: r["native"].update(patch=""))
    rewrite_receipt("correct", lambda r: r["native"].update(patch=patch(0, 3)))
    rewrite_receipt("correct", lambda r: r.update(task_id="other"))
    rewrite_receipt("correct", lambda r: r.update(base_patch_sha256="f" * 64))
    rewrite_receipt("test", lambda r: r.update(product_test_failure=None))
    rewrite_receipt("retest", lambda r: r.update(candidate_sha256="0" * 64))
    rewrite_receipt("retest", lambda r: r.update(proposal_digests=None))
    rewrite_receipt("retest", lambda r: r["proposal_digests"][0].update(patch_sha256="0" * 64))
    rewrite_receipt("retest", lambda r: r["checks"].update(status="FAILED"))
    rewrite_receipt("retest", lambda r: r["checks"]["attempts"][0].update(dispatch_uncertain=True))
    rewrite_receipt("rereview", lambda r: r["native"]["review"].update(verdict="BLOCKED"))
    rewrite_receipt("rereview", lambda r: r["native"]["review"].update(inspected_evidence_refs=["other.json"]))
    # Keep all target joins intact but replay the rejected patch as the accepted one.
    target = json.loads(refs["retest"].read_bytes())["candidate_sha256"]
    edits = {"test": "candidate_sha256", "correct": "base_patch_sha256"}
    old = {stage: refs[stage].read_bytes() for stage in edits}
    for stage, field in edits.items():
        refs[stage].write_bytes(json.dumps({**json.loads(old[stage]), field: target}).encode())

    def bind_replay(data):
        for a in data["advance"]["attempts"]:
            if a["stage"] in edits:
                a["receipt_sha256"] = hashlib.sha256(refs[a["stage"]].read_bytes()).hexdigest()

    change("reused-target", bind_replay)
    for stage, saved in old.items():
        refs[stage].write_bytes(saved)

    refs["rereview"].unlink()
    check("missing-review")
