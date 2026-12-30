"""Deterministic controller-policy replay. No native host or inference calls."""

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class WaitReturn:
    source: str = "worker-a"
    head_sha: str = "a" * 40
    state_version: int = 1
    event_id: str = "running"
    ci_conclusion: str | None = None
    grant: str | None = None
    ready: tuple[str, ...] = ()
    error: str | None = None


def test_ship30_shaped_wait_returns_preserve_actionable_events():
    # SHIP30 supplies the wait count and worker count. Event positions and
    # payloads are synthetic. One wake per observation is the replay control.
    initial = WaitReturn()
    ci = replace(initial, ci_conclusion="success")
    grant = replace(ci, grant="approved")
    ready = replace(grant, ready=("task-b",))
    failed = replace(ready, error="status observation failed")
    new_head = replace(ready, head_sha="b" * 40)
    new_version = replace(new_head, state_version=2)
    new_event = replace(new_version, event_id="worker-finished")
    second_source = replace(new_event, source="worker-b")
    segments = [(24, initial), (16, ci), (16, grant), (16, ready),
                (1, failed), (7, ready), (8, new_head), (8, new_version),
                (4, new_event), (4, second_source)]
    returns = [event for count, event in segments for _ in range(count)]

    # Replay-only candidate. Comparing the full observation means a CI,
    # grant, or READY change also wakes when the producer's IDs lag.
    wake_indices = []
    for index, current in enumerate(returns):
        if current.error or index == 0 or current != returns[index - 1]:
            wake_indices.append(index)

    expected_wakes = [0, 24, 40, 56, 72, 73, 80, 88, 96, 100]
    assert wake_indices == expected_wakes
    assert len(returns) == 104
    baseline_no_new_info = len(returns) - len(expected_wakes)
    replay_no_new_info = len(set(wake_indices) - set(expected_wakes))
    assert baseline_no_new_info == 94
    assert replay_no_new_info == 0
    assert (baseline_no_new_info - replay_no_new_info) / baseline_no_new_info >= 0.30
