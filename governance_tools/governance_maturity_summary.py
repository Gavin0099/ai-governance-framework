#!/usr/bin/env python3
"""
Derived report-only presentation for AI Governance adoption maturity.

This helper combines existing local diagnostics into a single summary for
operator-facing output. It does not install, update, fetch, repair, stage,
rewrite, gate, or enforce anything.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from governance_tools.adoption_doctor import AdoptionDoctorReport, _read_hook_framework_root, inspect_adoption
from governance_tools.agents_calibration_maturity import (
    AgentsCalibrationMaturity,
    assess_agents_calibration_maturity,
)
from governance_tools.codex_hook_trust_status import STATE_MEANINGS, inspect_codex_hook_trust
from governance_tools.domain_contract_loader import load_domain_contract, resolve_domain_contract
from governance_tools.external_repo_smoke import EXTERNAL_REPO_SMOKE_RESULT_SCHEMA


REPORT_VERSION = "0.1"


def _parse_utc_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


@dataclass
class SummaryValue:
    value: object
    source: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class SignalConflict:
    field: str
    sources: dict[str, str]
    action: str = "manual_review_required"


@dataclass
class CapabilityStatus:
    state: str
    source: str
    reasons: list[str] = field(default_factory=list)


@dataclass
class GovernanceMaturitySummary:
    report_version: str
    repo_root: str
    report_only: bool
    user_facing_status: SummaryValue
    framework_topology: SummaryValue
    static_self_contained: SummaryValue
    runtime_capable: SummaryValue
    hook_config_framework_root: SummaryValue
    framework_pin_freshness: SummaryValue
    lock_consistency: SummaryValue
    agents_calibration: SummaryValue
    repo_specific_rules_present: SummaryValue
    domain_contract_present: SummaryValue
    validator_surface_present: SummaryValue
    memory_workflow_surface: SummaryValue
    human_readable_adoption_summary: list[str] = field(default_factory=list)
    missing_surfaces: list[str] = field(default_factory=list)
    signal_conflicts: list[SignalConflict] = field(default_factory=list)
    claim_ceiling: SummaryValue = field(
        default_factory=lambda: SummaryValue(
            "governance_assisted",
            "governance_maturity_summary.derived",
        )
    )
    cannot_claim: list[str] = field(default_factory=list)
    capability_states: dict[str, CapabilityStatus] = field(default_factory=dict)
    owner_actions: list[str] = field(default_factory=list)
    next_safe_command: str | None = None
    codex_hook_trust: dict[str, object] = field(default_factory=dict)
    claim_boundary: str = (
        "This summary is report-only. It does not prove full governance adoption, "
        "runtime self-contained execution, hook enforcement, memory completeness, "
        "domain correctness, or release readiness."
    )

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _summary_value(value: object, source: str, reasons: list[str] | None = None) -> SummaryValue:
    return SummaryValue(value=value, source=source, reasons=list(reasons or []))


def _capability(state: str, source: str, reasons: list[str] | None = None) -> CapabilityStatus:
    return CapabilityStatus(state=state, source=source, reasons=list(reasons or []))


def _repo_specific_rules_present(status: str) -> bool:
    return status in {"repo_specific_minimal", "reviewer_verified"}


def _validator_exemption_reason(contract_path: Path) -> str | None:
    """Validate the explicit exemption without changing the shared loader."""
    try:
        import yaml
    except ImportError:
        return None  # Without a YAML parser, do not infer non-applicability.
    try:
        root = yaml.compose(contract_path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(root, yaml.MappingNode):
        return None
    fields = {}
    for key, value in root.value:
        if not isinstance(key, yaml.ScalarNode):
            return None
        if key.value in {"validators", "validator_applicability", "validator_applicability_reason"}:
            if key.value in fields:
                return None
            fields[key.value] = value
    validators = fields.get("validators")
    if validators is not None and (not isinstance(validators, yaml.SequenceNode) or validators.value):
        return None
    applicability = fields.get("validator_applicability")
    reason = fields.get("validator_applicability_reason")
    if not (isinstance(applicability, yaml.ScalarNode) and applicability.tag == "tag:yaml.org,2002:str"
            and applicability.value == "not_applicable" and isinstance(reason, yaml.ScalarNode)
            and reason.tag == "tag:yaml.org,2002:str" and reason.value.strip()):
        return None
    return reason.value.strip()


def _validator_declaration_conflicts(contract_path: Path) -> bool:
    """Fail closed on malformed or contradictory applicability declarations."""
    try:
        import yaml
    except ImportError:
        return True
    try:
        root = yaml.compose(contract_path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    except (OSError, UnicodeError, yaml.YAMLError):
        return True
    if not isinstance(root, yaml.MappingNode):
        return True
    seen = set()
    for key, value in root.value:
        if not isinstance(key, yaml.ScalarNode):
            return True
        if key.value in {"validators", "validator_applicability", "validator_applicability_reason"}:
            if key.value in seen:
                return True
            seen.add(key.value)
            if key.value == "validator_applicability" and not (
                isinstance(value, yaml.ScalarNode) and value.tag == "tag:yaml.org,2002:str"
                and value.value == "applicable"
            ):
                return True
            if key.value == "validator_applicability_reason" and not (
                isinstance(value, yaml.ScalarNode) and value.tag == "tag:yaml.org,2002:str"
                and value.value.strip()
            ):
                return True
    return False


def _yaml_validator_paths(contract_path: Path) -> list[Path] | bool | None:
    """Resolve YAML sequence entries when the flat loader cannot represent them."""
    try:
        import yaml
    except ImportError:
        return None
    try:
        root = yaml.compose(contract_path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(root, yaml.MappingNode):
        return None
    entries = [value for key, value in root.value if isinstance(key, yaml.ScalarNode) and key.value == "validators"]
    if len(entries) != 1:
        return None
    if not isinstance(entries[0], yaml.SequenceNode):
        return False
    if any(not isinstance(item, yaml.ScalarNode) or item.tag != "tag:yaml.org,2002:str" for item in entries[0].value):
        return False
    return [(contract_path.parent / item.value).resolve() for item in entries[0].value]


def _load_contract_surface(repo_root: Path) -> tuple[SummaryValue, SummaryValue]:
    candidate = repo_root / "contract.yaml"
    if not candidate.is_file():
        return (
            _summary_value(False, "domain_contract_loader.resolve_domain_contract", ["contract.yaml not found"]),
            _summary_value(
                "not_checked",
                "domain_contract_loader.load_domain_contract.validators",
                ["contract.yaml not found"],
            ),
        )

    contract_path = resolve_domain_contract(candidate, project_root=repo_root)
    if contract_path is None:
        return (
            _summary_value(False, "domain_contract_loader.resolve_domain_contract", ["contract.yaml could not be resolved"]),
            _summary_value(
                "not_checked",
                "domain_contract_loader.load_domain_contract.validators",
                ["contract.yaml could not be resolved"],
            ),
        )

    try:
        contract = load_domain_contract(contract_path, skip_document_content=True) or {}
    except (OSError, ValueError) as exc:
        return (
            _summary_value(True, "domain_contract_loader.resolve_domain_contract", [str(contract_path)]),
            _summary_value(
                "not_checked",
                "domain_contract_loader.load_domain_contract.validators",
                [f"contract load failed: {exc}"],
            ),
        )

    validators = contract.get("validators", [])
    yaml_paths = _yaml_validator_paths(contract_path)
    if isinstance(yaml_paths, list):
        validators = [{"path": str(path), "exists": path.exists()} for path in yaml_paths]
    raw = contract.get("raw", {})
    reason = _validator_exemption_reason(contract_path) if not validators else None
    if validators:
        missing_paths = [
            item["path"] for item in validators if not item["exists"] or not Path(item["path"]).is_file()
        ]
        value: bool | str = not missing_paths
        reasons = (
            [f"declared validator path is not a file: {path}" for path in missing_paths]
            if missing_paths else ["all declared validator files are present"]
        )
        if yaml_paths is False or (yaml_paths is None and isinstance(raw.get("validators"), str)):
            value = False
            reasons = ["validators declaration is not a valid list"]
        elif not missing_paths and _validator_declaration_conflicts(contract_path):
            value = "unknown"
            reasons = ["validator applicability conflicts with declared validator files"]
    else:
        # The legal contract permits an empty declaration. Neither an empty
        # list nor an omitted declaration establishes domain applicability.
        declaration = (
            "contract declares an empty validator list"
            if "validators" in contract.get("raw", {}) else "contract omits the validators declaration"
        )
        if reason is not None:
            value = "not_applicable"
            reasons = [f"domain validator not applicable; declared reason: {reason.strip()}"]
        else:
            value = "unknown"
            reasons = [declaration, "domain validator applicability is unconfirmed"]
    return (
        _summary_value(True, "domain_contract_loader.resolve_domain_contract", [str(contract_path)]),
        _summary_value(value, "domain_contract_loader.load_domain_contract.validators", reasons),
    )


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    resolved_root = repo_root.resolve()
    return subprocess.run(
        [
            "git",
            "-c",
            f"safe.directory={resolved_root.as_posix()}",
            "-C",
            str(resolved_root),
            *args,
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _git_stdout(repo_root: Path, args: list[str]) -> str | None:
    completed = _run_git(repo_root, args)
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _git_success(repo_root: Path, args: list[str]) -> bool:
    completed = _run_git(repo_root, args)
    return completed.returncode == 0


def _lock_file_dirty(repo_root: Path, lock_path: Path) -> bool | None:
    try:
        rel = lock_path.relative_to(repo_root)
    except ValueError:
        rel = lock_path
    status = _git_stdout(repo_root, ["status", "--porcelain", "--", str(rel)])
    if status is None:
        return None
    return bool(status.strip())


def _load_lock_adopted_commit(lock_path: Path) -> tuple[str | None, str | None]:
    if not lock_path.is_file():
        return None, "governance/framework.lock.json not found"
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"framework lock unreadable: {type(exc).__name__}: {exc}"
    adopted = str(payload.get("adopted_commit", "")).strip()
    if not adopted:
        baseline = str(payload.get("framework_baseline_version", "")).strip()
        if baseline:
            return None, (
                "legacy_lock_schema: framework lock has framework_baseline_version "
                f"but no adopted_commit; framework_baseline_version={baseline}"
            )
        return None, "framework lock adopted_commit missing"
    return adopted, None


def _is_self_hosting_framework_lock(repo_root: Path, framework_root: Path, lock_path: Path) -> bool:
    if repo_root.resolve() != framework_root.resolve():
        return False
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return False
    note = str(payload.get("_self_reference_note", "")).strip()
    return bool(note)


def _resolve_lock_framework_root(repo_root: Path, framework_root: Path | None) -> Path | None:
    if framework_root is not None:
        return framework_root
    for rel in (
        "additional/ai-governance-framework",
        ".ai-governance-framework",
        "ai-governance-framework",
    ):
        candidate = repo_root / rel
        if candidate.exists():
            return candidate
    return None


def _derive_lock_consistency(repo_root: Path, framework_root: Path | None) -> SummaryValue:
    lock_path = repo_root / "governance" / "framework.lock.json"
    resolved_framework = _resolve_lock_framework_root(repo_root, framework_root)
    if not lock_path.exists():
        return _summary_value(
            "not_applicable",
            "governance_maturity_summary.lock_consistency",
            ["governance/framework.lock.json not found"],
        )
    if resolved_framework is None:
        return _summary_value(
            "unknown",
            "governance_maturity_summary.lock_consistency",
            ["framework checkout root could not be resolved"],
        )
    if _is_self_hosting_framework_lock(repo_root, resolved_framework, lock_path):
        return _summary_value(
            "not_applicable",
            "governance_maturity_summary.lock_consistency",
            [
                "framework root resolves to the target repo itself",
                "governance/framework.lock.json carries _self_reference_note and is a self-assessment baseline",
                "consumer lock-vs-checkout consistency does not apply to the framework repo itself",
            ],
        )

    adopted_commit, lock_error = _load_lock_adopted_commit(lock_path)
    dirty = _lock_file_dirty(repo_root, lock_path)
    dirty_reason = "lock_file_dirty=unknown" if dirty is None else f"lock_file_dirty={str(dirty).lower()}"
    if adopted_commit is None:
        value = "legacy_lock_schema" if (lock_error or "").startswith("legacy_lock_schema:") else "unknown"
        return _summary_value(
            value,
            "governance_maturity_summary.lock_consistency",
            [dirty_reason, lock_error or "framework lock adopted_commit unavailable"],
        )

    framework_head = _git_stdout(resolved_framework, ["rev-parse", "HEAD"])
    if not framework_head:
        return _summary_value(
            "unknown",
            "governance_maturity_summary.lock_consistency",
            [dirty_reason, "framework checkout HEAD could not be read"],
        )

    reasons = [
        dirty_reason,
        f"lock_adopted_commit={adopted_commit}",
        f"framework_head={framework_head}",
        "no fetch was performed; this is a local lock-vs-checkout comparison",
    ]

    if dirty:
        if adopted_commit == framework_head:
            reasons.append("working-tree lock matches checkout HEAD but is not committed")
        elif not _git_success(resolved_framework, ["cat-file", "-e", f"{adopted_commit}^{{commit}}"]):
            reasons.append("working-tree lock commit was not found in the local framework checkout")
        return _summary_value("inconsistent", "governance_maturity_summary.lock_consistency", reasons)

    if adopted_commit == framework_head:
        return _summary_value("consistent", "governance_maturity_summary.lock_consistency", reasons)

    if not _git_success(resolved_framework, ["cat-file", "-e", f"{adopted_commit}^{{commit}}"]):
        reasons.append("lock adopted_commit was not found in the local framework checkout")
        return _summary_value(
            "lock_commit_not_found_locally",
            "governance_maturity_summary.lock_consistency",
            reasons,
        )

    if _git_success(resolved_framework, ["merge-base", "--is-ancestor", adopted_commit, framework_head]):
        reasons.append("direction=lock_behind_checkout")
    elif _git_success(resolved_framework, ["merge-base", "--is-ancestor", framework_head, adopted_commit]):
        reasons.append("direction=lock_ahead_of_checkout")
    else:
        reasons.append("direction=mismatch")
    return _summary_value("inconsistent", "governance_maturity_summary.lock_consistency", reasons)


def _derive_missing_surfaces(
    adoption_report: AdoptionDoctorReport,
    agents_report: AgentsCalibrationMaturity,
    domain_contract_present: SummaryValue,
    validator_surface_present: SummaryValue,
    lock_consistency: SummaryValue,
) -> list[str]:
    missing: list[str] = []
    if adoption_report.adoption_class.value == "copy_based":
        missing.append("runtime_self_contained_governance")
    if adoption_report.self_contained.value != "yes":
        missing.append("static_self_contained_framework")
    if adoption_report.submodule_pin.value in {"behind_local_tracking", "unknown"}:
        missing.append("framework_pin_freshness")
    if lock_consistency.value not in {"consistent", "not_applicable"}:
        missing.append("framework_lock_consistency")
    if not _repo_specific_rules_present(agents_report.status):
        missing.append("repo_specific_agents_rules")
    if domain_contract_present.value is False:
        missing.append("domain_contract")
    if validator_surface_present.value is False:
        missing.append("validator_surface")
    elif validator_surface_present.value == "unknown":
        missing.append("validator_applicability_unconfirmed")
    if adoption_report.hook_config_framework_root.value == "external" and adoption_report.adoption_class.value in {
        "repo_owned_framework_path",
        "submodule_consumer",
    }:
        missing.append("repo_owned_hook_execution")
    return missing


def _derive_conflicts(adoption_report: AdoptionDoctorReport) -> list[SignalConflict]:
    conflicts: list[SignalConflict] = []
    if adoption_report.hook_config_framework_root.value == "external" and adoption_report.adoption_class.value in {
        "repo_owned_framework_path",
        "submodule_consumer",
    }:
        conflicts.append(
            SignalConflict(
                field="hooks",
                sources={
                    "adoption_doctor.adoption_class": adoption_report.adoption_class.value,
                    "adoption_doctor.hook_config_framework_root": adoption_report.hook_config_framework_root.value,
                },
            )
        )
    return conflicts


def _derive_claim_ceiling(
    adoption_report: AdoptionDoctorReport,
    repo_specific_rules_present: bool,
) -> SummaryValue:
    if adoption_report.adoption_class.value == "copy_based":
        return _summary_value("governance_assisted", "governance_maturity_summary.derived")
    if repo_specific_rules_present:
        return _summary_value("repo_specific_assisted", "governance_maturity_summary.derived")
    if adoption_report.self_contained.value == "yes":
        return _summary_value("static_self_contained_not_runtime_verified", "governance_maturity_summary.derived")
    return _summary_value("partial_governance_surface", "governance_maturity_summary.derived")


def _derive_user_facing_status(
    adoption_report: AdoptionDoctorReport,
    repo_specific_rules_present: bool,
    domain_contract_present: SummaryValue,
    validator_surface_present: SummaryValue,
    missing_surfaces: list[str],
    signal_conflicts: list[SignalConflict],
) -> SummaryValue:
    topology = adoption_report.adoption_class.value
    reasons: list[str] = []

    if topology == "unknown":
        validator_absent = validator_surface_present.value in {False, "not_checked"}
        if (
            not repo_specific_rules_present
            and domain_contract_present.value is False
            and validator_absent
        ):
            return _summary_value(
                "not_governed",
                "governance_maturity_summary.derived",
                ["No repo-specific governance surfaces were detected."],
            )
        return _summary_value(
            "unknown",
            "governance_maturity_summary.derived",
            ["Governance signals are incomplete or ambiguous; manual review is required."],
        )

    if topology == "copy_based":
        return _summary_value(
            "minimal",
            "governance_maturity_summary.derived",
            [
                "Basic governance guidance is present, but the repo does not own a runtime-capable framework checkout.",
                "This is useful for agent guidance, not full governance adoption.",
            ],
        )

    if signal_conflicts:
        reasons.append("Some governance signals conflict and require manual review.")

    if missing_surfaces:
        reasons.append("Missing or unverified surfaces: " + ", ".join(missing_surfaces))

    pin_state = adoption_report.submodule_pin.value
    static_complete = adoption_report.self_contained.value == "yes"
    pin_acceptable = pin_state == "current_vs_local_tracking"
    hooks_inside_repo = adoption_report.hook_config_framework_root.value == "inside_repo"
    domain_ready = domain_contract_present.value is True
    validator_ready = validator_surface_present.value is True or validator_surface_present.value == "not_applicable"

    if (
        topology in {"repo_owned_framework_path", "submodule_consumer"}
        and static_complete
        and pin_acceptable
        and hooks_inside_repo
        and repo_specific_rules_present
        and domain_ready
        and validator_ready
        and not missing_surfaces
        and not signal_conflicts
    ):
        return _summary_value(
            "full_candidate",
            "governance_maturity_summary.derived",
            [
                "Visible static governance surfaces are present.",
                *(["Domain validator is not applicable: " + validator_surface_present.reasons[0]]
                  if validator_surface_present.value == "not_applicable" else []),
                "This is still only a candidate; runtime enforcement and semantic correctness are not proven.",
            ],
        )

    if not reasons:
        reasons.append("Some governance surfaces are present, but the visible evidence is not enough for full_candidate.")
    return _summary_value("partial", "governance_maturity_summary.derived", reasons)


def _derive_cannot_claim(
    adoption_report: AdoptionDoctorReport,
    agents_report: AgentsCalibrationMaturity,
    lock_consistency: SummaryValue,
    external_runtime_execution: CapabilityStatus | None = None,
) -> list[str]:
    cannot = {
        "full governance adoption",
        "runtime self-contained governance",
        "hook or CI enforcement",
        "runtime smoke passed",
        "domain correctness",
        "memory consolidation completeness",
        "release readiness",
    }
    if external_runtime_execution and external_runtime_execution.state == "Verified":
        cannot.discard("runtime smoke passed")
    if adoption_report.submodule_pin.value != "current_vs_local_tracking":
        cannot.add("framework pin freshness")
    else:
        cannot.add("framework pin matches the true remote head")
    if lock_consistency.value not in {"consistent", "not_applicable"}:
        cannot.add("framework lock matches the checked-out framework commit")
    if not _repo_specific_rules_present(agents_report.status):
        cannot.add("repo-specific rules are present")
    return sorted(cannot)


def _present_absent(value: object) -> str:
    return "已可用" if value is True else "未導入"


def _plain_status_meaning(status: object) -> str:
    meanings = {
        "not_governed": "沒有偵測到 repo 專屬的 AI Governance 導入表面",
        "minimal": "已有基本治理指引，但還不是完整 framework 導入",
        "partial": "已有部分 AI Governance 功能，仍有導入缺口或待確認的表面",
        "full_candidate": "可見的靜態表面已齊備，但 runtime enforcement 仍未被證明",
        "unknown": "訊號不完整或彼此不明確，需要人工判讀",
    }
    return meanings.get(str(status), "需要人工判讀")


def _surface_line(label: str, status: str, explanation: str) -> str:
    return f"- {label}: {status} - {explanation}"


def _capability_status(value: str | bool, *, present_values: set[str] | None = None) -> str:
    if isinstance(value, bool):
        return "已可用" if value else "未導入"
    if value == "not_checked":
        return "未驗證"
    if value in {"unknown", "not_applicable"}:
        return "未知" if value == "unknown" else "不適用"
    diagnostic_statuses = {
        "behind_local_tracking": "已落後",
        "ahead_or_diverged_vs_local_tracking": "不一致",
        "inconsistent": "不一致",
        "lock_commit_not_found_locally": "本地找不到",
        "legacy_lock_schema": "舊版格式",
    }
    if value in diagnostic_statuses:
        return diagnostic_statuses[value]
    if present_values is not None:
        return "已可用" if value in present_values else "未導入"
    return str(value)


def _capability_row(name: str, status: str, explanation: str) -> str:
    return f"| {name} | {status} | {explanation} |"


def _plain_use_now(status: object) -> str:
    messages = {
        "full_candidate": "可使用目前可見的治理表面；但 runtime 強制與內容正確性仍未被證明。",
        "partial": "可使用已導入的治理檔案；但不能說這個 repo 已完整導入。",
        "minimal": "可使用基本治理指引；完整 framework 尚未導入。",
        "not_governed": "目前不能把這個 repo 視為已採用 AI Governance。",
        "unknown": "目前不能判定是否可依賴 AI Governance，需要人工確認。",
    }
    return messages.get(str(status), "目前不能判定是否可依賴 AI Governance，需要人工確認。")


def _plain_missing_surfaces(missing_surfaces: list[str], *, lock_commit_pending: bool = False) -> str:
    meanings = {
        "runtime_self_contained_governance": "尚未證明 repo 內可自行執行 runtime 治理",
        "static_self_contained_framework": "靜態 framework 檔案不完整",
        "framework_pin_freshness": "本地 framework 版本可能落後",
        "framework_lock_consistency": (
            "版本帳本與 checkout 已對齊，但版本帳本尚未提交"
            if lock_commit_pending else "版本帳本尚未和目前 framework 對齊"
        ),
        "repo_specific_agents_rules": "缺少本 repo 的操作規則",
        "domain_contract": "缺少領域合約",
        "validator_surface": "合約宣告的 repo 專屬自動檢查檔案缺漏",
        "validator_applicability_unconfirmed": "repo 專屬自動檢查的適用性待確認",
        "repo_owned_hook_execution": "本機 hooks 沒有使用 repo 內的 framework",
    }
    if not missing_surfaces:
        return "這份靜態檢查沒有看到導入缺口；runtime 與實際強制效果仍未驗證。"
    return "；".join(meanings.get(surface, surface) for surface in missing_surfaces) + "。"


def _derive_human_readable_adoption_summary(
    *,
    user_facing_status: SummaryValue,
    framework_topology: SummaryValue,
    static_self_contained: SummaryValue,
    runtime_capable: SummaryValue,
    hook_config_framework_root: SummaryValue,
    framework_pin_freshness: SummaryValue,
    lock_consistency: SummaryValue,
    repo_specific_rules_present: SummaryValue,
    domain_contract_present: SummaryValue,
    validator_surface_present: SummaryValue,
    memory_workflow_surface: SummaryValue,
    missing_surfaces: list[str],
    cannot_claim: list[str],
    codex_hook_trust: dict[str, object] | None = None,
) -> list[str]:
    # Render the existing diagnostic; do not promote the machine status or
    # infer parent/index alignment, delivery completion, or push authority.
    lock_commit_pending = (
        lock_consistency.value == "inconsistent"
        and lock_consistency.source == "governance_maturity_summary.lock_consistency"
        and "lock_file_dirty=true" in lock_consistency.reasons
        and "working-tree lock matches checkout HEAD but is not committed" in lock_consistency.reasons
    )
    validator_status = (
        "缺漏" if validator_surface_present.value is False
        else "不適用（已宣告理由）" if validator_surface_present.value == "not_applicable"
        else _capability_status(validator_surface_present.value)
    )
    lines = [
        "[human_readable_adoption_summary]",
        "用途：這段用人類可讀的方式說明 AI Governance 更新後，目前哪些功能已導入、哪些尚未導入或尚未驗證。",
        "先看結論：",
        "這份檢查做了什麼：檢查 framework、版本帳本、repo 規則、hooks、領域合約、自動檢查與記憶工作流的可見狀態。",
        f"現在能不能用：{_plain_use_now(user_facing_status.value)}",
        f"還差什麼：{_plain_missing_surfaces(missing_surfaces, lock_commit_pending=lock_commit_pending)}",
        (
            f"整體導入狀態：{user_facing_status.value} - "
            f"{_plain_status_meaning(user_facing_status.value)}."
        ),
        "需要查技術細項再往下看：",
        "AI Governance 功能導入狀態：",
        "| 功能 | 狀態 | 這個功能是做什麼 |",
        "| --- | --- | --- |",
    ]

    lines.append(
        _capability_row(
            "版本帳實一致性（Lock vs checkout consistency）",
            "已對齊，版本帳本待提交" if lock_commit_pending else _capability_status(
                lock_consistency.value,
                present_values={"consistent", "not_applicable"},
            ),
            (
                "比對 governance/framework.lock.json 的 adopted_commit 與本地 framework checkout HEAD；"
                "不做 fetch，也不宣稱真實遠端最新版。"
            ),
        )
    )

    framework_status = "present" if framework_topology.value in {
        "repo_owned_framework_path",
        "submodule_consumer",
    } else "not full-framework-owned"
    lines.extend(
        [
            _capability_row(
                "框架本體（Framework checkout）",
                "已可用" if framework_status == "present" else "未導入",
                f"提供 AI Governance 工具與規則來源；目前偵測到的導入型態是 {framework_topology.value}。",
            ),
            _capability_row(
                "版本新鮮度（Framework version freshness）",
                _capability_status(
                    framework_pin_freshness.value,
                    present_values={"current_vs_local_tracking"},
                ),
                (
                    "檢查本地 framework 是否追上本地已知 tracking ref；真正遠端最新證據由 updater 另外回報。"
                ),
            ),
            _capability_row(
                "本 repo 規則（Repo governance instructions）",
                _capability_status(repo_specific_rules_present.value),
                "讓 agent 進入這個 repo 時知道本 repo 的風險、測試與操作規則。",
            ),
            _capability_row(
                "靜態治理檔案（Static framework files）",
                _capability_status(
                    static_self_contained.value,
                    present_values={"yes"},
                ),
                "提供不跑 runtime 也能讀到的治理文件、規則與導入狀態。",
            ),
            _capability_row(
                "runtime 治理能力（Runtime-capable governance）",
                _capability_status(
                    runtime_capable.value,
                    present_values={"yes"},
                ),
                "代表 repo 是否具備可執行的 runtime governance；只有明確回報已可用時才算導入。",
            ),
            _capability_row(
                "本機 commit/push 檢查（Git hooks）",
                "外部設定（安裝／執行未驗證）" if hook_config_framework_root.value == "external" else _capability_status(
                    hook_config_framework_root.value,
                    present_values={"inside_repo"},
                ),
                "在本機 commit 或 push 前提示/檢查治理狀態；這不等於所有機器都已強制執行。",
            ),
            _capability_row(
                "領域合約（Domain contract）",
                _capability_status(domain_contract_present.value),
                "用 contract.yaml 宣告這個 repo 自己的治理需求與驗證入口。",
            ),
            _capability_row(
                "自動驗證層（Validator surface）",
                validator_status,
                ("合約已宣告不適用；理由：" + str(validator_surface_present.reasons[0]).replace("|", "\\|") + "。未表示已執行 validator。"
                 if validator_surface_present.value == "not_applicable"
                 else "檢查合約宣告的 validator 檔案。適用性未知時先確認需求。檔案存在後仍需驗證執行效果。"),
            ),
            _capability_row(
                "記憶工作流（Memory workflow）",
                _capability_status(
                    memory_workflow_surface.value,
                    present_values={"verified", "present", "available"},
                ),
                "顯示 memory 寫入/檢查流程是否有被觀測；不代表記憶內容已完整同步。",
            ),
        ]
    )

    if codex_hook_trust:
        for hook in codex_hook_trust["hooks"]:
            state = hook["state"]
            identity = hook["event"]
            if hook["group_index"] is not None:
                identity += f"[{hook['group_index']}:{hook['hook_index']}]"
            lines.append(_capability_row(
                f"Codex {identity}",
                f"{STATE_MEANINGS[state]}（{state}）",
                "本報告不啟動 app-server；可用下方命令診斷信任狀態。"
                "已信任仍不代表已執行或已收尾，須看既有 R1/R2 證據。",
            ))
        lines.append("Codex hook 信任診斷命令：" + codex_hook_trust["diagnostic_command"])

    lines.append("技術細項：")
    lines.append(
        _surface_line(
            "AI Governance framework checkout",
            framework_status,
            f"偵測到的導入型態是 {framework_topology.value}",
        )
    )
    lines.append(
        _surface_line(
            "Framework version freshness",
            str(framework_pin_freshness.value),
            "比較本地 framework 與本地已知 tracking ref；這不是遠端最新 head 的證明",
        )
    )
    lines.append(
        _surface_line(
            "Repo governance instructions",
            _present_absent(repo_specific_rules_present.value),
            "AGENTS.md 包含 agent 應遵守的 repo 專屬治理規則",
        )
    )
    lines.append(
        _surface_line(
            "Static framework files",
            str(static_self_contained.value),
            "檢查可見 framework 檔案是否足以提供靜態治理指引",
        )
    )
    lines.append(
        _surface_line(
            "Runtime-capable governance",
            str(runtime_capable.value),
            "這份 summary 不證明 runtime execution 已可用",
        )
    )
    lines.append(
        _surface_line(
            "Git hook framework root",
            str(hook_config_framework_root.value),
            "顯示本機 pre-commit/pre-push hooks 指向哪裡；hook 是本機狀態，不代表所有環境都強制執行",
        )
    )
    lines.append(
        _surface_line(
            "Domain contract",
            _present_absent(domain_contract_present.value),
            "contract.yaml 宣告 repo 專屬治理合約",
        )
    )
    lines.append(
        _surface_line(
            "Validator surface",
            validator_status,
            "validator 是 contract 宣告的 repo 專屬自動檢查",
        )
    )
    lines.append(
        _surface_line(
            "Memory workflow surface",
            str(memory_workflow_surface.value),
            "這份 summary 不推論 memory 是否完整同步",
        )
    )

    if missing_surfaces:
        lines.append("尚未導入或尚未被證明：")
        lines.extend(f"- {surface}: 需要後續處理，不能因此宣稱 full adoption" for surface in missing_surfaces)
    else:
        lines.append("尚未導入或尚未被證明：這份 report-only summary 沒有偵測到缺口。")

    lines.append("白話結論：")
    if user_facing_status.value == "full_candidate":
        lines.append(
            "- AI Governance 在可見的靜態表面上看起來已齊備，但 runtime enforcement 仍未被證明。"
        )
    elif user_facing_status.value == "partial":
        lines.append(
            "- AI Governance 是部分導入：核心表面已存在，但這個 repo 還不能宣稱完整導入。"
        )
    elif user_facing_status.value == "minimal":
        lines.append(
            "- AI Governance 指引已存在，但這個 repo 尚未導入完整 framework 表面。"
        )
    elif user_facing_status.value == "not_governed":
        lines.append("- 這個 repo 目前看起來尚未由 AI Governance 管理。")
    else:
        lines.append("- 導入狀態不明確，需要人工判讀。")

    if cannot_claim:
        lines.append("不能從這份 summary 宣稱：")
        lines.extend(f"- {item}" for item in cannot_claim)
    return lines


def _pin_reasons(adoption_report: AdoptionDoctorReport) -> list[str]:
    pin = adoption_report.submodule_pin
    reasons = list(pin.reasons)
    if pin.remote_tracking_ref:
        reasons.append(f"remote_tracking_ref={pin.remote_tracking_ref}")
    reasons.append(f"remote_tracking_freshness={pin.remote_tracking_freshness}")
    if pin.last_fetch:
        reasons.append(f"last_fetch={pin.last_fetch}")
    if pin.value == "current_vs_local_tracking":
        reasons.append("current_vs_local_tracking is not proof of true remote currentness")
    return reasons


def _bool_capability(
    value: bool | None,
    *,
    source: str,
    true_reason: str,
    false_reason: str,
    none_reason: str | None = None,
) -> CapabilityStatus:
    if value is True:
        return _capability("Verified", source, [true_reason])
    if value is False:
        return _capability("Failed", source, [false_reason])
    return _capability("Unproven", source, [none_reason or "check did not return a value"])


def _adoption_capabilities(adoption_report: AdoptionDoctorReport) -> dict[str, CapabilityStatus]:
    topology = adoption_report.adoption_class.value
    if topology == "unknown":
        topology_capability = _capability(
            "Unproven",
            "adoption_doctor.adoption_class",
            adoption_report.adoption_class.reasons or ["consumer topology could not be classified"],
        )
    else:
        topology_capability = _capability(
            "Detected",
            "adoption_doctor.adoption_class",
            [f"topology={topology}", *adoption_report.adoption_class.reasons],
        )

    self_contained = adoption_report.self_contained.value
    if self_contained == "yes":
        static_surface = _capability(
            "Verified",
            "adoption_doctor.self_contained",
            adoption_report.self_contained.reasons or ["static framework surface is self-contained"],
        )
    elif self_contained == "not_checked":
        static_surface = _capability(
            "Unproven",
            "adoption_doctor.self_contained",
            adoption_report.self_contained.reasons or ["static framework surface was not checked"],
        )
    else:
        static_surface = _capability(
            "Failed",
            "adoption_doctor.self_contained",
            adoption_report.self_contained.reasons or [f"static framework surface is {self_contained}"],
        )

    return {
        "topology": topology_capability,
        "static_runtime_surface": static_surface,
        "runtime_capable_static": _capability(
            "Unproven"
            if adoption_report.runtime_capable.value in {"not_checked", "unknown"}
            else ("Verified" if adoption_report.runtime_capable.value == "yes" else "Failed"),
            "adoption_doctor.runtime_capable",
            adoption_report.runtime_capable.reasons
            or [f"runtime_capable={adoption_report.runtime_capable.value}"],
        ),
    }


def _readiness_capabilities(readiness_report: object) -> dict[str, CapabilityStatus]:
    checks = getattr(readiness_report, "checks", {}) or {}
    capabilities: dict[str, CapabilityStatus] = {}
    for key in sorted(checks):
        capabilities[f"readiness.{key}"] = _bool_capability(
            checks.get(key),
            source=f"external_repo_readiness.checks.{key}",
            true_reason=f"{key}=true",
            false_reason=f"{key}=false",
        )

    capabilities["readiness.overall"] = _bool_capability(
        getattr(readiness_report, "ready", None),
        source="external_repo_readiness.ready",
        true_reason="external repo readiness returned ready=true",
        false_reason="external repo readiness returned ready=false",
    )
    return capabilities


def _external_runtime_execution_capability(
    repo: Path,
    adoption_report: object,
    readiness_report: object,
    hook_report: object,
    runtime_evidence: CapabilityStatus,
) -> CapabilityStatus:
    """Classify observed execution for an externally hosted runtime only.

    This status is intentionally separate from adoption_doctor.runtime_capable:
    it proves one retained, attributable smoke result under verified static
    prerequisites, not self-contained execution, hook enforcement, or release
    readiness.
    """
    dependency = getattr(getattr(adoption_report, "external_framework_dependency", None), "value", None)
    hook_root = getattr(getattr(adoption_report, "hook_config_framework_root", None), "value", None)
    if dependency != "observed" or hook_root != "external":
        return _capability(
            "Not Applicable",
            "governance_maturity_summary.external_runtime_execution",
            ["external runtime execution applies only when the framework dependency and hook root are external"],
        )
    if getattr(readiness_report, "ready", None) is not True:
        return _capability(
            "Unproven",
            "governance_maturity_summary.external_runtime_execution",
            ["external runtime prerequisites are not ready", *runtime_evidence.reasons],
        )
    if not getattr(hook_report, "valid", False):
        return _capability(
            "Unproven",
            "governance_maturity_summary.external_runtime_execution",
            ["external hook installation is not verified", *runtime_evidence.reasons],
        )
    if runtime_evidence.state == "Verified":
        evidence_path_text = next(
            (reason.removeprefix("evidence_path=") for reason in runtime_evidence.reasons if reason.startswith("evidence_path=")),
            None,
        )
        if not evidence_path_text:
            return _capability(
                "Unproven",
                "governance_maturity_summary.external_runtime_execution",
                ["retained runtime smoke does not expose an evidence path for framework identity binding"],
            )
        try:
            payload = json.loads(Path(evidence_path_text).read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return _capability(
                "Unproven",
                "governance_maturity_summary.external_runtime_execution",
                [f"runtime smoke evidence could not be re-read: {evidence_path_text}"],
            )
        configured_root = _read_hook_framework_root(repo)
        receipt_root = payload.get("framework_root") if isinstance(payload, dict) else None
        receipt_commit = payload.get("framework_commit") if isinstance(payload, dict) else None
        receipt_clean = payload.get("framework_worktree_clean") if isinstance(payload, dict) else None
        if configured_root is None or not isinstance(receipt_root, str) or not receipt_root.strip():
            return _capability(
                "Unproven",
                "governance_maturity_summary.external_runtime_execution",
                ["runtime smoke evidence lacks a framework root binding"],
            )
        try:
            bound_root = Path(receipt_root).resolve()
        except (OSError, RuntimeError):
            bound_root = None
        if bound_root != configured_root.resolve():
            return _capability(
                "Unproven",
                "governance_maturity_summary.external_runtime_execution",
                [f"runtime smoke framework root does not match current hook root: receipt={receipt_root} configured={configured_root}"],
            )
        current_commit = _git_stdout(configured_root, ["rev-parse", "HEAD"])
        if not isinstance(receipt_commit, str) or not receipt_commit or current_commit != receipt_commit:
            return _capability(
                "Unproven",
                "governance_maturity_summary.external_runtime_execution",
                [f"runtime smoke framework commit does not match current hook root: receipt={receipt_commit} configured={current_commit}"],
            )
        if receipt_clean is not True:
            return _capability(
                "Unproven",
                "governance_maturity_summary.external_runtime_execution",
                ["runtime smoke evidence was not produced from a clean framework worktree"],
            )
        current_status = _git_stdout(configured_root, ["status", "--porcelain=v1", "--untracked-files=all"])
        if current_status is None or current_status:
            detail = current_status or "Git worktree status unavailable"
            return _capability(
                "Unproven",
                "governance_maturity_summary.external_runtime_execution",
                [f"current hook framework worktree is not clean: {detail}"],
            )
        return _capability(
            "Verified",
            "governance_maturity_summary.external_runtime_execution",
            [
                "external dependency observed, hook installation verified, readiness verified, and latest attributable runtime smoke passed",
                f"framework_identity={configured_root}@{current_commit}",
                *runtime_evidence.reasons,
                "does not prove self-contained runtime governance, hook enforcement, CI/fleet enforcement, or release readiness",
            ],
        )
    return _capability(
        runtime_evidence.state,
        "governance_maturity_summary.external_runtime_execution",
        ["external runtime prerequisites are present but retained smoke evidence is not verified", *runtime_evidence.reasons],
    )


def _hook_capability(hook_report: object) -> CapabilityStatus:
    reasons: list[str] = []
    errors = list(getattr(hook_report, "errors", []) or [])
    warnings = list(getattr(hook_report, "warnings", []) or [])
    checks = getattr(hook_report, "checks", {}) or {}
    if errors:
        reasons.extend(errors)
    else:
        reasons.append("hook_install_validator returned valid=true")
    if warnings:
        reasons.extend(f"warning: {item}" for item in warnings)
    if checks:
        failed_checks = [key for key, ok in checks.items() if ok is False]
        if failed_checks:
            reasons.append("failed_checks=" + ",".join(sorted(failed_checks)))
    return _capability(
        "Verified" if getattr(hook_report, "valid", False) else "Failed",
        "hook_install_validator.validate_hook_install",
        reasons,
    )


def _validate_runtime_smoke_payload(
    payload: dict[str, object],
    *,
    repo_root: Path,
) -> tuple[list[str], datetime | None]:
    problems: list[str] = []
    if payload.get("result_schema") != EXTERNAL_REPO_SMOKE_RESULT_SCHEMA:
        problems.append(
            "result_schema must equal "
            f"{EXTERNAL_REPO_SMOKE_RESULT_SCHEMA!r}"
        )
    generated_at = _parse_utc_timestamp(payload.get("generated_at"))
    if generated_at is None:
        problems.append("generated_at must be an ISO-8601 timezone-aware timestamp")

    bool_fields = ("ok", "pre_task_ok", "session_start_ok", "framework_worktree_clean")
    for field_name in bool_fields:
        if not isinstance(payload.get(field_name), bool):
            problems.append(f"{field_name} must be bool")

    post_task_ok = payload.get("post_task_ok")
    if post_task_ok is not None and not isinstance(post_task_ok, bool):
        problems.append("post_task_ok must be bool or null")

    string_fields = ("repo_root", "plan_path")
    for field_name in string_fields:
        if not isinstance(payload.get(field_name), str) or not str(payload.get(field_name)).strip():
            problems.append(f"{field_name} must be non-empty string")
    if isinstance(payload.get("plan_path"), str):
        try:
            reported_plan = Path(str(payload["plan_path"])).resolve()
        except (OSError, RuntimeError):
            problems.append("plan_path must resolve to the target repo PLAN.md")
        else:
            expected_plan = (repo_root / "PLAN.md").resolve()
            if reported_plan != expected_plan:
                problems.append(f"plan_path must resolve to target repo PLAN.md: expected={expected_plan}")

    contract_path = payload.get("contract_path")
    if contract_path is not None and not isinstance(contract_path, str):
        problems.append("contract_path must be string or null")

    rules = payload.get("rules")
    if not isinstance(rules, list) or not all(isinstance(item, str) for item in rules):
        problems.append("rules must be list[str]")

    if not isinstance(payload.get("post_task_cases"), list):
        problems.append("post_task_cases must be list")
    framework_changes = payload.get("framework_worktree_changes")
    if not isinstance(framework_changes, list) or not all(
        isinstance(item, str) for item in framework_changes if isinstance(framework_changes, list)
    ):
        problems.append("framework_worktree_changes must be list[str]")
    else:
        framework_clean = payload.get("framework_worktree_clean")
        if framework_clean is True and framework_changes:
            problems.append("framework_worktree_clean=true requires framework_worktree_changes=[]")
        if framework_clean is False and not framework_changes:
            problems.append("framework_worktree_clean=false requires non-empty framework_worktree_changes")
    if not isinstance(payload.get("token_summary"), dict):
        problems.append("token_summary must be object")
    if not isinstance(payload.get("warnings"), list) or not all(isinstance(item, str) for item in payload.get("warnings", [])):
        problems.append("warnings must be list[str]")
    if not isinstance(payload.get("errors"), list) or not all(isinstance(item, str) for item in payload.get("errors", [])):
        problems.append("errors must be list[str]")

    if isinstance(payload.get("ok"), bool):
        ok = bool(payload["ok"])
        pre_task_ok = payload.get("pre_task_ok")
        session_start_ok = payload.get("session_start_ok")
        post_task_ok = payload.get("post_task_ok")
        errors = payload.get("errors")
        if ok and (
            pre_task_ok is not True
            or session_start_ok is not True
            or post_task_ok is False
            or payload.get("framework_worktree_clean") is not True
        ):
            problems.append(
                "ok=true requires pre_task_ok=true, session_start_ok=true, post_task_ok not false, and framework_worktree_clean=true"
            )
        if ok is False:
            check_failed = pre_task_ok is False or session_start_ok is False or post_task_ok is False
            has_errors = isinstance(errors, list) and bool(errors)
            if not (check_failed or has_errors):
                problems.append("ok=false requires non-empty errors or at least one failed smoke check")

    return problems, generated_at


def _runtime_smoke_admission_signature(
    payload: dict[str, object],
    shape_problems: list[str],
) -> str:
    """Return the normalized decision state that can change runtime admission."""
    if shape_problems:
        signature: dict[str, object] = {"admission": "invalid"}
    elif payload.get("ok") is False:
        signature = {"admission": "failed"}
    else:
        framework_root = payload.get("framework_root")
        if isinstance(framework_root, str) and framework_root.strip():
            try:
                canonical_root = str(Path(framework_root).resolve())
            except (OSError, RuntimeError):
                canonical_root = f"<unresolvable:{framework_root}>"
        else:
            canonical_root = "<missing>"
        signature = {
            "admission": "passed",
            "framework_root": canonical_root,
            "framework_commit": payload.get("framework_commit"),
        }
    return json.dumps(signature, sort_keys=True, separators=(",", ":"))


def _find_runtime_smoke_evidence(repo_root: Path) -> CapabilityStatus:
    evidence_dirs = [
        repo_root / "artifacts" / "evidence" / "test-results",
        repo_root / ".governance" / "evidence",
    ]
    matches: list[Path] = []
    for evidence_dir in evidence_dirs:
        if not evidence_dir.is_dir():
            continue
        for pattern in ("*external*smoke*.json", "*runtime*smoke*.json", "*smoke*.json"):
            matches.extend(path for path in evidence_dir.glob(pattern) if path.is_file())
    unique_matches = sorted({path.resolve() for path in matches})
    attributable_results: list[
        tuple[datetime, Path, dict[str, object], list[str]]
    ] = []
    incomplete_results: list[str] = []
    unattributed_results: list[Path] = []
    mismatched_results: list[str] = []
    unparsed: list[Path] = []
    for path in unique_matches:
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            unparsed.append(path)
            continue
        if isinstance(payload, dict):
            shape_problems, generated_at = _validate_runtime_smoke_payload(payload, repo_root=repo_root)
            reported_repo = payload.get("repo_root")
            if not reported_repo:
                unattributed_results.append(path)
                continue
            try:
                reported = Path(str(reported_repo)).resolve()
            except (OSError, RuntimeError):
                mismatched_results.append(f"{path} reported_repo_root={reported_repo}")
                continue
            if reported != repo_root.resolve():
                mismatched_results.append(f"{path} reported_repo_root={reported}")
                continue
            if generated_at is None:
                incomplete_results.append(
                    f"{path} invalid_shape={'; '.join(shape_problems)}"
                )
                continue
            attributable_results.append(
                (generated_at, path, payload, shape_problems)
            )
        else:
            unparsed.append(path)

    if incomplete_results:
        return _capability(
            "Detected",
            "governance_maturity_summary.runtime_evidence_lookup",
            [
                "incomplete smoke result shape prevents establishing the newest attributable "
                "runtime smoke result because at least one repo-attributable receipt has an "
                "unorderable generated_at; refusing to fall back to older evidence",
                *[
                    f"unorderable attributable receipt: {item}"
                    for item in incomplete_results[:3]
                ],
            ],
        )

    attributable_results = sorted(
        attributable_results,
        key=lambda item: (item[0], str(item[1])),
        reverse=True,
    )
    if attributable_results:
        latest_generated_at = attributable_results[0][0]
        latest_cohort = [
            item for item in attributable_results if item[0] == latest_generated_at
        ]
        latest_signatures = {
            _runtime_smoke_admission_signature(payload, shape_problems)
            for _, _, payload, shape_problems in latest_cohort
        }
        if len(latest_signatures) > 1:
            generated_at_text = latest_generated_at.isoformat().replace("+00:00", "Z")
            conflict_reasons = []
            for _, path, payload, shape_problems in latest_cohort[:3]:
                status = f"ok={payload.get('ok')}"
                if shape_problems:
                    status += "; invalid_shape=" + "; ".join(shape_problems)
                conflict_reasons.append(f"conflicting receipt: {path}; {status}")
            return _capability(
                "Detected",
                "governance_maturity_summary.runtime_evidence_lookup",
                [
                    "latest attributable runtime smoke timestamp cohort has conflicting "
                    "admission states; refusing to choose evidence by filename "
                    f"generated_at={generated_at_text}",
                    *conflict_reasons,
                ],
            )

        generated_at, path, payload, shape_problems = attributable_results[0]
        generated_at_text = generated_at.isoformat().replace("+00:00", "Z")
        if shape_problems:
            return _capability(
                "Detected",
                "governance_maturity_summary.runtime_evidence_lookup",
                [
                    "latest attributable runtime smoke result by reported generated_at "
                    f"has incomplete smoke result shape generated_at={generated_at_text}: {path}; "
                    + "; ".join(shape_problems)
                ],
            )
        ok = bool(payload["ok"])
        if ok is True:
            reasons = [
                "latest attributable runtime smoke result by reported generated_at "
                f"ok=true generated_at={generated_at_text}: {path}"
            ]
            reasons.append(f"evidence_path={path}")
            repo_value = payload.get("repo_root") if isinstance(payload, dict) else None
            if repo_value:
                reasons.append(f"reported_repo_root={repo_value}")
            return _capability("Verified", "governance_maturity_summary.runtime_evidence_lookup", reasons)
        errors = payload.get("errors") if isinstance(payload, dict) else None
        reason = (
            "latest attributable runtime smoke result by reported generated_at "
            f"ok=false generated_at={generated_at_text}: {path}"
        )
        if isinstance(errors, list) and errors:
            reason += "; errors=" + "; ".join(str(item) for item in errors[:3])
        return _capability(
            "Failed",
            "governance_maturity_summary.runtime_evidence_lookup",
            [reason],
        )

    if unique_matches:
        shown = [str(path) for path in unique_matches[:3]]
        if len(unique_matches) > 3:
            shown.append(f"... {len(unique_matches) - 3} more")
        mismatch_reasons = [f"repo_root mismatch: {item}" for item in mismatched_results[:3]]
        unattributed_reasons = [f"missing repo_root attribution: {path}" for path in unattributed_results[:3]]
        incomplete_reasons = [f"incomplete smoke result shape: {item}" for item in incomplete_results[:3]]
        return _capability(
            "Detected",
            "governance_maturity_summary.runtime_evidence_lookup",
            [
                "runtime-smoke-like filename(s) found, but no attributable ok=true/false result matched this repo",
                "Detected is filename-only and is not proof of runtime evidence",
                *mismatch_reasons,
                *unattributed_reasons,
                *incomplete_reasons,
                *shown,
            ],
        )
    return _capability(
        "Unproven",
        "governance_maturity_summary.runtime_evidence_lookup",
        [
            "no retained runtime-smoke evidence found under artifacts/evidence/test-results or .governance/evidence",
            "Unproven means missing evidence, not a failed runtime smoke",
        ],
    )


def _quote_path_for_command(path: Path) -> str:
    return '"' + str(path) + '"'


def _runtime_smoke_command(repo: Path, readiness_report: object) -> str:
    command = [
        "python",
        "governance_tools/external_repo_smoke.py",
        "--repo",
        _quote_path_for_command(repo),
    ]
    contract = getattr(readiness_report, "contract", None) or {}
    contract_path = contract.get("path") if isinstance(contract, dict) else None
    if contract_path:
        command.extend(["--contract", _quote_path_for_command(Path(str(contract_path)))])
    command.extend(["--format", "human"])
    return " ".join(command)


def _derive_owner_actions(
    *,
    repo: Path,
    adoption_report: AdoptionDoctorReport,
    readiness_report: object,
    hook_report: object,
    domain_contract_present: SummaryValue,
    runtime_evidence: CapabilityStatus,
) -> list[str]:
    actions: list[str] = []
    checks = getattr(readiness_report, "checks", {}) or {}
    if adoption_report.adoption_class.value == "unknown":
        actions.append("Confirm the consumer topology before applying adoption or update actions.")
    if checks.get("plan_present") is False:
        actions.append("Create or point AI Governance to a PLAN.md before claiming adoption readiness.")
    elif checks.get("plan_fresh_enough") is False:
        actions.append("Refresh PLAN.md or resolve its freshness errors before claiming readiness.")
    if checks.get("contract_resolved") is False or domain_contract_present.value is False:
        actions.append("Choose or create the domain contract before domain validation can be claimed.")
    elif checks.get("contract_files_complete") is False:
        actions.append("Add the missing contract documents, behavior overrides, or validators listed by readiness.")
    if checks.get("governance_drift_clean") is False:
        actions.append("Resolve governance drift findings before running runtime smoke as adoption evidence.")
    if checks.get("framework_release_compatible") is False:
        actions.append("Resolve framework release compatibility before claiming readiness.")
    elif checks.get("framework_version_current") is False:
        actions.append("Review framework version freshness before claiming current adoption.")
    if not getattr(hook_report, "valid", False):
        actions.append("Approve hook installation or remediation before any mutating hook action is run.")
    if runtime_evidence.state == "Failed":
        actions.append("Investigate the failed runtime smoke evidence before claiming runtime evidence.")
    elif runtime_evidence.state == "Detected":
        actions.append("Run runtime smoke again to replace filename-only or unattributed runtime evidence.")
    elif runtime_evidence.state == "Unproven":
        actions.append("Run the runtime smoke command before claiming runtime evidence.")
    return list(dict.fromkeys(actions))


def _derive_next_safe_command(
    *,
    repo: Path,
    readiness_report: object,
    hook_report: object,
    runtime_evidence: CapabilityStatus,
) -> str | None:
    checks = getattr(readiness_report, "checks", {}) or {}
    if checks.get("git_repo_present") is False:
        return None
    if checks.get("plan_present") is False or checks.get("contract_resolved") is False:
        return None
    if checks.get("contract_files_complete") is False:
        return None
    if checks.get("governance_drift_clean") is False:
        return None
    if getattr(readiness_report, "ready", None) is not True:
        return None
    if not getattr(hook_report, "valid", False):
        return None
    if runtime_evidence.state in {"Unproven", "Detected"}:
        return _runtime_smoke_command(repo, readiness_report)
    return None


def build_governance_maturity_summary(
    repo_root: str | Path,
    *,
    framework_root: str | Path | None = None,
) -> GovernanceMaturitySummary:
    # Lazy imports avoid the existing adopt_governance -> maturity-summary import path.
    from governance_tools.external_repo_readiness import assess_external_repo
    from governance_tools.hook_install_validator import validate_hook_install
    repo = Path(repo_root).resolve()
    framework = Path(framework_root).resolve() if framework_root is not None else None
    adoption_report = inspect_adoption(repo, framework_root=framework)
    readiness_report = assess_external_repo(repo, framework_root=framework)
    hook_report = validate_hook_install(repo, framework_root=framework)
    agents_report = assess_agents_calibration_maturity(repo)
    # Keep routine adoption/update reports deterministic and cheap. The explicit
    # CLI owns process startup; file presence alone never establishes trust.
    codex_hook_trust = inspect_codex_hook_trust(repo, query_server=False)
    domain_contract_present, validator_surface_present = _load_contract_surface(repo)
    repo_specific_present = _repo_specific_rules_present(agents_report.status)
    lock_consistency = _derive_lock_consistency(repo, framework)
    missing_surfaces = _derive_missing_surfaces(
        adoption_report,
        agents_report,
        domain_contract_present,
        validator_surface_present,
        lock_consistency,
    )
    signal_conflicts = _derive_conflicts(adoption_report)
    claim_ceiling = _derive_claim_ceiling(adoption_report, repo_specific_present)
    user_facing_status = _derive_user_facing_status(
        adoption_report,
        repo_specific_present,
        domain_contract_present,
        validator_surface_present,
        missing_surfaces,
        signal_conflicts,
    )
    framework_topology = _summary_value(
        adoption_report.adoption_class.value,
        "adoption_doctor.adoption_class",
        adoption_report.adoption_class.reasons,
    )
    static_self_contained = _summary_value(
        adoption_report.self_contained.value,
        "adoption_doctor.self_contained",
        adoption_report.self_contained.reasons,
    )
    runtime_capable = _summary_value(
        adoption_report.runtime_capable.value,
        "adoption_doctor.runtime_capable",
        adoption_report.runtime_capable.reasons,
    )
    hook_config_framework_root = _summary_value(
        adoption_report.hook_config_framework_root.value,
        "adoption_doctor.hook_config_framework_root",
        adoption_report.hook_config_framework_root.reasons,
    )
    framework_pin_freshness = _summary_value(
        adoption_report.submodule_pin.value,
        "adoption_doctor.submodule_pin",
        _pin_reasons(adoption_report),
    )
    agents_calibration = _summary_value(
        agents_report.status,
        "agents_calibration_maturity.status",
        [agents_report.reason],
    )
    repo_specific_rules_present = _summary_value(
        repo_specific_present,
        "agents_calibration_maturity.status",
        [agents_report.reason],
    )
    memory_workflow_surface = _summary_value(
        "not_checked",
        "governance_maturity_summary.memory_workflow_surface",
        ["memory consolidation completeness is not inferred by this summary"],
    )
    runtime_evidence = _find_runtime_smoke_evidence(repo)
    capability_states: dict[str, CapabilityStatus] = {}
    capability_states.update(_adoption_capabilities(adoption_report))
    capability_states.update(_readiness_capabilities(readiness_report))
    capability_states["hook_installation"] = _hook_capability(hook_report)
    capability_states["runtime_evidence"] = runtime_evidence
    external_runtime_execution = _external_runtime_execution_capability(
        repo,
        adoption_report,
        readiness_report,
        hook_report,
        runtime_evidence,
    )
    capability_states["external_runtime_execution"] = external_runtime_execution
    cannot_claim = _derive_cannot_claim(
        adoption_report,
        agents_report,
        lock_consistency,
        external_runtime_execution,
    )
    owner_actions = _derive_owner_actions(
        repo=repo,
        adoption_report=adoption_report,
        readiness_report=readiness_report,
        hook_report=hook_report,
        domain_contract_present=domain_contract_present,
        runtime_evidence=runtime_evidence,
    )
    next_safe_command = _derive_next_safe_command(
        repo=repo,
        readiness_report=readiness_report,
        hook_report=hook_report,
        runtime_evidence=runtime_evidence,
    )
    human_readable_adoption_summary = _derive_human_readable_adoption_summary(
        user_facing_status=user_facing_status,
        framework_topology=framework_topology,
        static_self_contained=static_self_contained,
        runtime_capable=runtime_capable,
        hook_config_framework_root=hook_config_framework_root,
        framework_pin_freshness=framework_pin_freshness,
        lock_consistency=lock_consistency,
        repo_specific_rules_present=repo_specific_rules_present,
        domain_contract_present=domain_contract_present,
        validator_surface_present=validator_surface_present,
        memory_workflow_surface=memory_workflow_surface,
        missing_surfaces=missing_surfaces,
        cannot_claim=cannot_claim,
        codex_hook_trust=codex_hook_trust,
    )

    return GovernanceMaturitySummary(
        report_version=REPORT_VERSION,
        repo_root=str(repo),
        report_only=True,
        user_facing_status=user_facing_status,
        framework_topology=framework_topology,
        static_self_contained=static_self_contained,
        runtime_capable=runtime_capable,
        hook_config_framework_root=hook_config_framework_root,
        framework_pin_freshness=framework_pin_freshness,
        lock_consistency=lock_consistency,
        agents_calibration=agents_calibration,
        repo_specific_rules_present=repo_specific_rules_present,
        domain_contract_present=domain_contract_present,
        validator_surface_present=validator_surface_present,
        memory_workflow_surface=memory_workflow_surface,
        human_readable_adoption_summary=human_readable_adoption_summary,
        missing_surfaces=missing_surfaces,
        signal_conflicts=signal_conflicts,
        claim_ceiling=claim_ceiling,
        cannot_claim=cannot_claim,
        capability_states=capability_states,
        owner_actions=owner_actions,
        next_safe_command=next_safe_command,
        codex_hook_trust=codex_hook_trust,
    )


def summary_to_dict(summary: GovernanceMaturitySummary) -> dict[str, object]:
    return summary.to_dict()


def format_human(summary: GovernanceMaturitySummary) -> str:
    lines = [
        "[governance_maturity_summary]",
        f"report_only              = {str(summary.report_only).lower()}",
        f"user_facing_status       = {summary.user_facing_status.value}",
        "user_facing_meaning      = " + " ".join(summary.user_facing_status.reasons),
        f"framework_topology       = {summary.framework_topology.value}",
        f"static_self_contained    = {summary.static_self_contained.value}",
        f"runtime_capable          = {summary.runtime_capable.value}",
        f"hook_config_framework_root = {summary.hook_config_framework_root.value}",
        f"framework_pin_freshness  = {summary.framework_pin_freshness.value}",
        f"lock_consistency         = {summary.lock_consistency.value}",
        f"agents_calibration       = {summary.agents_calibration.value}",
        f"repo_specific_rules      = {str(summary.repo_specific_rules_present.value).lower()}",
        f"domain_contract_present = {str(summary.domain_contract_present.value).lower()}",
        f"validator_surface        = {str(summary.validator_surface_present.value).lower()}",
        f"memory_workflow_surface  = {summary.memory_workflow_surface.value}",
        f"claim_ceiling            = {summary.claim_ceiling.value}",
        f"missing_surfaces         = {', '.join(summary.missing_surfaces) if summary.missing_surfaces else '<none>'}",
        f"signal_conflicts         = {len(summary.signal_conflicts)}",
        "claim_boundary           = "
        "report-only; does not prove full governance adoption, runtime self-contained execution, "
        "hook enforcement, memory completeness, domain correctness, or release readiness",
    ]
    if summary.human_readable_adoption_summary:
        lines.extend(summary.human_readable_adoption_summary)
    if summary.cannot_claim:
        lines.append("[cannot_claim]")
        lines.extend(f"- {item}" for item in summary.cannot_claim)
    lines.append("[capability_states]")
    for name, capability in summary.capability_states.items():
        lines.append(f"- {name}: {capability.state} (source={capability.source})")
        lines.extend(f"  reason: {reason}" for reason in capability.reasons)
    if summary.owner_actions:
        lines.append("[owner_actions]")
        lines.extend(f"- {item}" for item in summary.owner_actions)
    if summary.next_safe_command:
        lines.append(f"next_safe_command = {summary.next_safe_command}")
    if summary.signal_conflicts:
        lines.append("[signal_conflicts]")
        for conflict in summary.signal_conflicts:
            source_text = ", ".join(f"{key}={value}" for key, value in conflict.sources.items())
            lines.append(f"- {conflict.field}: {source_text}; action={conflict.action}")
    return "\n".join(lines)
