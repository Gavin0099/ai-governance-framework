"""Budget accounting for explicitly invoked, sequential model experiments.

A runner may use one trusted local state file per budget scope. An attempt is
stored before invoking the callable and stays blocked until its disposition is
known. This also covers interruption between invocation and settlement. The
runner attests that a request was not sent or supplies verified billing evidence
for reconciliation. This library does not obtain provider receipts or enforce
an in-flight provider spending limit.
"""

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, fields
import json
from math import isfinite
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import uuid4


class BudgetExceededError(RuntimeError):
    """A proposed call exceeds a limit or an unresolved attempt blocks it."""


class ImportSideEffectError(RuntimeError):
    """An experiment runner was entered through an import."""


class RequestNotSentError(RuntimeError):
    """The runner has evidence that the request did not reach the provider."""

    def __init__(self, message: str, *, evidence_ref: str):
        super().__init__(message)
        self.evidence_ref = _evidence_ref(evidence_ref)


class RequestSentError(RuntimeError):
    """The runner knows the request was sent but has no settled cost."""


def _evidence_ref(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("a nonempty evidence_ref is required")
    return value.strip()


def _amount(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite non-negative number")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite non-negative number") from exc
    if not isfinite(number) or number < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return number


@dataclass(frozen=True)
class BudgetCap:
    """At least one finite non-negative cap is required; zero blocks all calls."""

    max_usd: float | None = None
    max_premium_requests: float | None = None

    def __post_init__(self) -> None:
        if self.max_usd is None and self.max_premium_requests is None:
            raise ValueError("at least one budget cap is required")
        for name in ("max_usd", "max_premium_requests"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _amount(value, name))


@dataclass(frozen=True)
class SpendReceipt:
    """A caller-verified final provider record for one attempt.

    reference identifies the individual billing record (or line item) and
    must be stable across retries. A caller must check the provider's binding
    to attempt_id before supplying the receipt.
    """

    attempt_id: str
    reference: str
    actual_usd: float | None = None
    actual_premium_requests: float | None = None


@dataclass
class _BudgetState:
    spent_usd: float = 0.0
    spent_premium_requests: float = 0.0
    call_count: int = 0
    pending_attempt: dict[str, str] | None = None
    audit_log: list[dict] = field(default_factory=list)

    @property
    def unknown_spend_calls(self) -> int:
        return int(self.pending_attempt is not None and
                   self.pending_attempt["state"] == "unknown_spend")


class ExperimentBudgetGuard:
    """Check estimates, record actuals, and stop on an unsettled attempt.

    Pass the same state_path and cap whenever a process resumes a budget scope.
    Use a file on a trusted local filesystem. With no state_path, settlement
    survives only for the lifetime of this instance.
    """

    def __init__(
        self,
        cap: BudgetCap | None = None,
        *,
        max_usd: float | None = None,
        max_premium_requests: float | None = None,
        state_path: str | Path | None = None,
    ) -> None:
        if cap is not None:
            if not isinstance(cap, BudgetCap):
                raise ValueError("cap must be a BudgetCap")
            if max_usd is not None or max_premium_requests is not None:
                raise ValueError("supply cap or keyword caps, not both")
            self._cap = cap
        else:
            self._cap = BudgetCap(max_usd, max_premium_requests)
        self._memory = _BudgetState()
        self._lock = Lock()
        self._state_path = Path(state_path).resolve() if state_path is not None else None
        if self._state_path is not None:
            self._initialize_store()

    def _encode(self, state: _BudgetState) -> str:
        return json.dumps({"cap": asdict(self.cap), "state": asdict(state)}, allow_nan=False)

    def _decode(self, payload: str) -> _BudgetState:
        data = json.loads(payload)
        if data["cap"] != asdict(self.cap):
            raise ValueError("stored budget cap does not match")
        saved = data["state"]
        if not isinstance(saved, dict) or saved.keys() != {item.name for item in fields(_BudgetState)}:
            raise ValueError("stored budget state is incomplete")
        return _BudgetState(**saved)

    def _initialize_store(self) -> None:
        if not self._state_path.exists():
            self._publish_empty_store()
        with self._state():
            pass

    def _publish_empty_store(self) -> None:
        # Publish the initialized SQLite file in one step. Another process
        # can win creation, but a crash before publication exposes no empty
        # file at the authoritative path. Never reinitialize an existing file.
        with NamedTemporaryFile(dir=self._state_path.parent, prefix=".budget-", delete=False) as file:
            candidate = Path(file.name)
        try:
            with closing(sqlite3.connect(candidate)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "CREATE TABLE budget_state ("
                    "id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)"
                )
                db.execute("INSERT INTO budget_state VALUES (1, ?)", (self._encode(self._memory),))
            try:
                os.link(candidate, self._state_path)
            except FileExistsError:
                pass
        finally:
            candidate.unlink(missing_ok=True)

    @contextmanager
    def _state(self, *, write: bool = False):
        with self._lock:
            if self._state_path is None:
                yield self._memory
                return
            with closing(sqlite3.connect(self._state_path)) as db, db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                row = db.execute("SELECT payload FROM budget_state WHERE id = 1").fetchone()
                if row is None:
                    raise ValueError("stored budget state is missing")
                state = self._decode(row[0])
                yield state
                if write:
                    db.execute(
                        "UPDATE budget_state SET payload = ? WHERE id = 1",
                        (self._encode(state),),
                    )

    @property
    def cap(self) -> BudgetCap:
        return self._cap

    @property
    def spent_usd(self) -> float:
        with self._state() as state:
            return state.spent_usd

    @property
    def spent_premium_requests(self) -> float:
        with self._state() as state:
            return state.spent_premium_requests

    @property
    def call_count(self) -> int:
        with self._state() as state:
            return state.call_count

    @property
    def unknown_spend_calls(self) -> int:
        """Number of failed calls whose costs are still unresolved."""
        with self._state() as state:
            return state.unknown_spend_calls

    @property
    def audit_log(self) -> list[dict]:
        with self._state() as state:
            return [dict(event) for event in state.audit_log]

    def _totals(self, state: _BudgetState) -> dict:
        usd_cap = self.cap.max_usd
        premium_cap = self.cap.max_premium_requests
        pending = state.pending_attempt is not None
        return {
            "max_usd": usd_cap,
            "max_premium_requests": premium_cap,
            "spent_usd": state.spent_usd,
            "spent_premium_requests": state.spent_premium_requests,
            "call_count": state.call_count,
            "unknown_spend_calls": state.unknown_spend_calls,
            "remaining_usd": (
                None if usd_cap is None else 0.0 if pending
                else max(0.0, usd_cap - state.spent_usd)
            ),
            "remaining_premium_requests": (
                None if premium_cap is None else 0.0 if pending
                else max(0.0, premium_cap - state.spent_premium_requests)
            ),
            "exhausted": (
                pending
                or (usd_cap is not None and state.spent_usd >= usd_cap)
                or (premium_cap is not None and state.spent_premium_requests >= premium_cap)
            ),
        }

    def snapshot(self) -> dict:
        """Return a detached summary including any attempt requiring reconciliation."""
        with self._state() as state:
            summary = self._totals(state)
            if state.pending_attempt is not None:
                summary["pending_attempt"] = dict(state.pending_attempt)
            summary["audit_log"] = [dict(event) for event in state.audit_log]
            return summary

    def _admit(
        self, *, estimated_usd: float, estimated_premium_requests: float,
        label: str, attempt_id: str | None = None,
    ) -> None:
        usd = _amount(estimated_usd, "estimated_usd")
        premium = _amount(estimated_premium_requests, "estimated_premium_requests")
        if not isinstance(label, str):
            raise ValueError("label must be a string")
        with self._state(write=True) as state:
            totals = self._totals(state)
            blocked = (
                totals["exhausted"]
                or (self.cap.max_usd is not None and state.spent_usd + usd > self.cap.max_usd)
                or (self.cap.max_premium_requests is not None
                    and state.spent_premium_requests + premium > self.cap.max_premium_requests)
            )
            if blocked:
                state.audit_log.append({
                    "event": "blocked", "label": label,
                    "estimated_usd": usd, "estimated_premium_requests": premium,
                    **totals,
                })
            elif attempt_id is not None:
                state.pending_attempt = {
                    "id": attempt_id, "label": label, "state": "in_flight",
                }
        if blocked:
            raise BudgetExceededError(f"experiment budget exceeded: {label}")

    def check_before_call(
        self, *, estimated_usd: float = 0.0,
        estimated_premium_requests: float = 0.0, label: str = "",
    ) -> None:
        self._admit(estimated_usd=estimated_usd,
                    estimated_premium_requests=estimated_premium_requests, label=label)

    def _record_spend(
        self, state: _BudgetState, *, actual_usd: float = 0.0,
        actual_premium_requests: float = 0.0, label: str,
        attempt_id: str | None = None, evidence_ref: str | None = None,
    ) -> dict:
        if not isinstance(label, str):
            raise ValueError("label must be a string")
        usd = _amount(actual_usd, "actual_usd")
        premium = _amount(actual_premium_requests, "actual_premium_requests")
        projected_usd = _amount(state.spent_usd + usd, "projected_usd")
        projected_premium = _amount(state.spent_premium_requests + premium, "projected_premium_requests")
        count = 1
        if attempt_id is not None:
            pending = self._pending(state, attempt_id)
            count -= int(pending["state"] == "unknown_spend")
            state.pending_attempt = None
        state.spent_usd = projected_usd
        state.spent_premium_requests = projected_premium
        state.call_count += count
        summary = self._totals(state)
        event = {
            "event": "spent", "label": label,
            "actual_usd": usd, "actual_premium_requests": premium, **summary,
        }
        if evidence_ref is not None:
            event.update(event="reconciled", attempt_id=attempt_id, evidence_ref=evidence_ref)
        state.audit_log.append(event)
        return summary

    def record_spend(
        self, *, actual_usd: float = 0.0,
        actual_premium_requests: float = 0.0, label: str = "",
    ) -> dict:
        """Record known spend without settling a pending attempt."""
        with self._state(write=True) as state:
            return self._record_spend(
                state, actual_usd=actual_usd,
                actual_premium_requests=actual_premium_requests, label=label,
            )

    @staticmethod
    def _pending(state: _BudgetState, attempt_id: str) -> dict[str, str]:
        pending = state.pending_attempt
        if pending is None or pending["id"] != attempt_id:
            raise ValueError("attempt is not pending in this budget scope")
        return pending

    def _require_configured_amounts(self, actual: dict) -> None:
        for key, cap in (
            ("actual_usd", self.cap.max_usd),
            ("actual_premium_requests", self.cap.max_premium_requests),
        ):
            if cap is not None and actual.get(key) is None:
                raise ValueError(f"{key} is required for the configured cap")

    def reconcile_spend(self, receipt: SpendReceipt) -> dict:
        """Settle from a caller-verified final receipt for the pending attempt.

        Supply zero only when the provider has confirmed no charge. For an
        interrupted in-flight attempt the verified receipt must cover any
        possible outstanding charge. A receipt line item may settle only one
        attempt in this budget scope.
        """
        if not isinstance(receipt, SpendReceipt):
            raise TypeError("a SpendReceipt is required")
        reference = _evidence_ref(receipt.reference)
        actual = {
            key: value for key, value in (
                ("actual_usd", receipt.actual_usd),
                ("actual_premium_requests", receipt.actual_premium_requests),
            ) if value is not None
        }
        self._require_configured_amounts(actual)
        with self._state(write=True) as state:
            pending = self._pending(state, receipt.attempt_id)
            if any(event["event"] == "reconciled" and event["evidence_ref"] == reference
                   for event in state.audit_log):
                raise ValueError("billing receipt has already been used")
            return self._record_spend(
                state, **actual, label=pending["label"], attempt_id=receipt.attempt_id,
                evidence_ref=reference,
            )

    def run_guarded(
        self, fn, *, estimated_usd=0.0, estimated_premium_requests=0.0,
        extract_actual=None, label="",
    ):
        """Invoke one request and return its result or propagate its error.

        The caller must route each retry through run_guarded. It can capture
        snapshot()["pending_attempt"]["id"] inside fn to bind provider evidence.
        RequestNotSentError is reserved for confirmed pre-send failures.
        A RequestSentError or any ambiguous failure leaves an unsettled
        attempt. Without an extractor, estimates are used for successful calls.
        """
        attempt_id = uuid4().hex
        self._admit(
            estimated_usd=estimated_usd,
            estimated_premium_requests=estimated_premium_requests,
            label=label, attempt_id=attempt_id,
        )
        try:
            result = fn()
        except RequestNotSentError as exc:
            try:
                reference = _evidence_ref(getattr(exc, "evidence_ref", None))
            except ValueError:
                self._fail_closed_on_unknown_spend(attempt_id, exc, "unknown")
            else:
                with self._state(write=True) as state:
                    self._pending(state, attempt_id)
                    state.pending_attempt = None
                    state.audit_log.append({
                        "event": "not_sent", "label": label, "attempt_id": attempt_id,
                        "evidence_ref": reference, **self._totals(state),
                    })
            raise
        except BaseException as exc:
            self._fail_closed_on_unknown_spend(
                attempt_id, exc, "sent" if isinstance(exc, RequestSentError) else "unknown",
            )
            raise

        try:
            actual = (
                self._extracted_actual(extract_actual, result) if extract_actual is not None
                else {
                    "actual_usd": estimated_usd,
                    "actual_premium_requests": estimated_premium_requests,
                }
            )
            self._require_configured_amounts(actual)
            with self._state(write=True) as state:
                self._record_spend(
                    state, **actual, label=label, attempt_id=attempt_id,
                )
        except BaseException as exc:
            self._fail_closed_on_unknown_spend(attempt_id, exc, "completed")
            raise
        return result

    @staticmethod
    def _extracted_actual(extract_actual, result) -> dict:
        """Accept only the two actual-spend keywords, so a stray key is explicit."""
        actual = extract_actual(result)
        if not isinstance(actual, dict):
            raise ValueError("extract_actual must return a dict of actual spend")
        allowed = {"actual_usd", "actual_premium_requests"}
        unexpected = set(actual) - allowed
        if unexpected:
            keys = sorted(str(key) for key in unexpected)
            raise ValueError("extract_actual returned unexpected keys: " + ", ".join(keys))
        return dict(actual)

    def _fail_closed_on_unknown_spend(
        self, attempt_id: str, exc: BaseException, dispatch_state: str,
    ) -> None:
        with self._state(write=True) as state:
            pending = state.pending_attempt
            if pending is None or pending["id"] != attempt_id:
                # A concurrent receipt or completed settlement already won.
                return
            pending.update(state="unknown_spend", dispatch_state=dispatch_state)
            state.call_count += 1
            state.audit_log.append({
                "event": "unknown_spend", "label": pending["label"], "attempt_id": attempt_id,
                "dispatch_state": dispatch_state, "error_type": type(exc).__name__,
                **self._totals(state),
            })


def require_main_entrypoint(module_name: str, *, allow_direct: bool = False) -> None:
    """Call before runner code to reject accidental execution through import."""
    if module_name != "__main__" and not allow_direct:
        raise ImportSideEffectError(f"experiment runner imported as {module_name!r}")
