"""Shared frozen PLAN input for behavior and compatibility tests."""
from pathlib import Path

import pytest


@pytest.fixture
def fd7_plan(tmp_path):
    # git show fd7e6d01:PLAN.md; paired with the existing JSON output oracle.
    # Tests may edit their temporary copy, never the source snapshot.
    source = Path(__file__).parent / "fixtures" / "plan_current_state_fd7e6d01.md"
    path = tmp_path / "fd7" / "PLAN.md"
    path.parent.mkdir()
    raw = source.read_bytes()
    path.write_bytes(raw)
    yield path
    assert source.read_bytes() == raw, "The frozen PLAN snapshot must not be modified"


@pytest.fixture
def plan_policy(fd7_plan, monkeypatch):
    """Explicitly bind legacy APIs without a PLAN argument to a test input.

    Direct API calls retain their explicit PLAN. Dispatch also reads scope and
    Mission policy outside O300, so bind those repository-root fallbacks too.
    This fixture is opt-in; live-PLAN acceptance tests keep production defaults.
    """
    from governance_tools import plan_current_state as current

    live_plan = Path(current.__file__).resolve().parents[1] / "PLAN.md"
    observe = current.O300.observe
    readers = {name: getattr(current, name) for name in ("wip_scope", "mission_grant_mode")}

    def bind(path):
        path = path.resolve()

        def selected(candidate):
            return path if candidate is None or Path(candidate).resolve() == live_plan else candidate

        def observe_plan(self, *, now=None, runner=None, plan=None):
            return observe(self, now=now, runner=runner, plan=selected(plan))

        monkeypatch.setattr(current.O300, "observe", observe_plan)
        for name, reader in readers.items():
            def read_plan(candidate, reader=reader):
                return reader(selected(candidate))
            monkeypatch.setattr(current, name, read_plan)
        return path

    bind(fd7_plan)
    return bind
