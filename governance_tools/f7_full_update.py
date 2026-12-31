#!/usr/bin/env python3
"""
Repo-role aware F-7 full update orchestrator.

This module separates F-7 completion semantics from the older submodule pointer
backend. The first implemented non-submodule backend is the external contract
repo path exposed by pcie_g5_contract: framework lock, hooks, Copilot
instructions, and repo-specific AGENTS calibration.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from governance_tools.agents_calibration_maturity import assess_agents_calibration_maturity
from governance_tools.external_governance_submodule_updater import (
    AGENTS_CONSUMER_SECTION_WARNING_PREFIX,
    MEMORY_WORKFLOW_ROUTER_WARNING_PREFIX,
    MEMORY_WRITER_ROUTER_LINE,
    SubmoduleUpdateError,
    _require_safe_hook_mutation_authority,
    memory_writer_router_line_diagnostics,
    replace_legacy_memory_writer_router_line,
    update_governance_submodule,
)
from governance_tools.codex_session_start_wiring import (
    assess_codex_session_start,
    diagnostic_warnings as codex_session_start_warnings,
    format_stage as _format_codex_session_start_stage,
)
from governance_tools.external_repo_readiness import assess_external_repo
from governance_tools.governance_maturity_summary import (
    build_governance_maturity_summary,
    summary_to_dict as governance_maturity_summary_to_dict,
)
from governance_tools.governance_update_reporting import (
    build_ai_governance_update_result as _build_ai_governance_update_result,
    build_final_report_requirement as _build_final_report_requirement,
    build_final_report_table_required as _build_final_report_table_required,
    format_ai_governance_update_result as _format_ai_governance_update_result,
    format_final_report_requirement as _format_final_report_requirement,
    format_governance_maturity_stage as _format_governance_maturity_stage,
)
from governance_tools.hook_installer import _codex_project_doc_budget, install_governance_hooks
from governance_tools.protected_base_sync import format_protected_hash_sync
from governance_tools.update_receipt import (
    RECEIPT_RELATIVE_PATH,
    skipped_update_receipt,
    write_update_receipt,
)


COMPLETED = "completed"
PARTIALLY_UPDATED = "partially_updated"
ALREADY_CURRENT = "already_current"
BLOCKED = "blocked"
NOT_APPLICABLE = "not_applicable"
NOT_VERIFIED = "not_verified"

F7_UPDATE_BOUNDARY_MARKER = "<!-- governance:key=f7_update_boundary -->"
RESPONSE_ENVELOPE_CONTRACT_VERSION = "v0.8"
_RESPONSE_ENVELOPE_VERSION_PATTERN = re.compile(
    r"response envelope contract(?:\s+version)?\s*[:=]?\s*v?(\d+\.\d+)",
    re.IGNORECASE,
)
F7_UPDATE_BOUNDARY_BLOCK = (
    f"{F7_UPDATE_BOUNDARY_MARKER}\n"
    "- Before F-7 work, read `governance/AI_GOVERNANCE_UPDATE_PROTOCOL.md` and `governance/F7_FULL_UPDATE.md` in the installed or pinned framework.\n"
    f"- Response envelope contract version: {RESPONSE_ENVELOPE_CONTRACT_VERSION}; follow `governance/RESPONSE_ENVELOPE_CONTRACT.md`.\n"
)
F7_MEMORY_WORKFLOW_BLOCK = (
    "<!-- governance:key=memory_workflow -->\n"
    "- Before claiming completion for any change touching `memory/**`, run `python -m governance_tools.memory_workflow --check --repo .`.\n"
    "- For memory completion claims, run `python -m governance_tools.memory_workflow --check --repo . --run-guard` and report blockers before claiming DONE.\n"
    f"{MEMORY_WRITER_ROUTER_LINE}\n"
)


@dataclass
class F7Result:
    ok: bool
    mode: str
    repo_root: str
    repo_role: str
    f7_final_status: str
    stages: dict[str, Any] = field(default_factory=dict)
    changed_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    final_report_requirement: dict[str, Any] = field(default_factory=dict)
    final_report_table_required: dict[str, Any] = field(default_factory=dict)
    ai_governance_update_result: dict[str, Any] = field(default_factory=dict)
    tool_provenance: dict[str, Any] = field(default_factory=dict)
    update_receipt: dict[str, Any] = field(
        default_factory=lambda: skipped_update_receipt("not an apply path")
    )

    def __post_init__(self) -> None:
        # Set here rather than at each return so no result path can be added
        # later that reports a target without disclosing what produced it.
        if not self.tool_provenance:
            self.tool_provenance = _tool_provenance()
        if not self.final_report_requirement:
            self.final_report_requirement = _build_final_report_requirement(
                self.stages.get("governance_maturity_summary")
            )
        if not self.final_report_table_required:
            self.final_report_table_required = _build_final_report_table_required(
                self.final_report_requirement
            )
        if not self.ai_governance_update_result:
            self.ai_governance_update_result = _build_ai_governance_update_result(
                framework_update_status=_f7_framework_update_status_for_envelope(self),
                framework_update_source="f7_full_update",
                governance_maturity_summary=self.stages.get("governance_maturity_summary"),
                final_report_requirement=self.final_report_requirement,
                evidence_refs=[
                    {"field": "mode", "value": self.mode},
                    {"field": "repo_role", "value": self.repo_role},
                    {"field": "f7_final_status", "value": self.f7_final_status},
                ],
            )


def _f7_framework_update_status_for_envelope(result: F7Result) -> str:
    if result.f7_final_status == BLOCKED or not result.ok:
        return "blocked"
    if result.repo_role == "not_governed":
        return "not_submodule_consumer"
    if result.repo_role == "submodule_consumer":
        backend = result.details.get("submodule_backend")
        if isinstance(backend, dict):
            backend_envelope = backend.get("ai_governance_update_result")
            if isinstance(backend_envelope, dict):
                backend_status = backend_envelope.get("framework_update_status")
                if (
                    isinstance(backend_status, dict)
                    and backend_status.get("value") == "update_available"
                ):
                    return "update_available"
    framework_pointer = result.stages.get("framework_pointer")
    if framework_pointer in {"already_current", "updated", "not_verified"}:
        return str(framework_pointer)
    if result.mode == "apply" and result.f7_final_status in {
        COMPLETED,
        PARTIALLY_UPDATED,
        ALREADY_CURRENT,
    }:
        return "updated" if result.f7_final_status != ALREADY_CURRENT else "already_current"
    return "not_verified"


def _git(repo: Path, args: Sequence[str]) -> tuple[int, str, str]:
    repo = repo.resolve()
    completed = subprocess.run(
        ["git", "-c", f"safe.directory={repo.as_posix()}", "-C", str(repo), *args],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return completed.returncode, (completed.stdout or "").strip(), (completed.stderr or "").strip()


def _copilot_hook_post_install_errors(repo_root: Path, framework_root: Path) -> list[str]:
    """Verify the installed Copilot hooks with the validator of the target framework.

    This process imported its installer before the pointer moved, so its own code
    may predate the target. The target checkout's validator runs in a subprocess
    instead. A target too old to report the Copilot checks falls back to this
    process's validator; an unverifiable result is an error, never a pass.
    """
    completed = None
    try:
        completed = subprocess.run(
            [
                sys.executable, "-X", "utf8", "-m", "governance_tools.hook_install_validator",
                "--repo", str(repo_root), "--framework-root", str(framework_root), "--format", "json",
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=framework_root,
            check=False,
            timeout=120,
        )
        # A validator that crashed prints no JSON; that is unverified, not an
        # older validator that lacks the Copilot checks.
        checks = json.loads(completed.stdout)["checks"]
        if not isinstance(checks, dict):
            raise ValueError("validator output has no checks object")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
        detail = (completed.stderr or "").strip()[-300:] if completed is not None else ""
        return [f"copilot hooks could not be verified after install ({type(exc).__name__}: {exc}) {detail}".rstrip()]
    if "copilot_vscode_hooks_governed" not in checks:
        # The target predates the Copilot checks, or stopped early without a Git
        # hooks directory: fill them in with this process's validator, and read
        # the tracked VS Code config directly if that one stopped early too.
        from governance_tools.hook_install_validator import _vscode_hook_config_safe, validate_hook_install

        checks = {**validate_hook_install(repo_root, framework_root=framework_root).checks, **checks}
        checks.setdefault(
            "copilot_vscode_hooks_governed",
            _vscode_hook_config_safe(repo_root / ".github" / "hooks" / "ai-governance-vscode.json"),
        )
    errors = []
    if not checks["copilot_vscode_hooks_governed"]:
        errors.append(
            "migration_required: .github/hooks/ai-governance-vscode.json still registers the framework "
            "lifecycle bridge (legacy Stop -> session_end) after install"
        )
    if checks.get("copilot_session_end_hooks_present") and not checks.get("copilot_session_end_hooks_governed"):
        errors.append(
            ".github/hooks/ai-governance-copilot.json does not declare exactly the managed "
            "sessionStart/sessionEnd hooks after install"
        )
    return errors


def _assess_target_codex_session_start(repo_root: Path, framework_root: Path) -> dict[str, Any]:
    # The checkout may have replaced modules this interpreter already imported.
    # Ignore the caller's Python path and give the target its own import cache.
    script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "repo, framework = map(Path, sys.argv[1:])\n"
        "sys.path.insert(0, str(framework))\n"
        "from governance_tools.codex_session_start_wiring import assess_codex_session_start\n"
        "print(json.dumps(assess_codex_session_start(repo, framework)))\n"
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-c", script, str(repo_root), str(framework_root)],
            cwd=framework_root,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=30,
        )
        if completed.returncode:
            raise ValueError(completed.stderr.strip()[-500:] or f"exit {completed.returncode}")
        report = json.loads(completed.stdout)
        if not isinstance(report, dict) or report.get("report_only") is not True or "status" not in report:
            raise ValueError("invalid Codex wiring assessment output")
        reasons = report.get("reasons", [])
        if not isinstance(reasons, list) or not all(isinstance(reason, str) for reason in reasons):
            raise ValueError("invalid Codex wiring assessment reasons")
        return report
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {
            "report_only": True,
            "status": NOT_VERIFIED,
            "stop_wiring": NOT_VERIFIED,
            "reasons": [f"target Codex wiring assessment failed ({type(exc).__name__}): {exc}"],
            "claim_boundary": "configuration assessment unavailable",
        }


def _is_git_repo(repo: Path) -> bool:
    code, _stdout, _stderr = _git(repo, ["rev-parse", "--is-inside-work-tree"])
    return code == 0


def _has_registered_submodule(repo: Path, submodule_path: str) -> bool:
    result = _git(repo, ["submodule", "status", "--", submodule_path])
    if result[0] == 0 and bool(result[1]):
        return True

    gitmodules = repo / ".gitmodules"
    if not gitmodules.is_file():
        return False
    try:
        text = gitmodules.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    path_pattern = f"path = {submodule_path}"
    quoted_path_pattern = f'path = "{submodule_path}"'
    if path_pattern in text or quoted_path_pattern in text:
        return (repo / submodule_path).exists()

    config_result = _git(
        repo,
        ["config", "--file", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$"],
    )
    if config_result[0] != 0:
        return False
    for line in config_result[1].splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) == 2 and parts[1].strip() == submodule_path:
            return (repo / submodule_path).exists()
    return False


def _has_staged_changes(repo: Path) -> bool:
    code, stdout, _stderr = _git(repo, ["diff", "--cached", "--name-only"])
    return code != 0 or bool(stdout)


def _governance_maturity_stage(repo_root: Path, framework_root: Path | None) -> dict[str, object]:
    try:
        summary = build_governance_maturity_summary(repo_root, framework_root=framework_root)
    except Exception as exc:
        return {
            "report_only": True,
            "status": "not_available",
            "reason": f"{type(exc).__name__}: {exc}",
            "claim_boundary": "summary unavailable; no maturity claim is supported",
        }
    return governance_maturity_summary_to_dict(summary)


def _lock_consistency_value(stages: dict[str, Any]) -> str | None:
    summary = stages.get("governance_maturity_summary")
    if not isinstance(summary, dict):
        return None
    lock_consistency = summary.get("lock_consistency")
    if not isinstance(lock_consistency, dict):
        return None
    value = lock_consistency.get("value")
    return str(value) if value is not None else None


def _status_with_lock_consistency(status: str, stages: dict[str, Any]) -> str:
    if status not in {"full_update_completed", "completed", "updated", ALREADY_CURRENT}:
        return status
    lock_consistency = _lock_consistency_value(stages)
    if lock_consistency not in {None, "consistent", "not_applicable"}:
        return PARTIALLY_UPDATED
    return status


def _update_receipt_status(status: str) -> str:
    if status in {COMPLETED, "full_update_completed", "updated"}:
        return "updated"
    if status == ALREADY_CURRENT:
        return ALREADY_CURRENT
    if status == PARTIALLY_UPDATED:
        return PARTIALLY_UPDATED
    if status == BLOCKED:
        return BLOCKED
    return "not_verified"


def _status_with_instruction_context_budget(status: str, stages: dict[str, Any]) -> str:
    if status not in {COMPLETED, "full_update_completed", "updated", ALREADY_CURRENT}:
        return status
    if stages["instruction_context_budget"].get("over_budget"):
        return PARTIALLY_UPDATED
    return status


def classify_repo(repo_root: Path, submodule_path: str = "ai-governance-framework") -> str:
    repo_root = repo_root.resolve()
    if not repo_root.exists() or not _is_git_repo(repo_root):
        return "blocked"
    if _has_registered_submodule(repo_root, submodule_path):
        return "submodule_consumer"
    if submodule_path == "ai-governance-framework" and (repo_root / ".gitmodules").is_file():
        from governance_tools.external_governance_submodule_updater import _governance_submodule_paths_from_gitmodules
        if _governance_submodule_paths_from_gitmodules(repo_root):
            return "submodule_consumer"
    if (repo_root / "contract.yaml").is_file():
        return "external_contract_repo"
    if (repo_root / "governance" / "framework.lock.json").is_file() or (repo_root / "AGENTS.base.md").is_file():
        return "copy_based_consumer"
    return "not_governed"


def _copy_framework_lock(repo_root: Path, framework_root: Path) -> tuple[str, list[str], list[str]]:
    source = framework_root / "governance" / "framework.lock.json"
    target = repo_root / "governance" / "framework.lock.json"
    if not source.is_file():
        return BLOCKED, [], [f"missing framework lock template: {source}"]
    try:
        payload_obj = json.loads(source.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        return BLOCKED, [], [f"invalid framework lock template JSON: {source}: {exc}"]
    current_head = _framework_head_commit(framework_root)
    if current_head:
        payload_obj["adopted_commit"] = current_head
        payload_obj["updated_at"] = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(payload_obj, ensure_ascii=False, indent=2) + "\n"
    if target.exists() and target.read_text(encoding="utf-8-sig") == payload:
        return ALREADY_CURRENT, [], []
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(payload, encoding="utf-8")
    return "updated", [str(target)], []


def _ensure_agents_keyed_sections(repo_root: Path) -> tuple[str, list[str], list[str]]:
    agents_path = repo_root / "AGENTS.md"
    if not agents_path.is_file():
        return "missing", [], [f"missing AGENTS.md: {agents_path}"]

    before = agents_path.read_text(encoding="utf-8")
    maturity = assess_agents_calibration_maturity(repo_root)
    after = _replace_or_append_managed_bullet_block(
        before,
        marker=F7_UPDATE_BOUNDARY_MARKER,
        block=F7_UPDATE_BOUNDARY_BLOCK,
    )
    after = _remove_legacy_f7_json_validation_guidance(after)
    # Presence alone kept the legacy memory-writer line in installed consumers.
    after = replace_legacy_memory_writer_router_line(after)
    inserts: list[str] = []
    if not _memory_workflow_router_present_in_text(before):
        inserts.append(F7_MEMORY_WORKFLOW_BLOCK)

    if inserts:
        after = after.rstrip() + "\n\n" + "\n\n".join(inserts) + "\n"

    if after == before:
        return "verified", [], []
    agents_path.write_text(after, encoding="utf-8")
    if maturity.status in {"scaffold_only", "generic_filled"}:
        return "updated", [str(agents_path)], []
    return "updated_preserved_repo_rules", [str(agents_path)], []


def _response_envelope_surface_conflicts(repo_root: Path) -> list[str]:
    surfaces = (
        Path("AGENTS.md"),
        Path(".github/copilot-instructions.md"),
        Path("governance/RESPONSE_ENVELOPE_CONTRACT.md"),
    )
    conflicts: list[str] = []
    for relative_path in surfaces:
        path = repo_root / relative_path
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if relative_path.as_posix() == "governance/RESPONSE_ENVELOPE_CONTRACT.md":
            text = next(
                (
                    line
                    for line in text.splitlines()
                    if line.startswith("# Response Envelope Contract")
                ),
                "",
            )
        versions = {f"v{match}" for match in _RESPONSE_ENVELOPE_VERSION_PATTERN.findall(text)}
        for version in sorted(versions):
            if version != RESPONSE_ENVELOPE_CONTRACT_VERSION:
                conflicts.append(f"{relative_path.as_posix()}: {version}")
    return conflicts


def _instruction_context_budget(
    repo_root: Path, warnings: list[str]
) -> tuple[dict[str, Any], list[str]]:
    """Measure the final on-disk instructions in apply and dry-run modes."""
    kept = [warning for warning in warnings if not warning.startswith("codex-project-doc-budget:")]
    agents = repo_root / "AGENTS.md"
    report, final = _codex_project_doc_budget(repo_root, [str(agents)])
    if report is None:
        return {"status": NOT_VERIFIED, "reason": "AGENTS.md missing or unreadable"}, kept
    status = "over_budget" if report["over_budget"] else "warning" if report["over_budget_with_crlf"] else "verified"
    return {"status": status, **report}, kept + final


def _replace_or_append_managed_bullet_block(text: str, *, marker: str, block: str) -> str:
    lines = text.splitlines()
    block_lines = block.rstrip().splitlines()
    for index, line in enumerate(lines):
        if line.strip() != marker:
            continue
        end = index + 1
        while end < len(lines) and lines[end].startswith("- "):
            end += 1
        updated = lines[:index] + block_lines + lines[end:]
        return "\n".join(updated).rstrip() + "\n"
    return text.rstrip() + "\n\n" + block.rstrip() + "\n"


def _remove_legacy_f7_json_validation_guidance(text: str) -> str:
    lines = text.splitlines()
    kept = [
        line
        for line in lines
        if not _is_legacy_f7_json_validation_line(line)
    ]
    return "\n".join(kept).rstrip() + "\n"


def _is_legacy_f7_json_validation_line(line: str) -> bool:
    stripped = line.strip()
    return (
        stripped.startswith("- ")
        and stripped.startswith("- Validate F-7 state with ")
        and "f7_full_update" in stripped
        and "--format json" in stripped
        and "from the framework environment" in stripped
    )


_TOOL_PROVENANCE: dict[str, Any] | None = None


def _tool_provenance() -> dict[str, Any]:
    """Which checkout produced this report, sampled before anything mutates.

    Captured once per process and cached. The timing is the whole point: when
    this tool is invoked from a consumer's nested framework checkout — the
    documented form, `cd <consumer>/ai-governance-framework && python -m
    governance_tools.f7_full_update --repo ../` — `tool_root` *is* the checkout
    the updater fast-forwards. Sampling after that merge reads the new HEAD
    while the code still running in memory came from the old one, so the report
    would name a revision that did not produce it. That is the precise
    misstatement this field exists to prevent.

    `run_f7_full_update` primes this before any mutation. A bare `F7Result`
    built outside that entry point falls back to sampling at construction,
    which is correct as long as nothing has moved HEAD in between.

    Every head in this report describes the repo being updated. None of them
    describes the code doing the updating, and the two are routinely different
    checkouts — `framework_root` is the consumer's nested copy, while the tool
    runs from wherever the module was imported.

    On 2026-08-13 that gap cost a wrong conclusion: a run from a checkout four
    commits behind reported a target of `20c97b94` throughout, and the report
    gave no way to see that the code producing it predated the fix under test.

    Disclosure only. Nothing here gates or blocks: there is no general notion of
    a "required" revision to compare against, and inventing one would be a
    different decision than recording what ran.
    """
    global _TOOL_PROVENANCE
    if _TOOL_PROVENANCE is not None:
        return dict(_TOOL_PROVENANCE)
    tool_root = Path(__file__).resolve().parent.parent
    code, stdout, _stderr = _git(tool_root, ["rev-parse", "HEAD"])
    revision = stdout.strip() if code == 0 else ""
    dirty_code, dirty_out, _ = _git(tool_root, ["status", "--porcelain"])
    _TOOL_PROVENANCE = {
        "executing_root": str(tool_root),
        "executing_revision": revision or "unknown",
        "executing_worktree_dirty": bool(dirty_out.strip()) if dirty_code == 0 else None,
        "sampled": "before_any_mutation",
        "claim_boundary": (
            "identifies the checkout that produced this report, sampled before any "
            "mutation; it is not compared against any required revision"
        ),
    }
    return dict(_TOOL_PROVENANCE)


def _framework_head_commit(framework_root: Path) -> str:
    code, stdout, _stderr = _git(framework_root, ["rev-parse", "HEAD"])
    return stdout.strip() if code == 0 else ""


def _adopted_commit(readiness: Any) -> str:
    version = readiness.framework_version or {}
    raw_adopted = version.get("adopted_commit", "")
    if raw_adopted is None:
        return ""
    return str(raw_adopted).strip()


def _framework_lock_commit_current(readiness: Any, framework_root: Path) -> bool:
    current = _framework_head_commit(framework_root)
    adopted = _adopted_commit(readiness)
    return bool(current) and bool(adopted) and current == adopted


def _framework_version_diagnostics(readiness: Any, framework_root: Path) -> dict[str, Any]:
    version = readiness.framework_version or {}
    current_head = _framework_head_commit(framework_root)
    adopted_commit = str(version.get("adopted_commit", "")).strip()
    return {
        "adopted_release": version.get("adopted_release"),
        "adopted_release_current": readiness.checks.get("framework_version_current") is True,
        "adopted_commit": adopted_commit or None,
        "framework_head_commit": current_head or None,
        "adopted_commit_current": bool(current_head) and bool(adopted_commit) and current_head == adopted_commit,
        "note": "adopted_release_current only means the release is compatible/current; F-7 completion also requires adopted_commit_current.",
    }


def _agents_baseline_diagnostics(repo_root: Path) -> dict[str, Any]:
    agents_path = repo_root / "AGENTS.md"
    if not agents_path.is_file():
        return {
            "baseline_version": None,
            "baseline_version_is_framework_release": False,
            "note": "AGENTS.md is missing; no baseline marker was inspected.",
        }
    text = agents_path.read_text(encoding="utf-8", errors="replace")
    baseline_version: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if "baseline_version:" in stripped:
            baseline_version = stripped.split("baseline_version:", 1)[1].strip()
            baseline_version = baseline_version.strip("-").strip()
            if baseline_version.endswith("-->"):
                baseline_version = baseline_version[:-3].strip()
            break
    return {
        "baseline_version": baseline_version,
        "baseline_version_is_framework_release": False,
        "note": "AGENTS baseline_version describes the AGENTS baseline surface, not the adopted AI Governance Framework release.",
    }


def _uncommitted_governance_surfaces(repo_root: Path) -> list[str]:
    status_args = [
        "status",
        "--short",
        "--",
        "AGENTS.md",
        "AGENTS.base.md",
        "contract.yaml",
        "governance",
        ".github",
        ".governance",
        ".governance-payload-config.yaml",
        "memory",
    ]
    code, stdout, _stderr = _git(repo_root, status_args)
    if code != 0 or not stdout:
        return []
    return [line.strip() for line in stdout.splitlines() if line.strip()]


F7_GOVERNANCE_ALLOWLIST = (
    ".github/copilot-instructions.md",
    ".github/hooks/session-end.json",
    ".github/workflows/governance-drift.yml",
    ".governance-payload-config.yaml",
    ".governance/baseline.yaml",
    ".governance/expected_dirty.json",
    ".governance/version_manifest.yaml",
    "AGENTS.base.md",
    "AGENTS.md",
    "contract.yaml",
    "governance/",
    "memory/01_active_task.md",
    "memory/02_tech_stack.md",
    "memory/03_knowledge_base.md",
    "memory/04_review_log.md",
)


def _status_entries(repo_root: Path) -> list[tuple[str, str]]:
    code, stdout, _stderr = _git(repo_root, ["status", "--porcelain=v1"])
    if code != 0 or not stdout:
        return []
    entries: list[tuple[str, str]] = []
    for raw in stdout.splitlines():
        if not raw.strip():
            continue
        status = raw[:2]
        path = raw[3:] if len(raw) > 3 else ""
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        entries.append((status, path.replace("\\", "/")))
    return entries


def _path_matches_allowlist(path: str) -> bool:
    normalized = path.replace("\\", "/")
    for allowed in F7_GOVERNANCE_ALLOWLIST:
        if allowed.endswith("/"):
            if normalized.startswith(allowed):
                return True
        elif normalized == allowed:
            return True
    return False


def _classify_non_allowlisted_dirty(path: str) -> str:
    normalized = path.replace("\\", "/")
    if normalized in {"CMakeLists.txt"} or normalized.startswith(("Source/", "SubModule/", "cmake/", "CMakePresets")):
        return "product_build_or_submodule"
    if normalized.startswith(("artifacts/", "winbuild/", ".claude/", ".gemini/", ".tmp", "_pytest_tmp")):
        return "generated_or_local_runtime"
    if normalized.startswith("memory/"):
        return "memory_review_required"
    return "outside_f7_allowlist"


def _f7_remediation_plan(repo_root: Path) -> dict[str, Any]:
    entries = _status_entries(repo_root)
    allowlisted_dirty: list[str] = []
    excluded: dict[str, list[str]] = {
        "product_build_or_submodule": [],
        "generated_or_local_runtime": [],
        "memory_review_required": [],
        "outside_f7_allowlist": [],
    }
    for status, path in entries:
        rendered = f"{status} {path}".strip()
        if _path_matches_allowlist(path):
            allowlisted_dirty.append(rendered)
        else:
            excluded[_classify_non_allowlisted_dirty(path)].append(rendered)

    excluded_non_empty = {key: value for key, value in excluded.items() if value}
    strategy = "direct_apply_possible"
    if excluded_non_empty:
        strategy = "clean_worktree_recommended"
    elif allowlisted_dirty:
        strategy = "review_existing_governance_diff_before_apply"

    return {
        "mode": "read_only_plan",
        "strategy": strategy,
        "governance_allowlist": list(F7_GOVERNANCE_ALLOWLIST),
        "allowlisted_dirty": sorted(allowlisted_dirty),
        "excluded_dirty_scopes": {key: sorted(value) for key, value in excluded_non_empty.items()},
        "non_goals": [
            "do not commit product/build/submodule changes as F-7 adoption",
            "do not delete generated artifacts during F-7 apply",
            "do not claim full_update_completed until repo-role-specific required stages verify",
        ],
        "claim_ceiling": (
            "This plan classifies safe F-7 governance surfaces only; it does not update, "
            "commit, push, or prove fleet adoption."
        ),
    }


MEMORY_WORKFLOW_MARKER = "<!-- governance:key=memory_workflow -->"


def _memory_workflow_router_present_in_text(text: str) -> bool:
    """One question — is the router here — with one answer for writer and report.

    These had drifted apart. The stage report called the router present on
    content; the writer keyed only on the managed marker. A router installed by
    hand, or by a framework version predating the marker, satisfies the report
    and not the writer, so every apply appended another copy while reporting the
    stage `verified`. Routing them through one predicate is what keeps a future
    tightening of the content test from re-opening the same gap on one side.

    The earlier guard was `"memory_workflow" not in text` — the bare word, with
    no `memory/**` — which matched any passing mention and made the block
    unreachable for repos that merely referred to the tool.
    """
    if MEMORY_WORKFLOW_MARKER in text:
        return True
    return "memory_workflow" in text and "memory/**" in text


def _agents_memory_workflow_router_present(repo_root: Path) -> bool:
    agents_path = repo_root / "AGENTS.md"
    if not agents_path.is_file():
        return False
    return _memory_workflow_router_present_in_text(
        agents_path.read_text(encoding="utf-8", errors="replace")
    )


def _resolve_hook_dir(repo_root: Path) -> Path:
    dot_git = repo_root / ".git"
    if dot_git.is_dir():
        return dot_git / "hooks"
    if dot_git.is_file():
        code, stdout, _stderr = _git(repo_root, ["rev-parse", "--git-common-dir"])
        common_dir = stdout.strip()
        if code == 0 and common_dir:
            common_path = Path(common_dir)
            if not common_path.is_absolute():
                common_path = repo_root / common_path
            return common_path.resolve() / "hooks"
    return dot_git / "hooks"


def _pre_commit_memory_workflow_advisory_present(repo_root: Path) -> bool:
    hook_path = _resolve_hook_dir(repo_root) / "pre-commit"
    if not hook_path.is_file():
        return False
    text = hook_path.read_text(encoding="utf-8", errors="replace")
    return "memory_workflow" in text and "MEMORY_WORKFLOW_TOOL" in text


def _external_f7_completed(readiness: Any, repo_root: Path, framework_root: Path) -> bool:
    checks = readiness.checks
    agents = readiness.agents_calibration or {}
    hooks = readiness.hooks or {}
    hook_checks = hooks.get("checks") or {}
    return all(
        [
            checks.get("hooks_ready") is True,
            checks.get("framework_version_known") is True,
            checks.get("framework_version_current") is True,
            checks.get("framework_source_canonical") is True,
            hook_checks.get("copilot_instructions_governed") is True,
            agents.get("status") not in {"scaffold_only", "generic_filled", None},
            _framework_lock_commit_current(readiness, framework_root),
            _agents_memory_workflow_router_present(repo_root),
            _pre_commit_memory_workflow_advisory_present(repo_root),
            not _response_envelope_surface_conflicts(repo_root),
        ]
    )


def _status_from_external_readiness(readiness: Any, repo_root: Path, framework_root: Path) -> str:
    if readiness.errors:
        return BLOCKED
    return COMPLETED if _external_f7_completed(readiness, repo_root, framework_root) else PARTIALLY_UPDATED


def _install_f7_hooks(
    repo_root: Path, framework_root: Path, codex_lifecycle: bool, *, backed_up_by_caller=frozenset(),
):
    options: dict[str, Any] = {"codex_lifecycle": True} if codex_lifecycle else {}
    if backed_up_by_caller:
        options["backed_up_by_caller"] = backed_up_by_caller
    return install_governance_hooks(repo_root, framework_root, **options)


def _run_external_contract_backend(
    repo_root: Path, framework_root: Path, apply: bool, *, codex_lifecycle: bool = False,
) -> F7Result:
    before = assess_external_repo(repo_root, framework_root=framework_root)
    changed: list[str] = []
    errors: list[str] = []
    stages: dict[str, Any] = {
        "framework_pointer": NOT_APPLICABLE,
        "repo_local_instruction": NOT_VERIFIED,
        "memory_writer_coverage": NOT_VERIFIED,
        "hook_validator_enforcement": "verified" if before.checks.get("hooks_ready") else "missing",
        "existing_memory_normalization": NOT_VERIFIED,
        "framework_lock": "verified" if before.checks.get("framework_version_known") else "missing",
        "framework_lock_commit": "verified" if _framework_lock_commit_current(before, framework_root) else NOT_VERIFIED,
        "agents_calibration": (before.agents_calibration or {}).get("status", NOT_VERIFIED),
        "memory_workflow_router": "verified" if _agents_memory_workflow_router_present(repo_root) else NOT_VERIFIED,
        "memory_workflow_hook_advisory": "verified" if _pre_commit_memory_workflow_advisory_present(repo_root) else NOT_VERIFIED,
        "response_envelope_surface": NOT_VERIFIED,
    }

    hook_backups: list[str] = []
    hook_warnings: list[str] = []
    if apply:
        status, lock_changed, lock_errors = _copy_framework_lock(repo_root, framework_root)
        stages["framework_lock"] = status
        changed.extend(lock_changed)
        errors.extend(lock_errors)

        hook_result = _install_f7_hooks(repo_root, framework_root, codex_lifecycle)
        # Failure is decided before progress: a partial install writes some hooks
        # and still fails, and reporting that as `updated` next to an overall
        # `blocked` status would be contradictory evidence.
        stages["hook_validator_enforcement"] = (
            BLOCKED
            if not hook_result.ok
            else "updated"
            if hook_result.changed_files
            else "verified"
        )
        changed.extend(hook_result.changed_files)
        errors.extend(hook_result.errors)
        # Backups are the only record of content this install replaced. Dropping
        # them here would leave a consumer unable to tell from the F-7 report that
        # any of their own instruction content was moved aside.
        hook_backups.extend(hook_result.backups)
        hook_warnings.extend(hook_result.warnings)

        agents_status, agents_changed, agents_errors = _ensure_agents_keyed_sections(repo_root)
        stages["agents_calibration"] = agents_status
        changed.extend(agents_changed)
        errors.extend(agents_errors)
        # Report-only: an edited memory-writer router line is left as the consumer wrote it.
        agents_path = repo_root / "AGENTS.md"
        if agents_path.is_file():
            hook_warnings.extend(
                memory_writer_router_line_diagnostics(agents_path.read_text(encoding="utf-8", errors="replace"))
            )

    after = assess_external_repo(repo_root, framework_root=framework_root)
    stages["framework_lock_commit"] = "verified" if _framework_lock_commit_current(after, framework_root) else NOT_VERIFIED
    stages["memory_workflow_router"] = "verified" if _agents_memory_workflow_router_present(repo_root) else NOT_VERIFIED
    stages["memory_workflow_hook_advisory"] = "verified" if _pre_commit_memory_workflow_advisory_present(repo_root) else NOT_VERIFIED
    response_envelope_conflicts = _response_envelope_surface_conflicts(repo_root)
    stages["response_envelope_surface"] = "conflict" if response_envelope_conflicts else "verified"
    stages["governance_maturity_summary"] = _governance_maturity_stage(repo_root, framework_root)
    # Report-only (#288): F-7 never installs the Codex identity hook; it says
    # whether one is needed and how to add it with the owner's approval.
    stages["codex_session_start"] = assess_codex_session_start(repo_root, framework_root)
    stages["instruction_context_budget"], hook_warnings = _instruction_context_budget(repo_root, hook_warnings)
    final_status = _status_with_instruction_context_budget(
        _status_from_external_readiness(after, repo_root, framework_root), stages
    )
    if errors:
        final_status = BLOCKED
    diagnostics = _framework_version_diagnostics(after, framework_root)
    governance_surface_status = _uncommitted_governance_surfaces(repo_root)
    remediation_plan = _f7_remediation_plan(repo_root)
    warnings = list(after.warnings)
    for backup in hook_backups:
        warnings.append(
            f"f7-diagnostic: install replaced existing content and kept a backup at {backup}; "
            "review it before discarding — repository-specific instructions may live there"
        )
    warnings.extend(f"f7-diagnostic: {warning}" for warning in hook_warnings)
    warnings.extend(
        f"f7-diagnostic: {warning}" for warning in codex_session_start_warnings(stages["codex_session_start"])
    )
    if diagnostics["adopted_release_current"] and not diagnostics["adopted_commit_current"]:
        warnings.append(
            "f7-diagnostic: adopted_release is current but adopted_commit does not match framework HEAD; "
            "release-current is not F-7 completion"
        )
    if response_envelope_conflicts:
        warnings.append(
            "f7-diagnostic: response envelope contract versions conflict across instruction surfaces; "
            "review legacy instructions before claiming full update"
        )
    if governance_surface_status:
        warnings.append(
            "f7-diagnostic: uncommitted governance surfaces are present; treat as rollout scope until reviewed/committed"
        )
    if remediation_plan["excluded_dirty_scopes"]:
        warnings.append(
            "f7-diagnostic: non-governance dirty scopes are present; use a clean worktree before F-7 apply/remediation"
        )
    update_receipt = skipped_update_receipt("dry_run")
    if apply:
        update_receipt = write_update_receipt(
            tool="f7_full_update",
            repo_root=repo_root,
            framework_root=framework_root,
            framework_before=_adopted_commit(before) or None,
            framework_after=_framework_head_commit(framework_root) or None,
            update_status=_update_receipt_status(final_status),
            warnings=warnings,
        )
        changed.append(RECEIPT_RELATIVE_PATH)

    return F7Result(
        ok=final_status in {COMPLETED, ALREADY_CURRENT, PARTIALLY_UPDATED},
        mode="apply" if apply else "dry_run",
        repo_root=str(repo_root.resolve()),
        repo_role="external_contract_repo",
        f7_final_status=final_status,
        stages=stages,
        changed_files=sorted(set(changed)),
        errors=errors,
        warnings=warnings,
        details={
            "readiness_ready": after.ready,
            "strict_external_f7_completed": _external_f7_completed(after, repo_root, framework_root),
            "checks": after.checks,
            "agents_calibration": after.agents_calibration,
            "hooks": after.hooks,
            "framework_version": after.framework_version,
            "framework_version_diagnostics": diagnostics,
            "agents_baseline_diagnostics": _agents_baseline_diagnostics(repo_root),
            "response_envelope_conflicts": response_envelope_conflicts,
            "uncommitted_governance_surfaces": governance_surface_status,
            "remediation_plan": remediation_plan,
            "framework_head_commit": _framework_head_commit(framework_root),
            "memory_workflow_router_present": _agents_memory_workflow_router_present(repo_root),
            "memory_workflow_hook_advisory_present": _pre_commit_memory_workflow_advisory_present(repo_root),
            "update_receipt": update_receipt,
        },
        update_receipt=update_receipt,
    )


def _backup_agents_before_apply(repo_root: Path) -> Path | None:
    """Copy AGENTS.md aside before the submodule apply writes anything.

    The updater rewrites AGENTS.md before the hook installer runs, so the
    installer's own backup only ever held the refreshed file, never the text
    the refresh replaced. Never overwrites an earlier backup.
    """
    agents = repo_root / "AGENTS.md"
    if not agents.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = agents.with_name(f"AGENTS.md.bak.{stamp}")
    counter = 1
    while backup.exists():
        backup = agents.with_name(f"AGENTS.md.bak.{stamp}-{counter}")
        counter += 1
    shutil.copy2(agents, backup)
    return backup


def _settle_agents_backup(repo_root: Path, backup: Path | None) -> tuple[str | None, list[str]]:
    """Keep the pre-apply backup only when the apply changed AGENTS.md.

    An unchanged file needs no recovery copy; leaving one behind on every run
    would make each no-op apply dirty the consumer tree.
    """
    if backup is None:
        return None, []
    agents = repo_root / "AGENTS.md"
    try:
        unchanged = agents.is_file() and agents.read_bytes() == backup.read_bytes()
    except OSError:
        unchanged = False
    if not unchanged:
        return str(backup), []
    try:
        backup.unlink()
    except OSError as exc:
        return str(backup), [
            f"f7-diagnostic: AGENTS.md did not change, but its unused backup {backup} "
            f"could not be removed ({type(exc).__name__}: {exc})"
        ]
    return None, []


def _run_f7_full_update(
    *,
    repo_root: Path,
    framework_root: Path,
    apply: bool = False,
    submodule_path: str = "ai-governance-framework",
    target_ref: str | None = None,
    fetch_remote: str = "origin",
    fetch_ref: str = "main",
    codex_lifecycle: bool = False,
    expected_target: str | None = None,
) -> F7Result:
    # First statement, deliberately. Once the updater fast-forwards, the tool's
    # own checkout may no longer be the one whose code is running.
    _tool_provenance()
    repo_root = repo_root.resolve()
    framework_root = framework_root.resolve()
    role = classify_repo(repo_root, submodule_path=submodule_path)

    if role == "blocked":
        return F7Result(
            ok=False,
            mode="apply" if apply else "dry_run",
            repo_root=str(repo_root),
            repo_role=role,
            f7_final_status=BLOCKED,
            stages={
                "governance_maturity_summary": _governance_maturity_stage(
                    repo_root, framework_root
                )
            },
            errors=[f"not a usable git repo: {repo_root}"],
        )
    apply_warnings: list[str] = []
    try:
        _require_safe_hook_mutation_authority(repo_root)
    except SubmoduleUpdateError as exc:
        if apply:
            # Both backends can install common-directory hooks. Refuse before
            # either can fetch, copy instructions, install hooks or write a receipt.
            return F7Result(
                ok=False,
                mode="apply",
                repo_root=str(repo_root),
                repo_role=role,
                f7_final_status=BLOCKED,
                stages={
                    "framework_pointer": (
                        NOT_APPLICABLE if role == "external_contract_repo" else BLOCKED
                    ),
                    "hook_validator_enforcement": BLOCKED,
                    "governance_maturity_summary": _governance_maturity_stage(
                        repo_root, framework_root
                    ),
                },
                errors=[str(exc)],
                update_receipt=skipped_update_receipt(
                    "linked worktree apply blocked before any writes"
                ),
            )
        apply_warnings.append(f"f7-diagnostic: {exc}")
    # Submodule consumers have their own pre-mutation staged-scope guard. Let
    # that backend produce its structured blocked result so dry-run reporting
    # still includes the report-only maturity summary and adoption table.
    # Other repo roles keep the orchestrator-level guard below.
    if _has_staged_changes(repo_root) and role != "submodule_consumer":
        return F7Result(
            ok=False,
            mode="apply" if apply else "dry_run",
            repo_root=str(repo_root),
            repo_role=role,
            f7_final_status=BLOCKED,
            stages={
                "governance_maturity_summary": _governance_maturity_stage(
                    repo_root, framework_root
                )
            },
            errors=["repo has pre-existing staged changes; refusing to mix F-7 scope"],
            warnings=apply_warnings,
        )
    if role == "submodule_consumer":
        agents_backup: Path | None = None
        if apply:
            try:
                agents_backup = _backup_agents_before_apply(repo_root)
            except OSError as exc:
                # No recovery copy, no rewrite: refuse before the first write.
                return F7Result(
                    ok=False,
                    mode="apply",
                    repo_root=str(repo_root),
                    repo_role=role,
                    f7_final_status=BLOCKED,
                    stages={
                        "governance_maturity_summary": _governance_maturity_stage(
                            repo_root, framework_root
                        )
                    },
                    errors=[
                        "could not back up AGENTS.md before apply "
                        f"({type(exc).__name__}: {exc}); nothing was changed"
                    ],
                    warnings=apply_warnings,
                    update_receipt=skipped_update_receipt(
                        "AGENTS.md backup failed before any writes"
                    ),
                )
        try:
            result = update_governance_submodule(
                repo=repo_root,
                submodule_path=submodule_path,
                target_ref=target_ref,
                fetch_remote=fetch_remote,
                fetch_ref=fetch_ref,
                dry_run=not apply,
                **({"expected_target": expected_target} if expected_target else {}),
                stage=False,
                commit=False,
            )
            stages = dict(result.full_update_stage_report)

            # A submodule consumer used to stop at the pointer, lock and receipt.
            # install_governance_hooks was only reachable from the external-contract
            # backend, so the instruction surfaces every agent reads at session start
            # were never deployed to this repo role — the consumer had to run the
            # installer by hand, or go without. F-7 claims to refresh repo-local
            # governance instructions; for half its consumers it did not.
            surface_changed: list[str] = []
            surface_backups: list[str] = []
            surface_warnings: list[str] = []
            updater_blocked = apply and not (result.ok and not result.errors)
            if updater_blocked:
                # Fail-closed has to mean closed. The updater refuses to touch a repo
                # whose governance surfaces carry uncommitted changes it did not
                # make; installing anyway writes precisely those surfaces, so the run
                # reports `blocked` after having already changed files on disk.
                stages["hook_validator_enforcement"] = BLOCKED
            elif apply:
                hook_result = _install_f7_hooks(
                    repo_root, repo_root / submodule_path, codex_lifecycle,
                    backed_up_by_caller=frozenset({"AGENTS.md"}) if agents_backup else frozenset(),
                )
                # Install success is not hook safety: the installer that ran may be
                # older than the target, so the target's validator has the last word.
                post_install_errors = (
                    _copilot_hook_post_install_errors(repo_root, repo_root / submodule_path)
                    if hook_result.ok
                    else []
                )
                stages["hook_validator_enforcement"] = (
                    BLOCKED
                    if not hook_result.ok or post_install_errors
                    else "updated"
                    if hook_result.changed_files
                    else "verified"
                )
                surface_changed.extend(hook_result.changed_files)
                surface_backups.extend(hook_result.backups)
                surface_warnings.extend(hook_result.warnings)
                result.errors.extend(hook_result.errors)
                result.errors.extend(post_install_errors)
        finally:
            agents_backup_kept, agents_backup_warnings = _settle_agents_backup(repo_root, agents_backup)

        stages["governance_maturity_summary"] = _governance_maturity_stage(repo_root, repo_root / submodule_path)
        # Report-only (#288), as on the external path: status and ok ignore it.
        if apply:
            codex_report = _assess_target_codex_session_start(repo_root, repo_root / submodule_path)
            stages["codex_session_start"] = codex_report
            if codex_report["status"] == NOT_VERIFIED:
                surface_warnings.extend(codex_report.get("reasons", []))
        else:
            stages["codex_session_start"] = assess_codex_session_start(repo_root, repo_root / submodule_path)
        stages["instruction_context_budget"], surface_warnings = _instruction_context_budget(repo_root, surface_warnings)
        final_status = _status_with_instruction_context_budget(
            _status_with_lock_consistency(
                result.full_update_stage_report.get("final_status", NOT_VERIFIED), stages
            ), stages,
        )
        if stages.get("hook_validator_enforcement") == BLOCKED:
            final_status = BLOCKED
        update_receipt = result.update_receipt
        written = update_receipt.get("receipt") if update_receipt.get("status") == "written" else None
        if (
            apply
            and final_status in {BLOCKED, PARTIALLY_UPDATED}
            and isinstance(written, dict)
            and written.get("update_status") in {"updated", ALREADY_CURRENT}
        ):
            # The backend receipt predates the final surface checks. Preserve
            # their blocked or partial result instead of leaving success behind.
            try:
                update_receipt = write_update_receipt(
                    tool="f7_full_update",
                    repo_root=repo_root,
                    framework_root=repo_root / submodule_path,
                    framework_before=written.get("framework_before"),
                    framework_after=written.get("framework_after"),
                    update_status=final_status,
                    remote_evidence=written.get("remote_evidence"),
                    warnings=list(result.errors) + surface_warnings,
                )
            except OSError as exc:
                result.errors.append(
                    "update receipt still records a successful update and could not be "
                    f"rewritten ({type(exc).__name__}: {exc}); do not rely on it"
                )
        changed_files = list(result.staged_files) + surface_changed
        # F-J: the controlled AGENTS.base.md replacement is reported as its own
        # item; the files it wrote are named here too, never hidden.
        protected_sync = (result.full_update_stage_report.get("details") or {}).get(
            "protected_hash_sync"
        ) or {}
        changed_files.extend(protected_sync.get("changed_files") or [])
        if update_receipt.get("status") == "written":
            changed_files.append(str(update_receipt.get("path", RECEIPT_RELATIVE_PATH)))
        warnings = []
        if agents_backup_kept:
            warnings.append(
                "f7-diagnostic: AGENTS.md changed during this apply; F-7 kept a backup at "
                f"{agents_backup_kept}, taken before its first write; review it before "
                "discarding — repository-specific instructions may live there"
            )
        warnings.extend(agents_backup_warnings)
        warnings.extend(
            f"f7-diagnostic: install replaced existing content and kept a backup at {backup}; "
            "review it before discarding — repository-specific instructions may live there"
            for backup in surface_backups
        )
        warnings.extend(apply_warnings)
        # Report-only: the updater's router-line diagnostics and kept consumer
        # sections would otherwise stay buried in the stage report details;
        # status and ok are already decided.
        repo_local_report = (
            (result.full_update_stage_report.get("details") or {}).get("repo_local_instruction") or {}
        )
        surface_warnings.extend(
            warning
            for warning in repo_local_report.get("warnings", [])
            if warning.startswith(
                (MEMORY_WORKFLOW_ROUTER_WARNING_PREFIX, AGENTS_CONSUMER_SECTION_WARNING_PREFIX)
            )
        )
        warnings.extend(f"f7-diagnostic: {warning}" for warning in surface_warnings)
        warnings.extend(
            f"f7-diagnostic: {warning}" for warning in codex_session_start_warnings(stages["codex_session_start"])
        )
        return F7Result(
            ok=result.ok and not result.errors,
            mode=result.mode,
            repo_root=str(repo_root),
            repo_role=role,
            f7_final_status=final_status,
            stages=stages,
            changed_files=sorted(set(changed_files)),
            errors=result.errors,
            warnings=warnings,
            details={
                "submodule_backend": asdict(result),
                **({"agents_pre_apply_backup": agents_backup_kept} if agents_backup_kept else {}),
            },
            update_receipt=update_receipt,
        )
    if role == "external_contract_repo":
        options = {"codex_lifecycle": True} if codex_lifecycle else {}
        result = _run_external_contract_backend(repo_root, framework_root, apply=apply, **options)
        result.warnings.extend(apply_warnings)
        return result
    return F7Result(
        ok=False,
        mode="apply" if apply else "dry_run",
        repo_root=str(repo_root),
        repo_role=role,
        f7_final_status=NOT_APPLICABLE if role == "not_governed" else NOT_VERIFIED,
        stages={
            "framework_pointer": NOT_APPLICABLE,
            "governance_maturity_summary": _governance_maturity_stage(repo_root, framework_root),
        },
        errors=[f"no F-7 apply backend for repo role: {role}"],
        warnings=apply_warnings,
    )


def run_f7_full_update(
    *,
    repo_root: Path,
    framework_root: Path,
    apply: bool = False,
    submodule_path: str = "ai-governance-framework",
    target_ref: str | None = None,
    fetch_remote: str = "origin",
    fetch_ref: str = "main",
    precheck_observer: Callable[[dict[str, Any]], None] | None = None,
    precheck_scratch_dir: Path | None = None,
    expected_target: str | None = None,
    codex_lifecycle: bool = False,
) -> F7Result:
    """Report instruction compatibility before either backend can mutate the repo."""
    _tool_provenance()
    from governance_tools.consumer_upgrade_precheck import predict_instruction_upgrade

    repo_root = repo_root.resolve()
    framework_root = framework_root.resolve()
    role = classify_repo(repo_root, submodule_path=submodule_path)
    source = framework_root
    selected_ref = None
    resolution_error = None
    if role == "submodule_consumer":
        try:
            # Discovery is read-only and follows the backend's path authority.
            from governance_tools.external_governance_submodule_updater import (
                _resolve_submodule_path, _resolve_target_head, _require_initialized_git_checkout,
            )

            resolved_path = _resolve_submodule_path(repo_root, submodule_path)
            submodule_path = resolved_path
            source = repo_root / resolved_path
            _require_initialized_git_checkout(source)
            selected_ref, _source = _resolve_target_head(
                source, target_ref=target_ref or f"{fetch_remote}/{fetch_ref}",
                explicit_target=target_ref is not None, fetch_remote=fetch_remote,
                fetch_ref=fetch_ref, dry_run=True,
            )
        except (SubmoduleUpdateError, OSError) as exc:
            resolution_error = str(exc)
    precheck = predict_instruction_upgrade(
        repo_root, source, repo_role=role, target_ref=selected_ref,
        scratch_dir=precheck_scratch_dir,
    )
    if selected_ref and not precheck.get("source_revision") and not resolution_error:
        # A consumer may not have fetched this target yet, while the checkout
        # running F-7 already has it. The exact selected commit is the authority;
        # use its objects without fetching into or modifying the consumer.
        for candidate in dict.fromkeys((framework_root, Path(__file__).resolve().parent.parent)):
            if candidate == source:
                continue
            alternate = predict_instruction_upgrade(
                repo_root, candidate, repo_role=role, target_ref=selected_ref,
                scratch_dir=precheck_scratch_dir,
            )
            if alternate.get("source_revision") == selected_ref:
                precheck = alternate
                break
    if resolution_error:
        precheck.update(status=NOT_VERIFIED, predicted=None)
        precheck.pop("drift_check_will_fail", None)
        precheck["errors"].append(resolution_error)
    if precheck_observer is not None:
        precheck_observer(precheck)
    result = _run_f7_full_update(
        repo_root=repo_root, framework_root=framework_root, apply=apply,
        submodule_path=submodule_path, target_ref=target_ref,
        fetch_remote=fetch_remote, fetch_ref=fetch_ref, codex_lifecycle=codex_lifecycle,
        **({"expected_target": expected_target} if expected_target else {}),
    )
    backend = result.details.get("submodule_backend", {})
    actual_target = backend.get("target_head") if isinstance(backend, dict) else None
    if selected_ref and actual_target and selected_ref != actual_target:
        # The remote may advance between read-only selection and backend fetch.
        # Keep the original observation; never pass it off as the applied target.
        precheck["status"] = NOT_VERIFIED
        precheck["errors"].append("the backend selected a different target after precheck; prediction does not describe that target")
        precheck["actual_target"] = actual_target
        precheck.pop("drift_check_will_fail", None)
    result.stages["instruction_budget_precheck"] = precheck
    # Disclosure only: completion, lock consistency and receipt status have
    # already been decided. A missing first-import lock is not an update stage.
    lock_path = repo_root / "governance" / "framework.lock.json"
    if result.repo_role == "submodule_consumer" and not lock_path.exists():
        reported_path = (
            backend.get("submodule_path") or submodule_path
            if isinstance(backend, dict) else submodule_path
        )
        result.warnings.append(
            f"f7-diagnostic: formal-closeout prerequisite missing: {lock_path.as_posix()}; "
            "formal closeout preparation requires a tracked, clean regular file with "
            "adopted_commit matching the consumer index gitlink; "
            "update-stage completion does not establish formal-closeout eligibility. "
            "Manual repair (add and commit): "
            f"{reported_path}/docs/ai-governance-first-import-sop.md#submodule-framework-lock"
        )
    return result


def format_human(result: F7Result) -> str:
    lines = [
        "[f7_full_update]",
        f"ok={result.ok}",
        f"mode={result.mode}",
        f"repo_role={result.repo_role}",
        f"f7_final_status={result.f7_final_status}",
        f"repo_root={result.repo_root}",
        f"produced_by_revision={result.tool_provenance.get('executing_revision', 'unknown')}",
        f"produced_by_root={result.tool_provenance.get('executing_root', 'unknown')}",
        f"produced_by_worktree_dirty={result.tool_provenance.get('executing_worktree_dirty')}",
        f"produced_by_sampled={result.tool_provenance.get('sampled', '-')}",
        # The reason this block is printed at all is that a human will not open
        # the JSON. That applies to the limit on what it means as much as to the
        # value itself.
        f"produced_by_claim_boundary={result.tool_provenance.get('claim_boundary', '-')}",
        "[human_readable_update_summary]",
        (
            "F-7 full update workflow means the complete AI Governance update flow: "
            "update the framework pointer, refresh repo-local governance instructions, "
            "check memory-writer coverage, check local hook/validator coverage, check "
            "existing memory normalization status, and show the adoption status summary."
        ),
        f"Current result: {result.f7_final_status}.",
        (
            "Changed files reported by this run: "
            + (", ".join(result.changed_files) if result.changed_files else "none")
        ),
        f"Update receipt status: {result.update_receipt.get('status', '-')}.",
        f"Update receipt path: {result.update_receipt.get('path', '-')}.",
        f"Update receipt staged: {result.update_receipt.get('staged', False)}.",
        (
            "Important boundary: this report explains visible update/adoption surfaces; "
            "it does not prove runtime enforcement or full governance correctness."
        ),
    ]
    budget = result.stages.get("instruction_context_budget", {})
    if budget.get("over_budget"):
        lines.append(
            f"AGENTS.md exceeds Codex's {budget['budget_bytes']}-byte budget on disk; "
            "trailing instructions will be truncated, so this is not a complete update."
        )
    elif budget.get("over_budget_with_crlf"):
        lines.append("AGENTS.md fits on disk, but converting it to CRLF would exceed Codex's budget (warning only).")
    if result.stages:
        lines.append("[stages]")
        for key in sorted(result.stages):
            if key == "governance_maturity_summary":
                lines.extend(_format_governance_maturity_stage(result.stages[key]))
            elif key == "codex_session_start":
                lines.extend(_format_codex_session_start_stage(result.stages[key]))
            elif key == "instruction_budget_precheck":
                from governance_tools.consumer_upgrade_precheck import format_prediction

                lines.extend(format_prediction(result.stages[key]))
            else:
                lines.append(f"{key}={result.stages[key]}")
        details = result.stages.get("details")
        if isinstance(details, dict) and details.get("protected_hash_sync"):
            lines.extend(format_protected_hash_sync(details["protected_hash_sync"]))
    lines.extend(_format_ai_governance_update_result(result.ai_governance_update_result))
    lines.extend(_format_final_report_requirement(result.final_report_requirement))
    if result.changed_files:
        lines.append("[changed_files]")
        lines.extend(result.changed_files)
    if result.errors:
        lines.append("[errors]")
        lines.extend(result.errors)
    if result.warnings:
        lines.append("[warnings]")
        lines.extend(result.warnings)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, runtime_authority=None) -> int:
    from governance_tools.consumer_upgrade_precheck import format_prediction

    parser = argparse.ArgumentParser(description="Run repo-role aware F-7 full update.")
    parser.add_argument("--repo", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--request", action="append", help="Exact AGF product update or read-only status request")
    mode.add_argument("--adopt-all", action="store_true", help="Reconcile all authorized targets after F-7")
    mode.add_argument("--status", action="store_true", help="Inspect this worktree without fetching or installing")
    parser.add_argument("--authorize", action="append", default=[], metavar="PLATFORM:CAP[,CAP]")
    parser.add_argument("--disable", action="append", default=[], metavar="PLATFORM:CAP[,CAP]")
    parser.add_argument("--independent-targets", action="store_true",
                        help="Defer supported host prerequisite gaps within a directly authorized selection")
    parser.add_argument("--approved-preview", type=Path, help="Operator-approved F-7 JSON preview; requires its independently supplied digest")
    parser.add_argument("--approved-preview-sha256", help="Current controller authorization for exactly those preview bytes")
    parser.add_argument("--init-missing", action="store_true", help="Initialize a verified, registered empty submodule")
    parser.add_argument("--codex-hook-trust", action="store_true",
                        help="With --status only: explicitly query the local Codex app server for hook trust")
    parser.add_argument("--codex-schema", action="store_true", help="Inspect the local Codex CLI static hook schema")
    parser.add_argument("--dispatch-audit", type=Path, help="Read-only assignment evidence")
    parser.add_argument("--framework-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--submodule-path", default="ai-governance-framework")
    # A consumer whose authoritative framework remote is not `origin` had no way
    # to say so: the target always resolved to origin/main. A repo with a stale
    # personal-account mirror on origin and the real upstream on another remote
    # would fail ff-only against a months-old commit, with no flag to correct it.
    parser.add_argument(
        "--fetch-remote",
        default="origin",
        help="Remote holding the authoritative framework ref (default: origin).",
    )
    parser.add_argument(
        "--fetch-ref",
        default="main",
        help="Branch on --fetch-remote to update toward (default: main).",
    )
    parser.add_argument(
        "--target-ref",
        help="Explicit target commit or ref; overrides --fetch-remote/--fetch-ref resolution.",
    )
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--codex-lifecycle", action="store_true",
                        help="Install the existing Codex lifecycle hooks when applying F-7.")
    parser.add_argument("--format", choices=("human", "json"), default="human")
    args = parser.parse_args(argv)
    if args.request:
        # Explicit intent selection only. Never infer authorization from the request text.
        if len(args.request) != 1:
            parser.error("Specify one product request")
        intent = args.request[0].strip().removesuffix("。")
        if intent == "幫我更新最新版 AGF，導入所有適用功能":
            if args.target_ref or args.fetch_ref != "main":
                parser.error("Latest update cannot select a different revision")
            args.adopt_all = args.apply = True
        elif intent == "檢查這個 Repo 的 AGF 狀態":
            if args.authorize or args.disable or args.init_missing or args.target_ref:
                parser.error("Status request cannot carry installation or target choices")
            args.status = True
        else:
            parser.error("Unknown product request. No update performed")
    if args.codex_hook_trust and not args.status:
        parser.error("--codex-hook-trust requires --status")
    args.runtime_authority = runtime_authority
    indirect = (args.approved_preview is not None or args.approved_preview_sha256 is not None
                or runtime_authority is not None)
    if args.independent_targets and (indirect or not args.adopt_all or not args.authorize or args.init_missing):
        parser.error("--independent-targets needs direct --authorize in adoption mode without initialization")
    if indirect and (not args.adopt_all or args.init_missing or args.authorize):
        parser.error("An approved scope requires --adopt-all, without --authorize or --init-missing")
    if args.status or args.adopt_all:
        args.repo = args.repo or Path.cwd()
        if args.status and args.apply:
            parser.error("--status never permits --apply")
        from governance_tools.f7_adoption import run
        return run(args)
    if args.authorize or args.disable or args.dispatch_audit or args.codex_schema or args.init_missing:
        parser.error("adoption options require --adopt-all or --status")
    if args.repo is None:
        parser.error("--repo is required for the legacy interface")

    result = run_f7_full_update(
        repo_root=args.repo,
        framework_root=args.framework_root,
        apply=args.apply,
        submodule_path=args.submodule_path,
        target_ref=args.target_ref,
        fetch_remote=args.fetch_remote,
        fetch_ref=args.fetch_ref,
        codex_lifecycle=args.codex_lifecycle,
        precheck_observer=lambda report: print(
            "\n".join(format_prediction(report)),
            file=sys.stderr, flush=True,
        ),
    )
    if args.apply and result.f7_final_status == PARTIALLY_UPDATED:
        print("Legacy F-7 apply reported a partial update. Inspect with --status and "
              "use --adopt-all with current authorization for full adoption.", file=sys.stderr)
    if args.format == "json":
        print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    else:
        print(format_human(result))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
