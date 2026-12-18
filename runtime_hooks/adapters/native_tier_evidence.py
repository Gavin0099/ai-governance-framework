"""Compare core's tier-selected sources with the repo-root native entry baseline.

Character counts describe these sources, with newlines normalized by the text
readers. Full domain document counts use the content the pre-task loader reads.
Native entry files are measured from disk at prompt time. The Claude route hint
is measured from the same string that the adapter gives the agent.
"""

from __future__ import annotations

from pathlib import Path

_FRAMEWORK_ROOT = Path(__file__).resolve().parents[2]
_ENTRY_DOCUMENT = {"codex": "AGENTS.md", "claude_code": "CLAUDE.md"}
UNKNOWN = "UNKNOWN"


def unknown_context_evidence(provider: str, reason: str) -> dict:
    return {
        "provider": provider,
        "level": UNKNOWN,
        "upgraded": UNKNOWN,
        "upgrade_reasons": UNKNOWN,
        "selected": UNKNOWN,
        "rendered": UNKNOWN,
        "would_skip": UNKNOWN,
        "would_add": UNKNOWN,
        "selected_chars": UNKNOWN,
        "rendered_chars": UNKNOWN,
        "would_skip_chars": UNKNOWN,
        "would_add_chars": UNKNOWN,
        "unavailable_reason": reason,
    }


def _document_name(path: Path, project_root: Path) -> str:
    path = path.resolve()
    if path.is_relative_to(project_root):
        return path.relative_to(project_root).as_posix()
    if path.is_relative_to(_FRAMEWORK_ROOT):
        return "framework:" + path.relative_to(_FRAMEWORK_ROOT).as_posix()
    # The ledger has no safe relative identifier for arbitrary external files.
    raise ValueError("external_context_source")


def _selected_documents(
    project_root: Path, task_text: str, level: str, *, disable_summary_first: bool = False,
) -> dict[str, int]:
    from governance_tools.l0_domain_gate import should_load_domain_contract
    from runtime_hooks.core.context_selection import load_pre_task_domain, select_governance_files

    governance_files, _ = select_governance_files(project_root, level)
    selected = {
        _document_name(Path(path), project_root): len(Path(path).read_text(encoding="utf-8"))
        for path in governance_files
    }
    load_domain, _ = should_load_domain_contract(level, task_description=task_text)
    resolution, contract, summary = load_pre_task_domain(
        project_root, None, level, skip_domain_contract=not load_domain,
        disable_summary_first=disable_summary_first,
    )
    if resolution.error or (resolution.path is None and resolution.warnings):
        raise ValueError("contract_resolution_failed")
    if contract is not None and resolution.path is not None:
        selected[_document_name(resolution.path, project_root)] = len(
            resolution.path.read_text(encoding="utf-8")
        )
        if summary is not None:
            selected[_document_name(Path(summary["source"]), project_root)] = len(summary["content"])
        else:
            for document in contract["documents"] + contract["ai_behavior_override"]:
                if not document["exists"]:
                    raise ValueError("missing_domain_document")
                selected[_document_name(Path(document["path"]), project_root)] = len(document["content"])
    if not selected:
        raise ValueError("no_selected_sources")
    return selected


def build_context_evidence(
    project_root: Path,
    task_text: str | None,
    *,
    provider: str,
    detected: str,
    level: str,
    additional_loads: list[str],
    route_hint: str | None = None,
) -> dict:
    evidence = unknown_context_evidence(provider, "rendered_sources_unavailable")
    try:
        project_root = project_root.resolve()
        entry = _ENTRY_DOCUMENT[provider]
        rendered = {}
        try:
            rendered[entry] = len((project_root / entry).read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass  # A consumer can have no repo-root entry document.
        if route_hint:
            rendered["hook:claude_code:model_route_hint"] = len(route_hint)
        evidence.update(rendered=sorted(rendered), rendered_chars=sum(rendered.values()))

        evidence["unavailable_reason"] = "missing_task_text"
        if not isinstance(task_text, str) or not task_text.strip():
            return evidence
        evidence["unavailable_reason"] = "classification_unavailable"
        if UNKNOWN in (detected, level):
            return evidence

        evidence["unavailable_reason"] = "risk_signal_unavailable"
        from governance_tools.framework_risk_signal import compute_overrides, read_risk_signal
        from governance_tools.framework_versioning import repo_root_from_tooling

        overrides = compute_overrides(read_risk_signal(repo_root_from_tooling()))
        minimum = overrides.get("min_task_level")
        level_order = {"L0": 0, "L1": 1, "L2": 2}
        risk_reason = None
        if minimum and level_order.get(minimum, 0) > level_order.get(level, 0):
            level = minimum
            risk_reason = f"risk_signal:min_task_level={minimum}"

        evidence["unavailable_reason"] = "selection_unavailable"
        selected = _selected_documents(
            project_root, task_text, level,
            disable_summary_first=bool(overrides.get("disable_summary_first")),
        )
        would_skip = sorted(rendered.keys() - selected.keys())
        would_add = sorted(selected.keys() - rendered.keys())
        reasons = []
        if level != detected:
            if "governance/ARCHITECTURE.md" in additional_loads:
                reasons.append("l0_architecture_trigger")
            if "domain_summary" in additional_loads:
                reasons.append("l0_domain_trigger")
            if level == "L2" and risk_reason is None:
                reasons.append("l2_risk_floor")
            if risk_reason:
                reasons.append(risk_reason)
            if not reasons:
                reasons.append("upgrade_trigger_without_additional_loads")
        evidence.update(
            level=level,
            upgraded=level != detected,
            upgrade_reasons=reasons,
            selected=sorted(selected),
            would_skip=would_skip,
            would_add=would_add,
            selected_chars=sum(selected.values()),
            would_skip_chars=sum(rendered[path] for path in would_skip),
            would_add_chars=sum(selected[path] for path in would_add),
            unavailable_reason=None,
        )
    except (Exception, SystemExit):
        # Evidence failures must stay off native output, including exception text.
        pass
    return evidence
