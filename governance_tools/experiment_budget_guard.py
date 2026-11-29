"""Deterministic, in-memory budgets for sequential model experiments.

Importing this module never starts an experiment. Scripts must explicitly call
``require_main_entrypoint(__name__)`` before their runner code. The guard does
not reserve estimates or synchronize concurrent calls; actual overruns are
recorded honestly and block subsequent calls.

When ``run_guarded`` cannot account for a call that already completed -- the
extractor raises, or returns something ``record_spend`` rejects -- the spend of
that paid call is unknown. The guard then records an ``unknown_spend`` audit
event, counts the call, and refuses every later call, because an unknown amount
cannot be shown to fit under a cap. It never returns to a clean state on that
path. ``record_spend`` called directly keeps rejecting invalid input atomically;
only the post-payment path fails closed.
"""

from dataclasses import dataclass
from math import isfinite


class BudgetExceededError(RuntimeError):
    """A proposed call would exceed a budget, or a budget is exhausted."""


class ImportSideEffectError(RuntimeError):
    """An experiment runner was entered through an import."""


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


class ExperimentBudgetGuard:
    """Check estimates before calling, then account for actual successful calls.

    Construct with a BudgetCap or keyword caps. Audit data and snapshots contain
    no timestamps, external state, or mutable references into the guard.
    """

    def __init__(
        self,
        cap: BudgetCap | None = None,
        *,
        max_usd: float | None = None,
        max_premium_requests: float | None = None,
    ) -> None:
        if cap is not None:
            if not isinstance(cap, BudgetCap):
                raise ValueError("cap must be a BudgetCap")
            if max_usd is not None or max_premium_requests is not None:
                raise ValueError("supply cap or keyword caps, not both")
        self._cap = cap if cap is not None else BudgetCap(max_usd, max_premium_requests)
        self._spent_usd = 0.0
        self._spent_premium_requests = 0.0
        self._call_count = 0
        self._unknown_spend_calls = 0
        self._audit_log: list[dict] = []

    @property
    def cap(self) -> BudgetCap:
        return self._cap

    @property
    def spent_usd(self) -> float:
        return self._spent_usd

    @property
    def spent_premium_requests(self) -> float:
        return self._spent_premium_requests

    @property
    def call_count(self) -> int:
        return self._call_count

    @property
    def unknown_spend_calls(self) -> int:
        """Completed calls whose actual spend could not be recorded."""
        return self._unknown_spend_calls

    @property
    def audit_log(self) -> list[dict]:
        return [dict(event) for event in self._audit_log]

    def _totals(self) -> dict:
        usd_cap = self.cap.max_usd
        premium_cap = self.cap.max_premium_requests
        return {
            "max_usd": usd_cap,
            "max_premium_requests": premium_cap,
            "spent_usd": self.spent_usd,
            "spent_premium_requests": self.spent_premium_requests,
            "call_count": self.call_count,
            "unknown_spend_calls": self.unknown_spend_calls,
            # An unaccountable call closes the guard, so nothing remains to
            # spend even though the recorded spend is still below the cap.
            # Reporting a positive remainder here would be a dishonest number
            # in a persisted snapshot (METRIC_INTERPRETABILITY_CONTRACT.md).
            "remaining_usd": (
                None if usd_cap is None
                else 0.0 if self.unknown_spend_calls
                else max(0.0, usd_cap - self.spent_usd)
            ),
            "remaining_premium_requests": (
                None if premium_cap is None
                else 0.0 if self.unknown_spend_calls
                else max(0.0, premium_cap - self.spent_premium_requests)
            ),
            "exhausted": (
                self.unknown_spend_calls > 0
                or (usd_cap is not None and self.spent_usd >= usd_cap)
                or (premium_cap is not None and self.spent_premium_requests >= premium_cap)
            ),
        }

    def snapshot(self) -> dict:
        """Return a detached JSON-serializable summary, including ordered audit events."""
        return {**self._totals(), "audit_log": self.audit_log}

    def _project(self, usd: float, premium: float, label: str) -> tuple[float, float]:
        if not isinstance(label, str):
            raise ValueError("label must be a string")
        return (
            self.spent_usd + usd,
            self.spent_premium_requests + premium,
        )

    def check_before_call(
        self, *, estimated_usd: float = 0.0,
        estimated_premium_requests: float = 0.0, label: str = "",
    ) -> None:
        usd = _amount(estimated_usd, "estimated_usd")
        premium = _amount(estimated_premium_requests, "estimated_premium_requests")
        projected_usd, projected_premium = self._project(usd, premium, label)
        if (
            self._totals()["exhausted"]
            or (self.cap.max_usd is not None and projected_usd > self.cap.max_usd)
            or (self.cap.max_premium_requests is not None
                and projected_premium > self.cap.max_premium_requests)
        ):
            self._audit_log.append({
                "event": "blocked", "label": label,
                "estimated_usd": usd, "estimated_premium_requests": premium,
                **self._totals(),
            })
            raise BudgetExceededError(f"experiment budget exceeded: {label}")

    def record_spend(
        self, *, actual_usd: float = 0.0,
        actual_premium_requests: float = 0.0, label: str = "",
    ) -> dict:
        """Record actual spend even if it overruns a cap; invalid input is atomic."""
        usd = _amount(actual_usd, "actual_usd")
        premium = _amount(actual_premium_requests, "actual_premium_requests")
        projected_usd, projected_premium = self._project(usd, premium, label)
        projected_usd = _amount(projected_usd, "projected_usd")
        projected_premium = _amount(projected_premium, "projected_premium_requests")
        self._spent_usd = projected_usd
        self._spent_premium_requests = projected_premium
        self._call_count += 1
        summary = self._totals()
        self._audit_log.append({
            "event": "spent", "label": label,
            "actual_usd": usd, "actual_premium_requests": premium, **summary,
        })
        return dict(summary)

    def run_guarded(
        self, fn, *, estimated_usd=0.0, estimated_premium_requests=0.0,
        extract_actual=None, label="",
    ):
        """Return fn()'s result, accounting only after successful completion.

        extract_actual(result) must return a mapping of actual_usd and/or
        actual_premium_requests. Without an extractor both estimates are used.

        fn's own exceptions propagate unchanged and account for nothing: no
        spend can be inferred from a call that did not complete. Once fn has
        completed, any failure to account for it is handled by
        _fail_closed_on_unknown_spend -- the error still propagates, but the
        guard first counts the call, records an unknown_spend audit event, and
        becomes exhausted, so no later call is admitted.
        """
        self.check_before_call(
            estimated_usd=estimated_usd,
            estimated_premium_requests=estimated_premium_requests, label=label,
        )
        result = fn()
        try:
            actual = (
                self._extracted_actual(extract_actual, result)
                if extract_actual is not None else {
                    "actual_usd": estimated_usd,
                    "actual_premium_requests": estimated_premium_requests,
                }
            )
            self.record_spend(**actual, label=label)
        except BaseException as exc:
            self._fail_closed_on_unknown_spend(label, exc)
            raise
        return result

    @staticmethod
    def _extracted_actual(extract_actual, result) -> dict:
        """Accept only the two actual-spend keywords, so a stray key is explicit."""
        actual = extract_actual(result)
        if not isinstance(actual, dict):
            raise ValueError("extract_actual must return a dict of actual spend")
        allowed = {"actual_usd", "actual_premium_requests"}
        unexpected = sorted(set(actual) - allowed)
        if unexpected:
            raise ValueError(
                "extract_actual returned unexpected keys: " + ", ".join(unexpected)
            )
        return dict(actual)

    def _fail_closed_on_unknown_spend(self, label: str, exc: BaseException) -> None:
        """Count an unaccountable completed call and exhaust the budget.

        Runs inside an ``except BaseException`` block, so it must never do I/O
        or block: a KeyboardInterrupt arriving here would then be trapped in a
        blocking call. Persist ``snapshot()`` from the runner, not from here.
        The counters are incremented before the audit append so the guard is
        already closed even if appending the event fails.
        """
        self._call_count += 1
        self._unknown_spend_calls += 1
        self._audit_log.append({
            "event": "unknown_spend",
            "label": label if isinstance(label, str) else repr(label),
            "error_type": type(exc).__name__,
            **self._totals(),
        })


def require_main_entrypoint(module_name: str, *, allow_direct: bool = False) -> None:
    """Call before runner code to reject accidental execution through import."""
    if module_name != "__main__" and not allow_direct:
        raise ImportSideEffectError(f"experiment runner imported as {module_name!r}")
