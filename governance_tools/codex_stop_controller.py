"""Opt-in, single-controller bridge for T0 checks or frozen engineering packets.

The trusted launcher owns the inventory, fresh admission checks and private
per-invocation directory. Never take approvals from hook payloads, prompts or
packet contents. Install as the sole Stop handler for this invocation; keep
canonical closeout at the separate confirmed session-end boundary.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import stat
import subprocess
from time import monotonic, time
from pathlib import Path
from typing import Callable

from governance_tools import mission_grant, orchestrator_status as status, shared_closeout_ownership as ownership
from governance_tools.composed_hook import _git_environment
from governance_tools.orchestrator_dispatch import advance_codex, _git_root, product_continuation_context
from governance_tools.plan_current_state import O300, _publication_entry
from runtime_hooks.core._canonical_closeout import is_valid_session_id


@dataclass(frozen=True)
class ActiveCheck:
    packet: Path
    digest: str
    head: str
    admission: O300


@dataclass(frozen=True)
class VerifiedCompletion:
    """Canonical transition from a trusted launcher, never a raw hook payload.

    The launcher verifies the receipt or terminal observation against its source
    and binds it to this repo, invocation, task and approved Packet (if any).
    Use the canonical receipt or observation identity across notifications.
    """

    task_id: str
    repo: Path
    session: str
    packet_sha256: str | None
    evidence_ref: str
    previous: str
    current: str


_TASK_COMPLETE = {"COMPLETED", "REVIEW_ACCEPTED"}
_CONTINUATION_EVENTS = _TASK_COMPLETE | {"HOLD", "CI_SUCCESS", "CI_FAILURE", "CI_CANCELLED"}
_WIP_REUSED = "fresh WIP inventory required after prior dispatch admission"


def _wip_marker_exists(marker: Path) -> bool:
    try:
        marker.lstat()
    except FileNotFoundError:
        return False
    return True


@dataclass
class _WipDispatchAdmission:
    observation: O300
    marker: Path
    binding: dict
    reuse_claim: bool = False
    admitted: bool = False
    claimed: bool = False
    carrier_started: bool = False
    reason: str | None = None

    def admit(self, task, packet):
        result = self.observation.admit(task, packet)
        self.admitted = result["allowed"] is True
        return result

    def mark_carrier_started(self):
        self.carrier_started = True

    def allow_dispatch(self):
        # The carrier also calls its guard during the initial HEAD preflight.
        # Claim only after O300 admits the candidate, before its first reservation.
        if not self.admitted:
            return True
        try:
            complete_at = datetime.fromisoformat(self.observation.complete_at)
            now = datetime.fromtimestamp(time(), timezone.utc)
            if not timedelta(0) <= now - complete_at <= timedelta(minutes=5):
                raise ValueError("complete_at outside freshness window")
        except (TypeError, ValueError, OverflowError):
            self.reason = "wip_inventory.complete_at must be within the last 5 minutes at dispatch admission"
            return False
        if self.claimed:
            return True
        try:
            # Record the exact continuation before the carrier can reserve it.
            if self.reuse_claim:
                if self.marker.resolve(strict=True) != self.marker:
                    raise ValueError("WIP claim is redirected")
                with self.marker.open("r+", encoding="utf-8") as stream:
                    opened = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                            or not os.path.samestat(opened, self.marker.lstat())
                            or json.load(stream, object_pairs_hook=mission_grant._unique_json) != self.binding):
                        raise ValueError("WIP claim changed before dispatch admission")
                    os.fsync(stream.fileno())
                    if not os.path.samestat(opened, self.marker.lstat()):
                        raise ValueError("WIP claim changed during dispatch admission")
            else:
                stream = self.marker.open("x", encoding="utf-8")
                try:
                    with stream:
                        json.dump(self.binding, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                except BaseException:
                    self.marker.unlink(missing_ok=True)
                    raise
        except FileExistsError:
            self.reason = _WIP_REUSED
            return False
        except (OSError, ValueError) as error:
            self.reason = f"cannot record WIP dispatch admission: {error}"
            return False
        self.claimed = True
        return True


@dataclass(frozen=True)
class Delivery:
    """Launcher's immutable authority. Never derive this scope from a hook."""
    packet: Path
    digest: str
    head: str
    worktree: Path
    path: str
    test: str
    profile: str
    before_model: Callable[[], bool]
    admission: O300

    def ready(self, repo, task, session):
        from governance_tools import orchestrator_delivery as delivery

        if (not callable(self.before_model)
                or not self.packet.is_relative_to(repo / "memory")
                or self.packet.resolve(strict=True) != self.packet
                or self.worktree.resolve(strict=True) != self.worktree
                or self.worktree == repo or self.test.casefold() == self.path.casefold()):
            return False
        data = self.packet.read_bytes()
        if sha256(data).hexdigest() != self.digest:
            return False
        document = data.decode("utf-8")
        identity, routing = status._packet(document)
        if (identity != task or routing.get("depends_on_merged") or routing.get("depends_on_reviewed")
                or status._mission_grant_mode(document)):
            return False
        routes = delivery._validate_graph(routing, {self.path}, True)
        delivery._packet_implementation_support(document, self.packet.relative_to(repo).as_posix(), routes)
        state = delivery._read_state(self.packet.parent.joinpath(*status._relative_parts(routing["run_state"])))
        if (state["main"]["thread_id"] != session or state.get("dispatches")
                or state.get("advance") or _git_root(self.worktree) != self.worktree
                or delivery._git(self.worktree, "rev-parse", "--verify", "HEAD").strip() != self.head):
            return False
        admitted = self.admission.admit(task, self.packet)
        return admitted.get("allowed") is True and admitted.get("decision") == "finish"

    def run(self, repo, guard, *, mission_context=None, require_mission_grant=False, wip=None,
            **continuation):
        from governance_tools.orchestrator_delivery import advance_delivery

        return advance_delivery(
            self.packet, repo_root=repo, worktree=self.worktree, expected_head=self.head,
            approved_packet_sha256=self.digest, approved_paths=(self.path,),
            approved_profiles=(self.profile,), test_files=(self.test,), allow_repair=True,
            dispatch_guard=guard, before_model=self.before_model, o300=wip if wip is not None else self.admission,
            **({"mission_context": mission_context} if mission_context is not None else {}),
            **({"require_mission_grant": True} if require_mission_grant else {}),
            **continuation,
        )


