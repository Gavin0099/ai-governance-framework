"""Measure classify_task_tier on real task text against .agent/model-routing.md (W04).

The fixture labels each task with the tier the written Task Routing Table
decides. Items the policy leaves open carry ``ambiguous: true`` and never count.
Items marked ``clear_violation_candidate`` are unambiguous policy cases (a CI
query, test run, arithmetic or summary routed to the wrong tier because a topic
word such as "review" or "list" won) and each has its own test. Judgment calls
(non-ambiguous items not marked as candidates) only count toward accuracy.

Only items from a real source gate: route or task text actually dispatched,
merged PR titles, issue checklists and explicit policy examples. Items whose
``source`` starts with "synthetic" are illustrations written for this corpus;
they are kept for review but never fail a test, because routing fixes must
rest on observed text.
"""

import json
from pathlib import Path

import pytest

from governance_tools.model_select_dispatch import classify_task_tier

CORPUS = json.loads(
    (Path(__file__).parent / "fixtures" / "model_select_task_corpus.json").read_text(encoding="utf-8")
)
REAL = [item for item in CORPUS if not item["source"].startswith("synthetic")]
SCORED = [item for item in REAL if not item["ambiguous"]]
CLEAR = [item for item in SCORED if item["clear_violation_candidate"]]

# Measured on the 38 real non-ambiguous items at f8e920c2: 36/38 (the two clear
# violations below). With both fixed it is 38/38; 0.97 tolerates one future miss.
ACCURACY_THRESHOLD = 0.97


def test_corpus_is_well_formed():
    assert len(CORPUS) >= 40 and len(SCORED) >= 30
    assert len({item["id"] for item in CORPUS}) == len(CORPUS)
    for item in CORPUS:
        assert item["expected_tier"] in {"T0", "T1", "T2", "T3"}
        assert item["text"] and len(item["text"]) <= 300
        assert item["source"] and item["policy_ref"]
        assert isinstance(item["ambiguous"], bool)
    assert all(not item["ambiguous"] for item in CLEAR)


def test_text_only_accuracy_on_non_ambiguous_items():
    wrong = [(item["id"], item["text"][:60], item["expected_tier"], classify_task_tier(item["text"])[0])
             for item in SCORED if classify_task_tier(item["text"])[0] != item["expected_tier"]]
    accuracy = 1 - len(wrong) / len(SCORED)
    assert accuracy >= ACCURACY_THRESHOLD, f"{accuracy:.3f} < {ACCURACY_THRESHOLD}: {wrong}"


def test_explicit_task_kind_matches_policy():
    """The kind path is already correct; guard it so a text fix cannot regress it."""
    wrong = [item["id"] for item in SCORED
             if item["expected_kind"] and classify_task_tier(item["text"], task_kind=item["expected_kind"])[0]
             != item["expected_tier"]]
    assert wrong == []


@pytest.mark.parametrize("item", CLEAR, ids=[item["id"] for item in CLEAR])
def test_clear_policy_violation(item):
    tier, reason = classify_task_tier(item["text"])
    assert tier == item["expected_tier"], f"{item['policy_ref']} | got {tier} ({reason}) for {item['text']!r}"


# Added after the W04 independent review (2026-12-10): a request that also
# asks for test writing or debugging must not fall to T0 through a new T0 term.
@pytest.mark.parametrize("text", [
    "write a test file and run the tracked test",
    "debug the failure and sum the readings",
])
def test_compound_request_with_authoring_work_is_not_t0(text):
    assert classify_task_tier(text)[0] != "T0"


@pytest.mark.parametrize("text", [
    "build a parser to sum readings",
    "add a feature to average the sensor readings",
])
def test_building_a_summing_feature_is_not_t0(text):
    assert classify_task_tier(text)[0] != "T0"
