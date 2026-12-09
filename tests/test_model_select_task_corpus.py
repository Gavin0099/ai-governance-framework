"""Measure classify_task_tier on real task text against .agent/model-routing.md (W04).

The fixture labels each task with the tier the written Task Routing Table
decides. Items the policy leaves open carry ``ambiguous: true`` and never count.
Items marked ``clear_violation_candidate`` are unambiguous policy cases (a CI
query, test run, arithmetic or summary routed to the wrong tier because a topic
word such as "review" or "list" won) and each has its own test. Judgment calls
(non-ambiguous items not marked as candidates) only count toward accuracy.
"""

import json
from pathlib import Path

import pytest

from governance_tools.model_select_dispatch import classify_task_tier

CORPUS = json.loads(
    (Path(__file__).parent / "fixtures" / "model_select_task_corpus.json").read_text(encoding="utf-8")
)
SCORED = [item for item in CORPUS if not item["ambiguous"]]
CLEAR = [item for item in SCORED if item["clear_violation_candidate"]]

# With every clear violation fixed the measured accuracy is 59/60 (one judgment
# call, cross-module design with no keyword, falls to the documented T2
# fallback). 0.95 tolerates that single call and nothing more.
ACCURACY_THRESHOLD = 0.95


def test_corpus_is_well_formed():
    assert len(CORPUS) >= 40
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
