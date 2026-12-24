"""Building something and then testing it is engineering work, not a T0 test run (#401).

A mention of pytest used to decide the tier, so "新增輸入驗證後跑 pytest" got no
model. The correction only raises a T0 result. It never lowers a tier, and it is
not a parser for negated or mixed wording.
"""
from __future__ import annotations

import time

import pytest

from governance_tools.model_select_dispatch import classify_task_tier


@pytest.mark.parametrize("text", [
    "新增輸入驗證後跑 pytest",
    "建立匯出功能，然後執行測試",
    "加入快取後跑測試",
    "幫我新增登入頁面，完成後執行測試",
    "先跑測試，再新增輸入驗證",
    "add input validation then run pytest",
    "Add retry support and run the tests",
    "create an export module, then run the tests",
    "Please create a CSV exporter. Run pytest when done.",
    "run pytest, then add input validation", "I want to add a retry limit and run the tests",
    "Can you create a CSV exporter and run pytest?",
    # The object only starts with a Git word; it is a feature, not a commit or branch.
    "Add commit validation and run pytest", "create a branch protection check, then run the tests",
    "新增分支覆蓋率後執行測試", "建立提交檢查，然後跑測試",
])
def test_creating_something_and_testing_it_is_engineering_work(text):
    tier, reason = classify_task_tier(text)
    assert tier == "T2" and "T2" in reason
    assert classify_task_tier(text, risk_level="L2")[0] == "T3"


@pytest.mark.parametrize("text", [
    "跑 pytest", "執行測試並回報結果", "跑測試", "run the tests", "run pytest on the parser",
    "對新增的模組跑 pytest", "跑 pytest 檢查已新增的欄位", "run pytest on the added module",
    "不要新增任何檔案，只跑 pytest", "don't add anything, just run pytest", "do not create files; run the tests",
    "新增一個 commit 後跑 pytest", "建立 branch 後跑 pytest", "新增分支後執行測試",
    "先建立分支，然後跑測試", "create a new branch, then run pytest",
    "create a branch and run pytest", "create a commit then run the tests", "git add . and run pytest",
    # A name, option or path that contains the verb is not a request to create.
    "run pytest -k create", "run pytest --add-opens", "run pytest tests/create/", "run the tests for the create endpoint",
    "run pytest; never create files", "run pytest; don\u2019t add files",
    "執行測試，請勿新增檔案", "執行測試，不得新增檔案", "執行測試，不需新增檔案", "執行測試，不用新增檔案", "執行測試，無需新增檔案",
    "建立新分支後跑測試", "create a git branch then run pytest", "create commits and run pytest", "add branches, then run pytest",
    "git status", "commit sha", "提交 sha",
])
def test_a_plain_test_run_stays_deterministic(text):
    assert classify_task_tier(text)[0] == "T0"


@pytest.mark.parametrize("text,tier", [
    ("列出新增的檔案", "T1"), ("summarize the add and create commands", "T1"),
    ("新增資安檢查後跑 pytest", "T3"), ("修正 stats.py 的 bug，然後執行 pytest", "T2"),
])
def test_results_other_than_t0_do_not_change(text, tier):
    assert classify_task_tier(text)[0] == tier


def test_an_explicit_kind_still_decides():
    assert classify_task_tier("新增輸入驗證後跑 pytest", task_kind="test_run")[0] == "T0"


def test_an_unrecognized_kind_falls_back_to_the_same_text_rule():
    tier, reason = classify_task_tier("add input validation then run pytest", task_kind="feature")
    assert tier == "T2" and "unrecognized task_kind: feature" in reason


def test_long_text_is_classified_quickly():
    text = "add " + "a new the " * 20_000 + "commitment, then run pytest"
    started = time.perf_counter()
    assert classify_task_tier(text)[0] == "T2"
    assert classify_task_tier("add " * 20_000 + "run pytest")[0] == "T2"
    assert time.perf_counter() - started < 5
