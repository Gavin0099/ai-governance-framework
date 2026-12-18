"""Shared document selection for session start and report-only observations."""

from __future__ import annotations

from pathlib import Path

from governance_tools.authority_loader import filter_for_session, load_authority_table
from governance_tools.contract_resolver import ContractResolution, resolve_contract
from governance_tools.domain_contract_loader import load_domain_contract
from governance_tools.domain_summary_loader import load_domain_summary
from governance_tools.task_level_detector import get_l0_context_limits


def select_governance_files(project_root: Path, task_level: str) -> tuple[list[str], list[dict]]:
    authority_table = load_authority_table(project_root / "governance")
    files = filter_for_session(authority_table, include_on_demand=task_level != "L0")
    if task_level == "L0":
        forbidden = get_l0_context_limits()["forbidden_load"]
        files = [
            path for path in files
            if not any(name.replace("governance/", "") in path for name in forbidden)
        ]
    return files, authority_table


def load_pre_task_domain(
    project_root: Path,
    contract_file: Path | None,
    task_level: str,
    *,
    skip_domain_contract: bool,
    disable_summary_first: bool = False,
) -> tuple[ContractResolution, dict | None, dict | None]:
    if skip_domain_contract:
        return ContractResolution(path=None, source="skipped"), None, None

    resolution = resolve_contract(contract_file, project_root=project_root)
    if resolution.path is None:
        return resolution, None, None

    # L2 precondition checks always receive the full contract documents.
    summary = None
    if task_level != "L2" and not disable_summary_first:
        summary = load_domain_summary(resolution.path)
    contract = load_domain_contract(resolution.path, skip_document_content=summary is not None)
    return resolution, contract, summary