def eligible(check, task, repo, session):
    path = check.packet
    if not path.is_relative_to(repo / "memory") or path.resolve(strict=True) != path:
        return False
    head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=repo,
                          env=_git_environment(), capture_output=True, text=True, timeout=10)
    if head.returncode or head.stdout.strip() != check.head:
        return False
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != check.digest:
        return False
    document = raw.decode("utf-8")
    identity, routing = status._packet(document)
    if (identity != task or routing.get("depends_on_merged") or routing.get("depends_on_reviewed")
            or status._mission_grant_mode(document)):
        return False
    route, = routing["routes"]
    if (route["tier"] != "T0" or route["operation"] != "verify_git_head"
            or route["write_paths"] or route["role"] != "tester"
            or route["provider"] != "openai" or route["depends_on"]):
        return False
    selected = status.choose_route(route)
    if selected["status"] != "SELECT" or selected["profile"]["model"] != "deterministic":
        return False
    state = path.parent.joinpath(*status._relative_parts(routing["run_state"]))
    binding = {"worktree": str(repo), "head": check.head, "profiles": ["deterministic"]}
    _, _, observed, _, _ = status._advance_state(
        state, task, routing, check.digest, status._dependencies([route]), binding, packet_path=path)
    if observed["main"]["thread_id"] != session:
        return False
    admitted = check.admission.admit(task, path)
    return admitted.get("allowed") is True and admitted.get("decision") == "finish"


