# Commands

## Default local gate

```bash
bash scripts/run-runtime-governance.sh --mode enforce
```

## Framework root AGENTS.md instruction loading

When editing, moving, or regenerating content in the Framework's root
`AGENTS.md`, run this preflight from the Framework root after the final
edit and before committing and pushing. Rerun it after any further changes
to the file. It checks the candidate in the working tree.

```bash
python -X utf8 -m pytest -q tests/test_instruction_context_budget.py::test_framework_root_agents_fits_on_disk_and_with_crlf tests/test_instruction_context_budget.py::test_framework_critical_sections_end_before_23000_bytes tests/test_instruction_context_budget.py::test_framework_canonical_projections_end_before_23000_bytes tests/test_minimum_startup_read_set.py::test_startup_and_safety_projections_survive_the_frontloaded_byte_budget
```

The four selectors run 12 cases. They check the whole file's 32,768-byte
Codex budget on disk and with CRLF, the placement of critical sections and
canonical projections within the Framework's 23,000-byte safety margin, and
the startup heading and projection endings with both LF and CRLF.

Fix any failure before pushing. If the whole file exceeds the budget,
reduce its size. If a section or projection ends beyond the safety margin,
move it earlier or shorten the preceding text. Then rerun all 12 cases.

In [PR #497](https://github.com/Gavin0099/ai-governance-framework/pull/497),
the earlier candidate failed three cases covering the closeout projection and
the LF and CRLF startup checks. The revised candidate passed all 12. The
default local gate and required GitHub CI checks still apply to the candidate.

## Smoke-only triage

```bash
bash scripts/run-runtime-governance.sh --mode smoke
```

## Local gate with explicit contract and plan overrides

```bash
bash scripts/run-runtime-governance.sh --mode enforce --contract examples/usb-hub-contract/contract.yaml --project-root . --plan-path PLAN.md
```

## Local gate with extra pytest arguments

```bash
bash scripts/run-runtime-governance.sh --mode enforce --pytest-arg -q
```