"""Shared frozen PLAN input for behavior and compatibility tests."""
from pathlib import Path

import pytest


@pytest.fixture
def fd7_plan(tmp_path):
    # git show fd7e6d01:PLAN.md; paired with the existing JSON output oracle.
    # Tests may edit their temporary copy, never the source snapshot.
    source = Path(__file__).parent / "fixtures" / "plan_current_state_fd7e6d01.md"
    path = tmp_path / "PLAN.md"
    raw = source.read_bytes()
    path.write_bytes(raw)
    yield path
    assert source.read_bytes() == raw, "The frozen PLAN snapshot must not be modified"