@dataclass
class StopController:
    repo: Path
    session: str
    request: Path
    inventory: dict[str, ActiveCheck | Delivery | None]
    permitted: Callable[[], bool]

    limit: int = 1
    expires_at: float | None = None
    native_goal: bool | None = False
    # Fixed mode is for single-mode fixtures only. Mixed launchers supply a
    # fresh source, returning None when they cannot establish ownership.
    goal_active: Callable[[], bool | None] | None = None
    require_progress: bool = False  # enable on both ends of the private exec stream

    def next_check(self, completed=()):
        if not self.session or not self.allowed() or _git_root(self.repo) != self.repo:
            return None
        paths = {task: check.packet if check is not None else None for task, check in self.inventory.items()}
        for task, state, _ in status.inspect_inventory(paths):
            if state != "READY" or task in completed:
                continue
            try:
                check = self.inventory[task]
                if isinstance(check, Delivery):
                    if (self.require_progress and self.expires_at is not None and self.goal_active is not None
                            and check.ready(self.repo, task, self.session)):
                        return task
                elif eligible(check, task, self.repo, self.session):
                    return task
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
                continue
        return None

    def _mission_ticket(self, task, outcome, evidence_ref=None):
        transition = ["COMPLETED"] if outcome in _TASK_COMPLETE else [outcome, evidence_ref]
        key = sha256(json.dumps([self.session, task, *transition]).encode()).hexdigest()
        return self.request.with_suffix(f".completion-{key}")

    def continue_mission(self, event: VerifiedCompletion, *, mission_context, wip_marker=None,
                         product_continuation=False):
        """Consume one verified transition, with no prompt or polling.

        Keep invocation exclusion through the ticket, admission and carrier
        return. An interrupted claim can continue only if dispatch is ruled out.
        """
        no_change = {"status": "no_change", "wakeups": 0}
        hold = {"status": "HOLD", "wakeups": 0}
        if (not isinstance(event, VerifiedCompletion) or event.task_id not in self.inventory
                or event.session != self.session or not self.session or event.repo != self.repo
                or not event.evidence_ref.strip() or event.current not in _CONTINUATION_EVENTS):
            return {**hold, "reason": "completion is outside this invocation"}
        check = self.inventory[event.task_id]
        if event.packet_sha256 != (check.digest if check is not None else None):
            return {**hold, "reason": "completion differs from the approved Packet"}
        if (isinstance(check, Delivery) and event.current in _TASK_COMPLETE and not product_continuation
                and (event.previous, event.current) != ("HOLD", "REVIEW_ACCEPTED")):
            return {**hold, "reason": "Delivery completion requires an explicit product continuation grant"}
        ticket = self._mission_ticket(event.task_id, event.current, event.evidence_ref)
        same_state = event.previous == event.current
        if not same_state and not callable(mission_context):
            return {**hold, "reason": "trusted Mission Grant facts required"}
        if product_continuation and wip_marker is None:
            return {**hold, "reason": "product continuation requires a durable WIP claim"}
        try:
            if _git_root(self.repo) != self.repo:
                return {**hold, "reason": "controller repository root mismatch"}
            with ownership.execution_exclusion(self.repo) as lease:
                if not self._owns(lease):
                    return {**hold, "reason": "controller ownership or admission unavailable"}
                result_path = ticket.with_suffix(ticket.suffix + ".result")
                expected = {"task_id": event.task_id, "outcome": event.current,
                            "evidence_ref": event.evidence_ref, "packet_sha256": event.packet_sha256}
                replay = _wip_marker_exists(ticket)
                prior_claim = None
                if replay:
                    if json.loads(_launcher_file(ticket, self.repo / "memory")) != expected:
                        raise ValueError("completion ticket does not match the verified transition")
                    prior_claim = self._read_wip_claim(wip_marker)
                    if _wip_marker_exists(result_path):
                        recorded = json.loads(_launcher_file(result_path, self.repo / "memory"),
                                              object_pairs_hook=mission_grant._unique_json)
                        if recorded.get("status") not in {"carrier_returned", "STOP", "HOLD"}:
                            raise ValueError("completion result is ambiguous")
                        selected = recorded.get("continuation")
                        if selected is not None or recorded["status"] == "carrier_returned":
                            task = recorded.get("task_id") if recorded["status"] == "carrier_returned" else selected["task_id"]
                            if task == event.task_id or selected != self._continuation_binding(
                                    ticket, task, product_continuation):
                                raise ValueError("completion result does not bind the selected continuation")
                            # Legacy ActiveCheck callers can omit the marker entirely.
                            if prior_claim is None and (
                                    wip_marker is not None or isinstance(self.inventory[task], Delivery)):
                                raise ValueError("recorded continuation requires its on-disk WIP claim")
                        if prior_claim is not None:
                            self._validate_replay_claim(ticket, event.task_id, prior_claim, product_continuation)
                            if prior_claim != selected:
                                raise ValueError("WIP claim belongs to a different continuation")
                        return no_change
                elif _wip_marker_exists(result_path):
                    raise ValueError("completion result has no matching ticket")
                if not replay and wip_marker is not None and _wip_marker_exists(wip_marker):
                    return {**hold, "reason": _WIP_REUSED}
                if same_state:
                    if prior_claim is not None:
                        self._validate_replay_claim(ticket, event.task_id, prior_claim, product_continuation)
                    return no_change
                if not self.allowed():
                    return {**hold, "reason": "controller ownership or admission unavailable"}
                if not replay:
                    with ticket.open("x", encoding="utf-8") as stream:
                        json.dump(expected, stream)
                result = self._continue_ready(event.task_id, mission_context, wip_marker,
                                              ticket=ticket, replay=replay, prior_claim=prior_claim,
                                              product_continuation=product_continuation)
                if replay and result["status"] != "carrier_returned":
                    return result
                carrier = result.get("carrier", {})
                with result_path.open("x", encoding="utf-8") as stream:
                    json.dump({key: value for key, value in result.items() if key != "carrier"} |
                              {"attempts": carrier.get("advance", {}).get("attempts", [])}, stream)
                return result
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
            return {**hold, "wakeups": int(ticket.exists()), "reason": str(error)}

    def _read_wip_claim(self, marker):
        if marker is None or not _wip_marker_exists(marker):
            return None
        claim = json.loads(_launcher_file(marker, self.repo / "memory"), object_pairs_hook=mission_grant._unique_json)
        if not isinstance(claim, dict):
            raise ValueError("WIP claim does not establish a continuation binding")
        return claim

    def _continuation_binding(self, ticket, task, product_continuation=False):
        check = self.inventory.get(task)
        if check is None:
            raise ValueError("completion result does not name an approved continuation")
        binding = {"ticket": ticket.name, "task_id": task, "packet_sha256": check.digest}
        if product_continuation and isinstance(check, Delivery):
            binding["delivery"] = {"worktree": str(check.worktree), "head": check.head,
                                   "path": check.path, "test": check.test, "profile": check.profile}
        return binding

    def _validate_replay_claim(self, ticket, source_task, claim, product_continuation=False):
        task = claim.get("task_id")
        check = self.inventory.get(task)
        allowed_types = (ActiveCheck, Delivery) if product_continuation else (ActiveCheck,)
        if (task == source_task or not isinstance(check, allowed_types) or check.admission is None
                or claim != self._continuation_binding(ticket, task, product_continuation)):
            raise ValueError("WIP claim belongs to a different continuation")
        # Replay consumes the prior claim without asking O300 for a new slot.
        raw = _launcher_file(check.packet, self.repo / "memory")
        identity, routing = status._packet(raw.decode("utf-8"))
        if identity != task or sha256(raw).hexdigest() != check.digest:
            raise ValueError("WIP claim does not identify the approved Packet")
        status._dependencies(routing["routes"])
        state = status._read_run_state(check.packet, routing)
        if state["task_id"] != task or state["main"]["thread_id"] != self.session:
            raise ValueError("WIP claim does not identify a task for this session")
        if isinstance(check, Delivery):
            from governance_tools.orchestrator_delivery import _validate_graph

            _validate_graph(routing, {check.path}, True)
            return
        for route in routing["routes"]:
            if (route["tier"] != "T0" or route.get("operation") not in {"verify_git_head", "read_git_head"}
                    or route["write_paths"] or route["role"] == "reviewer" or route["provider"] != "openai"):
                continue
            selection = status.choose_route(route)
            if (selection["status"] == "SELECT" and selection["profile"]["model"] == "deterministic"
                    and selection["profile"].get("effort") is None):
                break
        else:
            raise ValueError("WIP claim does not identify an eligible ActiveCheck route")

    def _continue_ready(self, source_task, mission_context, wip_marker, *, ticket, replay=False, prior_claim=None,
                        product_continuation=False):
        excluded = {source_task, *(task for task, _, _ in self._history())}
        paths, documents, routings, holds = {}, {}, {}, {}
        for task, check in self.inventory.items():
            paths[task] = None
            if self._mission_ticket(task, "COMPLETED").exists():
                excluded.add(task)
            if check is None:
                continue
            try:
                path = check.packet
                if (not path.is_relative_to(self.repo / "memory") or path.resolve(strict=True) != path
                        or path.stat().st_nlink != 1):
                    raise ValueError("Packet is outside controller memory or is aliased")
                raw = path.read_bytes()
                if sha256(raw).hexdigest() != check.digest:
                    raise ValueError("Packet differs from approved bytes")
                document = raw.decode("utf-8")
                identity, routing = status._packet(document)
                if identity != task:
                    raise ValueError("Packet identifies another task")
                state_path = path.parent.joinpath(*status._relative_parts(routing["run_state"]))
                if (state_path == path or state_path.resolve(strict=True) != state_path
                        or state_path.stat().st_nlink != 1):
                    raise ValueError("redirected or linked Run State")
                documents[task] = document
                routings[task] = routing
                paths[task] = path
            except (OSError, ValueError, KeyError, TypeError) as error:
                holds[task] = str(error)

        inventory = list(status.inspect_inventory(paths))
        if prior_claim is not None:
            self._validate_replay_claim(ticket, source_task, prior_claim, product_continuation)

        def reviewed_dependencies(parents):
            for parent in parents:
                if paths.get(parent) is None or not isinstance(self.inventory[parent], Delivery):
                    return False
                _read_product_review(self, parent, verify_snapshot=True)
            return True
        if replay:
            # A carrier always reserves in Run State before dispatch. Check all
            # possible successors before considering a READY packet on replay.
            successors = [(task, check) for task, check in self.inventory.items()
                          if task not in excluded and check is not None]
            if prior_claim is not None and prior_claim["task_id"] not in {task for task, _ in successors}:
                raise ValueError("WIP claim belongs to a different continuation")
            completed_delivery = False
            for task, check in successors:
                if task in holds:
                    raise ValueError("cannot prove successor dispatch state: " + holds[task])
                state = status._read_run_state(check.packet, routings[task])
                if state["main"]["thread_id"] != self.session:
                    raise ValueError("cannot prove successor dispatch state for another session")
                dispatches = state["dispatches"]
                ledger = state.get("advance")
                if not isinstance(dispatches, list) or ("advance" in state and (
                        not isinstance(ledger, dict) or ledger.get("packet_sha256") != check.digest
                        or not isinstance(ledger.get("attempts"), list))):
                    raise ValueError("successor Run State does not establish its dispatch history")
                attempts = [] if ledger is None else ledger["attempts"]
                receipts = {entry.name for entry in check.packet.parent.iterdir() if entry.match("dispatch-*.json")}
                if dispatches or attempts or receipts:
                    recorded = {f"dispatch-{row['attempt_id']}.json" for row in attempts}
                    if (product_continuation and isinstance(check, Delivery) and receipts == recorded
                            and prior_claim == self._continuation_binding(ticket, task, product_continuation)):
                        _read_product_review(self, task)
                        completed_delivery = True
                        continue
                    if (isinstance(check, ActiveCheck) and receipts == recorded and len(successors) == 1
                            and (wip_marker is None or prior_claim == self._continuation_binding(ticket, task))
                            and _read_completed_check(self, task)):
                        return {"status": "no_change", "wakeups": 0}
                    raise ValueError("successor already has dispatch evidence requiring reconciliation")
            if completed_delivery:
                return {"status": "no_change", "wakeups": 0}
        for task, phase, reason in inventory:
            if task in excluded:
                continue
            if phase != "READY":
                if product_continuation and phase == "HOLD":
                    holds[task] = reason or "task has unresolved HOLDs"
                continue
            check = self.inventory[task]
            claim = self._continuation_binding(ticket, task, product_continuation)
            if prior_claim is not None and prior_claim != claim:
                holds[task] = "WIP claim belongs to a different continuation"
                continue
            document = documents[task]
            decided = monotonic()
            wip = None
            product = product_continuation and isinstance(check, Delivery)
            parents = routings[task].get("depends_on_reviewed", ())

            def guard():
                if product and not reviewed_dependencies(parents):
                    return False
                mode = status._mission_grant_mode(document)
                return (mode is not None and mode[0] == "enabled" and self.allowed()
                        and (wip is None or product or wip.allow_dispatch()))

            if not guard() or check.admission is None:
                holds[task] = "live Mission Grant and WIP admission required"
                continue
            if isinstance(check, Delivery) and not callable(check.before_model):
                holds[task] = "delivery requires a per-launch model budget check"
                continue
            try:
                state = status._read_run_state(check.packet, routings[task])
                if state["main"]["thread_id"] != self.session:
                    raise ValueError("Run State belongs to a different controller session")
                if product:
                    from governance_tools.review_evidence import recovery_hold

                    reason = recovery_hold(state)
                    if reason or state.get("dispatches") or state.get("advance", {}).get("attempts"):
                        raise ValueError(reason or "Delivery has prior dispatch evidence")
                if status.reconcile_report(check.packet)["reserved_count"]:
                    raise ValueError("existing reservation requires reconciliation")
            except (OSError, ValueError, KeyError, TypeError) as error:
                holds[task] = str(error)
                continue
            decision_to_dispatch_ms = (monotonic() - decided) * 1000
            if isinstance(check, Delivery):
                continuation = {}
                context = mission_context
                if product:
                    wip = _WipDispatchAdmission(check.admission, wip_marker, claim, reuse_claim=prior_claim is not None)
                    context = product_continuation_context(self.repo, mission_context)
                    continuation = {"wip": wip, "reviewed_dependencies": reviewed_dependencies,
                                    "before_reserve": wip.allow_dispatch,
                                    "on_carrier_started": wip.mark_carrier_started}
                try:
                    result = check.run(self.repo, guard, mission_context=context, require_mission_grant=True,
                                       **continuation)
                except Exception as error:
                    if not product or wip.carrier_started:
                        raise
                    reason = str(error) or type(error).__name__
                    result = {"status": "HOLD", "reason": reason, "launch_hold": reason, "carrier_started": False}
                finally:
                    if product and wip.claimed and wip.carrier_started is not True:
                        # Execution exclusion is still held, so release only our claim.
                        if self._read_wip_claim(wip.marker) != claim:
                            raise ValueError("WIP claim changed before release")
                        wip.marker.unlink()
                        wip.claimed = False
            else:
                if wip_marker is not None:
                    wip = _WipDispatchAdmission(check.admission, wip_marker, claim, reuse_claim=prior_claim is not None)
                result = advance_codex(
                    check.packet, repo_root=self.repo, expected_head=check.head,
                    approved_packet_sha256=check.digest, o300=wip if wip is not None else check.admission,
                    dispatch_guard=guard, mission_context=mission_context,
                    require_mission_grant=True,
                )
            advance = result.get("advance", {})
            prior = {attempt["attempt_id"] for attempt in state.get("advance", {}).get("attempts", [])}
            if not result.get("launch_hold") and not any(
                    attempt["attempt_id"] not in prior for attempt in advance.get("attempts", [])):
                holds[task] = (result.get("reason") or result.get("wip")
                               or result.get("mission_grant") or advance.get("routes"))
                if wip is not None and (wip.reason is not None or wip.claimed):
                    return {"status": "HOLD", "wakeups": 1, "inventory": inventory, "holds": holds,
                            "reason": wip.reason or "WIP inventory consumed during dispatch admission",
                            **({"continuation": claim} if wip.claimed else {})}
                continue
            if product and result.get("status") == "HOLD":
                holds[task] = result["reason"]
                return {"status": "HOLD", "wakeups": 1, "inventory": inventory, "holds": holds,
                        "reason": result["reason"], "carrier": result,
                        **({"continuation": claim} if wip.claimed else {})}
            return {"status": "carrier_returned", "wakeups": 1, "task_id": task,
                    "continuation": claim,
                    "decision_to_dispatch_ms": decision_to_dispatch_ms, "inventory": inventory,
                    "holds": holds, "carrier": result}
        return {"status": "HOLD" if holds or replay else "STOP", "wakeups": 1,
                "inventory": inventory, "holds": holds}

    def handle_event(self, event):
        """Consume only the bound CLI stream. Interrupt and completion are terminal."""
        if event.get("type") in {"turn.failed", "turn.aborted", "turn.completed", "error", "Interrupt"}:
            self.request.with_suffix(".cancelled").touch(exist_ok=True)
            return None
        if (self.require_progress and event.get("type") == "item.completed"
                and event.get("item", {}).get("type") == "agent_message"):
            self._record_progress(event)
            return None
        return self.resume(event)

    def _record_progress(self, event):
        """One fresh native message per slot. Never bank extra messages for later."""
        item = event["item"]
        identifier = item.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            return
        with ownership.execution_exclusion(self.repo) as lease:
            rows = self._history()
            turn = rows[0][2] if rows else event.get("turn_id")
            if (not self._owns(lease) or len(rows) >= self.limit
                    or any(not done for _, done, _ in rows)
                    or not all(self._matches_stream(data, turn) for data in (event, item))):
                return
            token = sha256(identifier.encode()).hexdigest()
            try:
                self.request.with_suffix(".seen-" + token).touch(exist_ok=False)
            except FileExistsError:
                return
            self.request.with_suffix(f".progress-{len(rows)}").touch()

    def allowed(self):
        if self.permitted() is not True:
            return False
        if self.goal_active is not None:
            try:
                active = self.goal_active()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                active = None
            if active is not False:
                # Pause/clear does not renew admission for this invocation.
                self.request.with_suffix(".cancelled").touch(exist_ok=True)
                return False
        return (self.native_goal is False
                and not self.request.with_suffix(".cancelled").exists()
                and (self.expires_at is not None and time() < self.expires_at
                     or self.limit == 1 and self.expires_at is None))

    def _history(self):
        """Only verified progress can open another slot. An interrupted claim stays pending."""
        rows = []
        for index in range(len(self.inventory)):
            slot = self.request.with_name(f"{self.request.name}-{index}")
            if not slot.exists():
                break
            try:
                session, turn, task = json.loads(slot.read_text(encoding="utf-8"))
            except (ValueError, TypeError) as exc:
                raise ValueError("Incomplete continuation ticket; reconcile Run State before restart") from exc
            if (session != self.session or not isinstance(turn, str) or not turn.strip()
                    or task not in self.inventory or (rows and turn != rows[0][2])):
                raise ValueError("continuation identity changed")
            done = slot.with_name(slot.name + ".done")
            if not done.exists() and isinstance(self.inventory[task], Delivery):
                done = slot.with_name(slot.name + ".held")
            rows.append((task, done.read_text(encoding="utf-8") if done.exists() else None, turn))
            if not done.exists():
                break
        return rows

    def _matches_stream(self, data, turn):
        # Legacy exec items omit these fields. Accept omissions only on the
        # launcher's private single-turn stream, never contradictory metadata.
        return (all(data.get(key, self.session) == self.session
                    for key in ("session_id", "sessionId", "thread_id", "threadId"))
                and all(data.get(key, turn) == turn for key in ("turn_id", "turnId"))
                and all(data.get(key, "root") == "root" for key in ("agent_type", "agentType"))
                and all(data.get(key) is None for key in ("parent_thread_id", "parentThreadId")))

    def _bound(self, event, kind):
        return (event.get("hook_event_name") == kind and event.get("session_id") == self.session
                and bool(self.session) and bool(event.get("cwd"))
                and Path(event["cwd"]).resolve(strict=True) == self.repo)

    def _owns(self, lease):
        owner = ownership._owner(lease)
        return owner is None or (owner["session_id"] == self.session and owner["state"] == "OWNED")

    def stop(self, event):
        """A turn boundary never consumes a prepared session."""
        turn = event.get("turn_id")
        if (not self._bound(event, "Stop") or not isinstance(turn, str)
                or not turn.strip() or not self._matches_stream(event, turn)):
            return {}
        with ownership.execution_exclusion(self.repo) as lease:
            history = self._history()
            if (not self._owns(lease) or type(self.limit) is not int or len(history) >= self.limit
                    or (self.require_progress and not self.request.with_suffix(
                        f".progress-{len(history)}").is_file())
                    or event.get("stop_hook_active") is not bool(history)
                    or any(not receipt or prior != turn for _, receipt, prior in history)):
                return {}
            completed = {task for task, _, _ in history}
            task = self.next_check(completed)
            if not task or task in completed or not self.allowed():
                return {}
            slot = self.request.with_name(f"{self.request.name}-{len(history)}")
            with slot.open("x", encoding="utf-8") as stream:
                json.dump([self.session, event["turn_id"], task], stream)
            return {"decision": "block", "reason": "Await the controller's approved local check. Do not start tools."}

    def resume(self, item):
        """One native prompt per slot. Never retry an interrupted or refused claim."""
        prompt = item.get("item", {})
        if item.get("type") != "item.completed" or prompt.get("type") != "hook_prompt":
            return None
        identifier = prompt.get("id", "single" if self.limit == 1 else None)
        if not isinstance(identifier, str) or not identifier:
            return None
        with ownership.execution_exclusion(self.repo) as lease:
            history = self._history()
            if (not history or history[-1][1] is not None or len(history) > self.limit
                    or any(identifier == prior for _, prior, _ in history)
                    or not all(self._matches_stream(data, history[-1][2]) for data in (item, prompt))
                    or not self._owns(lease)):
                return None
            task = history[-1][0]
            slot = self.request.with_name(f"{self.request.name}-{len(history)-1}")
            try:
                slot.with_name(slot.name + ".claimed").touch(exist_ok=False)
            except FileExistsError:
                return None
            completed = {key for key, _, _ in history[:-1]}
            if task != self.next_check(completed) or not self.allowed():
                return None
            check = self.inventory[task]
            if isinstance(check, Delivery):
                result = check.run(self.repo, self.allowed)
                attempts = result.get("advance", {}).get("attempts", [])
                # A local, recorded failure may yield to a peer. An uncertain
                # dispatch or open reservation never earns another slot.
                if (not attempts or any(row["status"] == "RESERVED" or not row.get("receipt_sha256")
                                        for row in attempts)):
                    return result
                from governance_tools.orchestrator_delivery import _dispatch_uncertain, _read_receipt
                for row in attempts:
                    receipt = _read_receipt(check.packet.parent / f"dispatch-{row['attempt_id']}.json",
                                            row["receipt_sha256"])
                    audits = (receipt.get("native", {}).get("audit", {}), receipt.get("checks", {}),
                              receipt.get("codex_sandbox_preflight", {}), *receipt.get("unqualified_test_runs", ()))
                    if (receipt["task_id"] != task or receipt["attempt_id"] != row["attempt_id"]
                            or any(_dispatch_uncertain(audit) for audit in audits)):
                        return result
                accepted = (attempts[-1].get("review_decision") == "ACCEPT_FOR_COMMIT"
                            and attempts[-1]["status"] == "COMPLETED")
                mark = ".done" if accepted else ".held"
                with slot.with_name(slot.name + mark).open("x", encoding="utf-8") as stream:
                    stream.write(identifier)
                return result
            result = advance_codex(check.packet, repo_root=self.repo, expected_head=check.head,
                                   approved_packet_sha256=check.digest, o300=check.admission,
                                   dispatch_guard=self.allowed)
            attempts = result.get("advance", {}).get("attempts", [])
            if len(attempts) == 1 and attempts[0]["status"] == "COMPLETED":
                with slot.with_name(slot.name + ".done").open("x", encoding="utf-8") as stream:
                    stream.write(identifier)
            return result

    def session_end(self, event, *, confirmed=False):
        """Only the confirmed lifecycle event may call the canonical writer."""
        from governance_tools.session_closeout_entry import _run_protected_closeout_with_lease

        if (confirmed is not True or not self._bound(event, "SessionEnd")
                or not self._matches_stream(event, event.get("turn_id"))):
            return None
        with ownership.execution_exclusion(self.repo) as lease:
            self.request.with_suffix(".cancelled").touch(exist_ok=True)
            owner = ownership._owner(lease)
            if not owner or not self._owns(lease) or any(not done for _, done, _ in self._history()):
                return None
            return _run_protected_closeout_with_lease(
                lease, session_id=self.session, agent_id="codex", trigger_mode="wrapper",
                ledger_write_allowed=False,
            )


