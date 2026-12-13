"""O300 Batch 2 spec: Common Flow must run on a consumer with many tracked files.

Observed 2026-12-10 (Bookstore-Scraper, natural sample b1 run 2): the delivery
stopped before any model call with "orchestrator dispatch:
native_output_limit_exceeded". The consumer tracks 16,212 files, so
``git ls-files --stage -z`` writes 2,189,115 bytes. orchestrator_delivery._git
runs Git through model_select_dispatch._run_bounded_codex, whose output reader
caps every stream at _NATIVE_OUTPUT_LIMIT (1 MiB). That cap is meant for model
CLI output; local Git plumbing output of a large repository is not model output.

Change points (smallest)
    * model_select_dispatch._run_bounded_codex gains a keyword-only
      ``output_limit`` (default _NATIVE_OUTPUT_LIMIT, so every existing caller
      keeps 1 MiB). _read_native_output takes the limit as an optional argument
      with the same default.
    * orchestrator_delivery._git passes ``output_limit=_GIT_OUTPUT_LIMIT`` with
      ``_GIT_OUTPUT_LIMIT = 64 * 1024 * 1024`` (module constant).
    * Output above the given limit still raises ValueError("native_output_limit_exceeded").
    * No other caller, limit, timeout or Git argument changes.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from governance_tools import model_select_dispatch as dispatch
from governance_tools import orchestrator_delivery as delivery

TWO_MIB = 2 * 1024 * 1024 + 17


def _repo_with_large_blob(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    big = repo / "big.txt"
    big.write_bytes(b"x" * TWO_MIB)
    blob = subprocess.run(["git", "hash-object", "-w", "big.txt"], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()
    return repo, blob


def test_delivery_git_returns_output_larger_than_the_native_limit(tmp_path):
    repo, blob = _repo_with_large_blob(tmp_path)
    out = delivery._git(repo, "cat-file", "-p", blob)
    assert len(out) == TWO_MIB


def test_delivery_git_limit_is_64_mib():
    assert delivery._GIT_OUTPUT_LIMIT == 64 * 1024 * 1024


PRINT_TWO_MIB = [sys.executable, "-c", f"import sys; sys.stdout.write('y' * {TWO_MIB})"]


def test_bounded_codex_default_limit_still_rejects_large_output(tmp_path):
    with pytest.raises(ValueError, match="native_output_limit_exceeded"):
        dispatch._run_bounded_codex(PRINT_TWO_MIB, "", tmp_path, timeout=30)


def test_bounded_codex_accepts_large_output_with_an_explicit_limit(tmp_path):
    done = dispatch._run_bounded_codex(PRINT_TWO_MIB, "", tmp_path, timeout=30, output_limit=4 * 1024 * 1024)
    assert done.returncode == 0 and len(done.stdout) == TWO_MIB


def test_explicit_limit_is_still_enforced(tmp_path):
    with pytest.raises(ValueError, match="native_output_limit_exceeded"):
        dispatch._run_bounded_codex(PRINT_TWO_MIB, "", tmp_path, timeout=30, output_limit=1024 * 1024 + 1)