def _launcher_file(path: Path, memory: Path) -> bytes:
    if (not path.is_relative_to(memory) or path.resolve(strict=True) != path
            or not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("launcher input is outside worktree memory or is aliased")
    return path.read_bytes()


def _wip_inventory(value: object) -> dict:
    """Decode only O300 observation fields from the digest-pinned context."""
    scalars = {"complete_at", "next_merge"}
    lists = {"units", "consumers"}
    rows = {"links": 3, "ready": 3, "waiting": 3, "parked": 4}
    if not isinstance(value, dict) or value.keys() - (scalars | lists | rows.keys()):
        raise ValueError("wip_inventory must be an object containing only O300 observation fields")

    def nonempty(text):
        return isinstance(text, str) and bool(text.strip())

    inventory = {}
    for field, entry in value.items():
        if field in scalars and nonempty(entry):
            inventory[field] = entry
        elif field in lists and isinstance(entry, list) and all(map(nonempty, entry)):
            inventory[field] = tuple(entry)
        elif field in rows and isinstance(entry, list) and all(
            isinstance(row, list) and len(row) == rows[field] and all(map(nonempty, row)) for row in entry
        ):
            if field in {"ready", "waiting"}:
                for row in entry:
                    _publication_entry(*row, field)
            inventory[field] = tuple(tuple(row) for row in entry)
        else:
            raise ValueError(f"invalid wip_inventory.{field}")
    if "next_merge" in inventory and inventory["next_merge"].casefold() not in {
        row[0].casefold() for row in inventory.get("ready", ())
    }:
        raise ValueError("wip_inventory.next_merge must identify a declared Ready PR")
    return inventory


def _read_completed_check(stop: StopController, task: str) -> VerifiedCompletion:
    memory = stop.repo / "memory"
    check = stop.inventory[task]
    raw = _launcher_file(check.packet, memory)
    if sha256(raw).hexdigest() != check.digest:
        raise ValueError("completion Packet differs from approved bytes")
    identity, packet = status._packet(raw.decode("utf-8"))
    state_path = check.packet.parent.joinpath(*status._relative_parts(packet["run_state"]))
    if identity != task or state_path == check.packet:
        raise ValueError("completion task or Run State identity mismatch")
    dependencies = status._dependencies(packet["routes"])
    binding = {"worktree": str(stop.repo), "head": check.head, "profiles": []}
    _, _, state, _, attempts = status._advance_state(
        state_path, task, packet, check.digest, dependencies, binding, packet_path=check.packet)
    if state["main"]["thread_id"] != stop.session or not attempts or attempts.keys() != dependencies.keys():
        raise ValueError("completion lacks a settled Run State for this session")
    for route, attempt in attempts.items():
        path = check.packet.parent / f"dispatch-{attempt['attempt_id']}.json"
        evidence_ref = path.relative_to(stop.repo).as_posix()
        if attempt["status"] != "COMPLETED" or attempt["evidence_ref"] != evidence_ref:
            raise ValueError("completion lacks a successful dispatch receipt")
        receipt = _launcher_file(path, memory)
        if sha256(receipt).hexdigest() != attempt.get("receipt_sha256"):
            raise ValueError("completion receipt differs from Run State")
        data = json.loads(receipt)
        if (data["task_id"] != task or (data["stage"], data["role"]) != route
                or data["attempt_id"] != attempt["attempt_id"] or data["worktree"] != str(stop.repo)
                or data["expected_head"] != check.head or data["requested_profile"] != "deterministic"
                or data["preflight"]["status"] != "COMPLETED"):
            raise ValueError("completion receipt is outside this invocation")
    return VerifiedCompletion(task, stop.repo, stop.session, check.digest, evidence_ref, "RUNNING", "COMPLETED")


def _read_evidence_review(stop, task):
    """Read the approved recovery lane and verify its existing receipts."""
    from governance_tools import orchestrator_delivery as delivery

    check = stop.inventory[task]
    raw = _launcher_file(check.packet, stop.repo / "memory")
    identity, packet = status._packet(raw.decode("utf-8"))
    if identity != task or sha256(raw).hexdigest() != check.digest:
        raise ValueError("recovery Packet differs from the approved bytes")
    dependencies = status._dependencies(packet["routes"])
    resume, = (route for route in packet["routes"] if "resume_from" in route)
    state_path = check.packet.parent.joinpath(*status._relative_parts(packet["run_state"]))
    binding = {"controller": str(stop.repo), "worktree": str(check.worktree), "head": check.head,
               "paths": [check.path], "profiles": [check.profile], "test_files": [check.test],
               "allow_repair": True, "materialize_at": "test_candidate"}
    _, _, state, evaluated, attempts = status._advance_state(
        state_path, task, packet, check.digest, dependencies, binding, packet_path=check.packet)
    if state["main"]["thread_id"] != stop.session or any(row["status"] == "RESERVED" for row in attempts.values()):
        raise ValueError("recovery requires a settled Run State for this session")
    patch, files = delivery._bound_snapshot(check.worktree, check.head, {check.path}, test_files=(check.test,))
    ref = delivery.verify_evidence_review(check.packet, stop.repo, task, check.head, resume, attempts, evaluated,
                                          snapshot=(delivery._digest(patch), files), state=state)
    if ref is None:
        return None
    return VerifiedCompletion(task, stop.repo, stop.session, check.digest, ref, "HOLD", "REVIEW_ACCEPTED")


def _read_product_review(stop, task, *, verify_snapshot=False):
    """Read a Delivery completion bound to this launcher's Packet and authority."""
    from governance_tools import orchestrator_delivery as delivery

    check = stop.inventory[task]
    raw = _launcher_file(check.packet, stop.repo / "memory")
    identity, packet = status._packet(raw.decode("utf-8"))
    if identity != task or sha256(raw).hexdigest() != check.digest:
        raise ValueError("Delivery completion differs from the approved Packet")
    declared = {path for route in packet["routes"] for path in route["write_paths"]}
    if declared != {check.path}:
        raise ValueError("Delivery completion differs from the approved write path")
    delivery._validate_graph(packet, declared, True)
    state_path = check.packet.parent.joinpath(*status._relative_parts(packet["run_state"]))
    binding = {"controller": str(stop.repo), "worktree": str(check.worktree), "head": check.head,
               "paths": [check.path], "profiles": [check.profile], "test_files": [check.test],
               "allow_repair": True, "materialize_at": "test_candidate"}
    _, _, state, evaluated, _ = status._advance_state(
        state_path, task, packet, check.digest, status._dependencies(packet["routes"]), binding, packet_path=check.packet)
    if state_path == check.packet or state["main"]["thread_id"] != stop.session:
        raise ValueError("Delivery completion belongs to a different Run State or session")
    snapshot = None
    if verify_snapshot:
        patch, files = delivery._bound_snapshot(check.worktree, check.head, declared, test_files=(check.test,))
        snapshot = (delivery._digest(patch), files)
    ref = status.verified_review_completion(check.packet, packet, state, evaluated, snapshot=snapshot)
    return VerifiedCompletion(task, stop.repo, stop.session, check.digest, ref, "RUNNING", "REVIEW_ACCEPTED")


def _run_launcher(repo: Path, context_path: Path, digest: str, completed_task: str) -> dict:
    if _git_root(repo) != repo:
        raise ValueError("--repo must name the Git worktree root")
    memory = repo / "memory"

    def read_context():
        raw = _launcher_file(context_path, memory)
        if sha256(raw).hexdigest() != digest:
            raise ValueError("trusted launcher context changed or differs from its approved digest")
        mission_grant.verify_no_revocation_marker(repo)
        return json.loads(raw)

    context = read_context()
    session, head = context["session"], context["head"]
    if context["repo"] != str(repo) or not is_valid_session_id(session) or not status.TARGET.fullmatch(head):
        raise ValueError("launcher context lacks a matching worktree, session and full HEAD")
    grant = context.get("grant")
    if not isinstance(grant, str):
        raise ValueError("Mission Grant bytes unavailable")
    grant_bytes = grant.encode("utf-8")
    spec = mission_grant.parse_grant(grant_bytes)
    product_continuation = spec.get("allow_product_continuation") is True
    issued_at = mission_grant._time(spec["issued_at"]).timestamp()
    expires_at = mission_grant._time(spec["expires_at"]).timestamp()
    if not issued_at <= time() < expires_at:
        raise ValueError("Mission Grant expired or not yet issued")

    def launcher_current():
        read_context()
        return issued_at <= time() < expires_at

    wip = _wip_inventory(context.get("wip_inventory", {}))
    wip_digest = sha256(json.dumps(wip, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    wip_marker = memory / f"codex-mission.wip-{wip_digest}.used"
    inventory = {}
    product_tasks = set()
    for task, approved in context["inventory"].items():
        packet = repo.joinpath(*status._relative_parts(approved["packet"]))
        raw = _launcher_file(packet, memory)
        identity, _ = status._packet(raw.decode("utf-8"))
        if identity != task or sha256(raw).hexdigest() != approved["sha256"]:
            raise ValueError("inventory Packet differs from approved identity or bytes")
        if "delivery" in approved:
            if not product_continuation or "evidence_recovery" in approved:
                raise ValueError("formal Delivery requires an explicit product continuation grant")
            target = approved["delivery"]
            worktree = Path(target["worktree"])
            delivery_head = target.get("head", head)
            if (not worktree.is_absolute() or worktree.resolve(strict=True) != worktree
                    or worktree == repo or not status.TARGET.fullmatch(delivery_head)):
                raise ValueError("Delivery requires a canonical linked worktree and exact HEAD")
            inventory[task] = Delivery(packet, approved["sha256"], delivery_head, worktree,
                                       target["path"], target["test"], target["profile"], launcher_current,
                                       O300(start=task, qualified_by=approved["qualified_by"], **wip))
            product_tasks.add(task)
        elif "evidence_recovery" in approved:
            if task != completed_task:
                raise ValueError("evidence recovery is confined to the approved source task")
            recovery = approved["evidence_recovery"]
            worktree = Path(recovery["worktree"])
            if not worktree.is_absolute() or worktree.resolve(strict=True) != worktree:
                raise ValueError("evidence recovery requires a canonical linked worktree")
            inventory[task] = Delivery(packet, approved["sha256"], head, worktree,
                                       recovery["path"], recovery["test"], recovery["profile"], launcher_current,
                                       O300(finish=task, qualified_by=approved["qualified_by"], **wip))
        else:
            inventory[task] = ActiveCheck(packet, approved["sha256"], head,
                                          O300(start=task, qualified_by=approved["qualified_by"], **wip))

    def mission_context():
        return {**read_context()["mission_facts"], "grant_bytes": grant_bytes}

    def completion(*, verify_snapshot=False):
        if completed_task in product_tasks:
            approved = inventory[completed_task]
            document = _launcher_file(approved.packet, memory).decode("utf-8")
            _, routing = status._packet(document)
            context = product_continuation_context(repo, mission_context)
            mode = status._mission_grant_mode(document)
            if mode is None or mode[0] != "enabled":
                raise ValueError("Delivery completion requires an enabled Mission Grant")
            report = status._mission_grant_report(document, routing, context, set(), mode=mode)["shadow"]
            if report["decision"] == "MISSION_HOLD":
                raise ValueError(report["reason"])
            return _read_product_review(stop, completed_task, verify_snapshot=verify_snapshot)
        if isinstance(inventory[completed_task], Delivery):
            return _read_evidence_review(stop, completed_task)
        return _read_completed_check(stop, completed_task)

    def permitted():
        try:
            return completion() == event and launcher_current()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    session_key = sha256(session.encode()).hexdigest()
    stop = StopController(repo, session, memory / f"codex-mission-{session_key}", inventory, permitted,
                          expires_at=expires_at)
    event = completion(verify_snapshot=True)
    if event is None:
        with ownership.execution_exclusion(repo) as lease:
            if not stop._owns(lease) or not launcher_current() or not stop.allowed():
                raise ValueError("evidence recovery ownership or admission unavailable")
            # During the reserved review, use the launcher's live guard.
            # Completion is verified again after the normal delivery settles.
            check = inventory[completed_task]

            def recovery_guard():
                raw = _launcher_file(check.packet, memory)
                mode = status._mission_grant_mode(raw.decode("utf-8"))
                return (sha256(raw).hexdigest() == check.digest and launcher_current()
                        and mode is not None and mode[0] == "enabled"
                        and not stop.request.with_suffix(".cancelled").exists())

            result = check.run(repo, recovery_guard, mission_context=mission_context, require_mission_grant=True)
            event = completion()
            if event is None:
                resume = next((row for row in result.get("advance", {}).get("routes", [])
                               if row["status"] == "HOLD" and row["reason"].startswith(("review evidence", "Mission grant"))), None)
                raise ValueError(resume["reason"] if resume else "evidence resume did not pass admission")
    ticket = stop._mission_ticket(event.task_id, event.current, event.evidence_ref)
    result = stop.continue_mission(event, mission_context=mission_context, wip_marker=wip_marker,
                                   product_continuation=product_continuation)
    action = {"carrier_returned": "dispatched", "HOLD": "hold", "STOP": "stop",
              "no_change": "no_change"}[result["status"]]
    reason = {"hold": "no READY task passed live Mission Grant and WIP admission",
              "stop": "no READY task remains", "no_change": "completion already consumed"}.get(action)
    return {"action": action, "dispatched_task_id": result.get("task_id"),
            "stop_reason": result.get("reason", reason), "ticket_id": ticket.suffix if ticket.exists() else None}


class _ReceiptArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise argparse.ArgumentError(None, message)


def main(argv: list[str] | None = None) -> int:
    parser = _ReceiptArgumentParser(
        description="Continue one verified Codex task completion or a declared evidence-only review recovery.",
        epilog="The launcher must supply fresh, independently approved facts. Context JSON fields: repo, session, head, "
               "inventory (task IDs mapped to packet, sha256, qualified_by), grant (exact UTF-8 grant text), "
               "and mission_facts (the Controller facts passed to Mission Grant evaluation). "
               "For WIP admission include wip_inventory: an O300 observation object with a fresh "
               "complete_at timestamp and optional units, consumers, links, ready, waiting, parked, next_merge. "
               "For evidence recovery, the source inventory entry must include evidence_recovery "
               "(worktree, path, test, profile) and the exact active Packet must appear in WIP units. "
               "Stage the candidate-bound files and manifest in review-evidence/<review stage> beside the Packet. "
               "For an explicitly opted-in product Mission, Delivery entries use delivery "
               "(worktree, path, test, profile and optional head). "
               "Keep the context under worktree memory and pass its approved digest independently. "
               "Replacing or removing the context revokes that invocation. A worktree marker "
               "at memory/codex-mission.revoked pauses dispatch for this command. "
               "This command never accepts hook payloads.",
    )
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--launcher-context", required=True, type=Path)
    parser.add_argument("--context-sha256", required=True)
    parser.add_argument("--completed-task", required=True)
    try:
        args = parser.parse_args(argv)
        receipt = _run_launcher(args.repo.resolve(strict=True), args.launcher_context.absolute(),
                                args.context_sha256, args.completed_task)
    except (argparse.ArgumentError, OSError, ValueError, KeyError, TypeError, AttributeError,
            RuntimeError, subprocess.SubprocessError) as error:
        receipt = {"action": "hold", "dispatched_task_id": None, "stop_reason": str(error), "ticket_id": None}
    print(json.dumps(receipt))
    return 2 if receipt["action"] == "hold" else 0


if __name__ == "__main__":
    raise SystemExit(main())
