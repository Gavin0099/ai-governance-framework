"""Read-only F-7 adoption and evidence projection."""
from __future__ import annotations

from pathlib import Path
import re

from governance_tools import adoption_doctor, codex_hook_trust_status, f7_platforms, hook_host_probe
from governance_tools.governance_maturity_summary import _load_contract_surface, _yaml_validator_paths
from governance_tools.pre_push_installation_integrity import effective_hooks_dir


_HOSTS = {
    "claude": ("Claude Code", "claude_code"),
    "codex": ("Codex", "codex"),
    "copilot": ("Copilot CLI", "copilot_cli"),
    "vscode": ("Copilot for VS Code", "vscode_copilot"),
    "antigravity": ("Antigravity", "antigravity"),
}
# Define the minimum inventory independently of checkout availability.
_PRODUCT_ROLES = ("external_contract_repo", "submodule_consumer")
_CONDITIONAL_COMMON = {
    "memory_read", "compact_recovery", "dispatch_support", "mission_grant", "controller",
    "repair_delivery", "continuation", "handoff", "product_update_receipt",
}
_COMMON = {
    "framework_lock": ("框架版本鎖", "repo", "governance/framework.lock.json", "configuration", "F‑7"),
    "project_rules": ("工作樹規則", "repo", "AGENTS.md", "instructions", "F‑7"),
    "domain_contract": ("領域合約", "repo", "contract.yaml", "configuration", "產品維護者"),
    "domain_validator": ("領域驗證器", "contract", "contract.yaml", "product_plugin", "產品維護者"),
    "git_pre_commit": ("Git 提交 Hook", "git_hooks", "pre-commit", "git_hook", "F‑7"),
    "git_pre_push": ("Git 推送 Hook", "git_hooks", "pre-push", "git_hook", "F‑7"),
    "memory_write": ("Memory 寫入", "framework", "governance_tools/memory_record.py", "cli", "會話執行者"),
    "memory_read": ("Memory 讀回", "framework", "runtime_hooks/core/memory_delivery.py", "adapter", "平台維護者"),
    "compact_recovery": ("壓縮後恢復", "framework", "runtime_hooks/adapters/claude_code/compact_recovery_guard.py", "adapter", "平台維護者"),
    "model_dispatch": ("選模與派工", "framework", "governance_tools/model_select_dispatch.py", "cli", "主控"),
    "dispatch_support": ("派工支援", "framework", "governance_tools/dispatch_support.py", "dispatch_input", "主控"),
    "task_packet": ("任務封包", "framework", ".agent/templates/task_packet.md", "template", "主控"),
    "mission_grant": ("任務授權檢查", "framework", "governance_tools/mission_grant.py", "library", "主控"),
    "controller": ("交付主控", "framework", "governance_tools/orchestrator_dispatch.py", "cli", "主控"),
    "contract_validation": ("合約結構檢查", "framework", "governance_tools/contract_validator.py", "cli", "產品維護者"),
    "repair_delivery": ("交付返工", "framework", "governance_tools/orchestrator_delivery.py", "library", "主控"),
    "continuation": ("補位與續作", "framework", "governance_tools/orchestrator_status.py", "cli", "主控"),
    "handoff": ("交接", "framework", "governance_tools/closeout_handoff.py", "library", "交接雙方"),
    "closeout": ("會話收尾", "framework", "governance_tools/session_closeout_entry.py", "cli", "會話執行者"),
    "receipt": ("更新收據", "framework", "governance_tools/update_receipt.py", "library", "F‑7"),
    "product_update_receipt": ("產品更新收據", "repo", "governance/.update-receipt.json", "evidence", "F‑7"),
}
_IDENTITY = ("platform", "entrypoint", "model", "effort", "role", "task_kind", "tool_environment", "tier")
_RUN_IDENTITY = (
    "product_revision", "framework_revision", "host_id", "worktree_id", "entrypoint", "model", "effort",
    "run_id", "config_fingerprint",
)
_CONTINUATION_ZH = {"coordination": "協調", "waiting": "等待", "recovery": "復原"}
_CONTINUATION_REASON_ZH = {
    "native_authority_not_supplied": "缺少已核准的原生權限",
    "native_tool_unavailable": "原生工具不可用",
    "native_capability_unconfirmed": "原生能力待確認",
    "native_capability_and_authority_supplied": "已提供原生能力證據與授權參照",
}
_STATUS_ZH = {"PASS": "已證實", "FAIL": "有缺口", "UNKNOWN": "待查", "N/A": "不適用"}
_NEXT = {
    "missing": "由 F‑7 補齊已核准配置",
    "blocked": "依缺口說明排除阻擋後重新查詢",
    "disabled": "由設定擁有者確認是否維持停用",
    "host_missing": "在有對應宿主的環境重查",
    "host_version_unknown": "核對本機宿主版本後重查",
    "trust_gap": "由宿主使用者核對專案信任",
    "runtime_unknown": "在對應工作樹觀察一次適用的原生事件",
}


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _items(values: object) -> list[str]:
    return sorted({item for item in values if isinstance(item, str)}) if isinstance(values, (list, tuple)) else []



def common_catalog() -> dict[str, dict]:
    """List the known shared capabilities before examining installed files."""
    return {
        name: {"label": label, "source": side, "path": path, "entrypoint": entrypoint, "owner": owner,
               "operation": "inspect_present_file" if side != "contract" else "inspect_contract_declaration",
               "product_roles": list(_PRODUCT_ROLES),
               "applicability_source": ("product_contract" if side == "contract" else
                                          "task_or_platform_authority" if name in _CONDITIONAL_COMMON else "product_role"),
               "target_path": path if side == "framework" else f"scripts/hooks/{path}" if side == "git_hooks" else None}
        for name, (label, side, path, entrypoint, owner) in _COMMON.items()
    }


def _common_resources(repo: Path, framework: Path, target: Path | None, repo_role: str | None) -> dict:
    catalog = common_catalog()
    try:
        hooks = effective_hooks_dir(repo, safe_directory=True)
    except OSError:
        hooks = None
    _, validators = _load_contract_surface(repo)
    validator_paths = _yaml_validator_paths(repo / "contract.yaml")
    roots = {"repo": repo, "framework": framework, "git_hooks": hooks, "contract": repo}
    resources = {}
    for name, spec in catalog.items():
        side = spec["source"]
        root = roots[side]
        path = root / spec["path"] if root is not None else None
        template = target / spec["target_path"] if target is not None and spec["target_path"] else None
        present = path.is_file() if path is not None else None
        target_present = template.is_file() if template is not None else None
        applicable = repo_role in spec["product_roles"] if repo_role is not None and repo_role != "blocked" else None
        # The product contract owns plugin applicability. Template/source
        # presence only locates the implementation and cannot confer approval.
        if name in _CONDITIONAL_COMMON and applicable is True:
            applicable = None
        if name == "domain_validator" and applicable is not False:
            if validators.value == "not_applicable":
                applicable = False
            elif validators.value is True or isinstance(validator_paths, list) and validator_paths:
                applicable = True if validators.value != "unknown" else None
            else:
                applicable = None
            present = validators.value if isinstance(validators.value, bool) else None
        if name == "domain_contract" and repo_role == "submodule_consumer" and not present:
            applicable = None
        availability = "PRESENT" if present else "MISSING_FROM_INSTALLED" if present is False and target_present else "UNKNOWN"
        if applicable is False:
            action = None
        elif name == "domain_validator" and (applicable is None or present is False):
            action = "核對領域合約的驗證器宣告與檔案"
        elif availability == "MISSING_FROM_INSTALLED":
            action = "核對更新後的框架與安裝入口"
        elif availability == "UNKNOWN":
            action = "查核所列來源與工作樹配置"
        else:
            action = None
        resources[name] = {
            **spec, "applicable": applicable, "file_present": present,
            "target_file_present": target_present, "target_availability": "PRESENT" if target_present else "UNKNOWN",
            "installed_availability": availability, "working_status": "UNKNOWN", "next_action": action,
            "evidence": {"installed": str(path) if path is not None else None,
                         "target": str(template) if template is not None else None},
        }
        if name == "domain_validator":
            resources[name].update(declaration_result=validators.value, declaration_reasons=validators.reasons,
                                   declared_paths=[str(item) for item in validator_paths] if isinstance(validator_paths, list) else [])
    return resources

def _support_readback(audit: dict | None, source_available: bool) -> dict:
    supplied = _dict(_dict(audit).get("dispatch_support"))
    decisions = []
    records = supplied.get("decisions", [])
    for raw in records if isinstance(records, list) else []:
        if not isinstance(raw, dict):
            continue
        identity = _dict(raw.get("identity"))
        state = _text(raw.get("state"))
        acceptance = _text(raw.get("acceptance"))
        continuation = _dict(raw.get("continuation"))
        decisions.append({
            "identity": {key: _text(identity.get(key)) for key in _IDENTITY},
            "responsible": _text(raw.get("responsible")),
            "reason": _text(raw.get("reason")),
            "when": _text(raw.get("when")),
            "reported_state": state if state in {"RECOMMENDED", "SELECTED", "APPLIED", "UNCONFIRMED", "DISABLED", "BLOCKED", "NOT_APPLICABLE"} else "UNKNOWN",
            "reported_acceptance": acceptance if acceptance in {"ACCEPTED", "REJECTED", "NOT_OBSERVED"} else "UNKNOWN",
            "verified_adoption": "UNKNOWN",
            "verified_success": "UNKNOWN",
            "checkpoint_ref": _text(raw.get("checkpoint_ref")),
            "handoff_reason": _text(raw.get("handoff_reason")),
            "continuation": {
                name: {key: _text(assignment.get(key))
                       for key in ("responsible", "reason", "when", "authority_ref", "tool")}
                for name in _CONTINUATION_ZH if (assignment := _dict(continuation.get(name)))
            },
            "capabilities": {
                name: {"status_at_dispatch": _text(item.get("status")), "reason": _text(item.get("reason")),
                       "evidence_refs": _items(item.get("evidence_refs")), "valid_until": _text(item.get("valid_until"))}
                for name, item in _dict(raw.get("capabilities")).items()
                if isinstance(name, str) and isinstance(item, dict)
            },
        })
    return {"entry_present": source_available, "configured_for_current_task": "UNKNOWN",
            "source": "caller_supplied_dispatch_audit" if supplied else None,
            "task_packet_ref": _text(supplied.get("task_packet_ref")), "decisions": decisions}



def _compatibility_only_block(row: dict) -> bool:
    """Recognize a backend refusal caused solely by unverified host events."""
    if (row.get("status") != "blocked"
            or row.get("reason") != "One or more requested events cannot be safely configured."):
        return False
    unconfigured = set(_items(row.get("requested"))) - set(_items(row.get("configured")))
    missing_events = set(_items(row.get("missing_events")))
    local_events = set(_items(row.get("observed_events")))
    event_gaps = _dict(row.get("event_gaps"))
    # The planner keys Memory's host gap by capability, separately from
    # tool events. Require an exact local start binding before treating the
    # missing host schema as uncertainty rather than missing configuration.
    if "memory_delivery" in event_gaps:
        memory = _dict(_dict(row.get("capabilities")).get("memory_delivery"))
        if ("memory_delivery" not in unconfigured or memory.get("configured") is not True
                or memory.get("opt_in") is not True or memory.get("observed_events") != ["SessionStart"]):
            return False
        local_events.add("memory_delivery")
        missing_events.add("memory_delivery")
    return bool(unconfigured and missing_events and event_gaps
                and not row.get("unsupported_events")
                and unconfigured <= set(_items(row.get("observed")))
                and all(isinstance(reason, str) and reason.startswith("UNVERIFIED: ") for reason in event_gaps.values())
                and missing_events <= event_gaps.keys() <= local_events)

def _host_row(row: dict, observed: dict, host: dict, compatibility: dict, catalog: dict, prior: dict, goal_source: str | None = None) -> dict:
    requested = _items(row.get("requested"))
    configured = sorted(set(requested) & set(_items(row.get("configured"))))
    disabled = _items(row.get("disabled"))
    observed_capabilities = _items(row.get("observed"))
    unconfigured = sorted(set(requested) - set(configured))
    compatibility_pending = _compatibility_only_block(row)
    unverified_caps = unconfigured if compatibility_pending else []
    gaps = [] if compatibility_pending else unconfigured
    state = row.get("status")
    if compatibility_pending:
        installed = "UNKNOWN"
    elif requested:
        installed = "N/A" if state == "disabled" else "FAIL" if gaps or state == "blocked" else "PASS"
    else:
        installed = observed.get("installed", "UNKNOWN")
    if installed not in _STATUS_ZH:
        installed = "UNKNOWN"
    # The routine check does not query a running host for trust/loaded state.
    # Surface negative trust observations separately; a historical pass cannot
    # certify the current target configuration or worktree.
    trust = "FAIL" if observed.get("trusted_or_loaded") == "FAIL" else "UNKNOWN"
    version = _text(host.get("version"))
    source = _text(host.get("source"))
    host_state = "detected" if version else "host_version_unknown" if source else "host_missing"
    next_key = state if state in {"blocked", "disabled"} else host_state if requested and not version else (
        "missing" if gaps else "trust_gap" if trust == "FAIL" else "runtime_unknown" if installed == "PASS" else None
    )
    native_risk = (f7_platforms.claude_load_risk(row, row.get("host_version"))
                   or f7_platforms.claude_load_risk(row, version))
    previous_targets = set(_items(prior.get("requested")))
    previous_configured = set(_items(prior.get("configured")))
    previous_pending = _compatibility_only_block(prior)
    actual = _dict(row.get("capabilities"))
    before = _dict(prior.get("capabilities"))
    capabilities = {}
    for cap in sorted(set(catalog) | set(requested) | set(disabled) | set(actual)):
        definition, detail, old = _dict(catalog.get(cap)), _dict(actual.get(cap)), _dict(before.get(cap))
        supported = definition.get("supported")
        classification = _text(detail.get("classification")) or _text(definition.get("classification")) or (
            "supported" if supported is True else "unsupported" if supported is False else "unclassified")
        configured_now = detail.get("configured") if detail else (
            cap in configured if cap in requested and cap not in unverified_caps else None)
        configured_before = old.get("configured") if old else (
            cap in previous_configured if cap in previous_targets and (not previous_pending or cap in previous_configured) else None)
        capabilities[cap] = {
            "supported": True if classification == "supported" else False if classification == "unsupported" else None,
            "classification": classification, "status": _text(detail.get("status")) or "unknown",
            "reason": _text(detail.get("reason")) or _text(definition.get("reason")),
            "authorized": cap in requested and goal_source != "historical_checkpoint",
            "requested": cap in requested, "eligible": detail.get("eligible") is True,
            "write_goal": cap in _items(row.get("write_goals")) and goal_source != "historical_checkpoint",
            "disabled": cap in disabled or detail.get("status") == "disabled",
            "observed": cap in observed_capabilities or bool(detail.get("observed_events")),
            "observed_events": _items(detail.get("observed_events")),
            "expected_events": _items(detail.get("expected_events")),
            "configured": configured_now if type(configured_now) is bool else None,
            "previously_configured": configured_before if type(configured_before) is bool else None,
            "host_status": _text(detail.get("host_status")) or "unknown",
            "operation": "platform_opt_in" if cap == "memory_delivery" else "platform_hook_configuration",
        }
        if cap == "memory_delivery":
            opt_in = detail.get("opt_in")
            capabilities[cap]["opt_in"] = opt_in if type(opt_in) is bool else None
    if not requested and any(item["configured"] is True and not item["disabled"] for item in capabilities.values()):
        installed = "PASS"
    event_gaps = {name: reason for name, reason in _dict(row.get("event_gaps")).items()
                  if isinstance(name, str) and isinstance(reason, str)}
    unsupported = {name: reason for name, reason in event_gaps.items()
                   if reason.startswith("UNSUPPORTED: ") or reason == "The installed hook schema does not expose this event."}
    unsupported.update({name: reason for name, reason in _dict(row.get("unsupported_events")).items()
                        if isinstance(name, str) and isinstance(reason, str)})
    unsupported.update({name: reason for name, reason in _dict(row.get("deferred_unsupported_events")).items()
                        if isinstance(name, str) and isinstance(reason, str) and name not in _items(row.get("events"))})
    next_owner = None
    next_action = _NEXT.get(next_key)
    if state == "partial" and row.get("deferred_targets"):
        next_owner, next_action = "產品維護者", "先核對待處理項目的宿主支援與前置條件，保留已配置項"
    elif next_key == "blocked":
        if any(reason.startswith("Missing adapter scripts:") for reason in event_gaps.values()):
            next_owner, next_action = "框架維護者", "核對目標框架版本與所列轉接程式後重查"
        elif any(reason.startswith("UNVERIFIED:") for reason in event_gaps.values()):
            next_owner, next_action = "平台維護者", "核對目前宿主版本與所列事件的相容性後重查"
        elif event_gaps:
            next_owner, next_action = "產品維護者", "依所列事件檢查工作樹配置後重查"
        else:
            next_owner, next_action = "設定擁有者", "依阻擋原因核對既有設定與檔案後重查"
    elif next_key in {"host_missing", "host_version_unknown"}:
        next_owner = "平台維護者"
    elif next_key in {"trust_gap", "runtime_unknown"}:
        next_owner = "平台使用者"
    elif next_key == "disabled":
        next_owner, next_action = "設定擁有者", "確認是否維持停用"
    elif next_key == "missing":
        next_owner, next_action = "F‑7", "補齊已核准配置"
    if native_risk:
        next_owner, next_action = "平台維護者", "核對 Claude 版本及原生 SessionStart，保留既有保護設定"
    known_events = set(_items(row.get("events"))) - set(unsupported)
    local_events = set(_items(row.get("observed_events")))
    missing_local = set(_items(row.get("missing_events"))) - local_events
    local_binding = "PASS" if known_events and known_events <= local_events else "FAIL" if missing_local else "UNKNOWN"
    return {
        "capabilities": capabilities,
        "unclassified_capabilities": sorted(cap for cap, detail in capabilities.items()
                                            if detail["classification"] == "unclassified"),
        "unsupported_capabilities": sorted(cap for cap, detail in capabilities.items()
                                           if detail["classification"] == "unsupported"),
        "observed_configured": sorted(cap for cap, detail in capabilities.items() if detail["configured"] is True),
        "goal_requested": requested, "authorized": requested if goal_source != "historical_checkpoint" else [],
        "configured": configured, "gaps": gaps, "disabled": disabled,
        "existing_observed_capabilities": observed_capabilities,
        "configuration_status": "unverified" if compatibility_pending else _text(state) or "unknown",
        "reconciliation_status": _text(state) or "unknown", "configuration_reason": _text(row.get("reason")),
        "config_path": _text(row.get("location")), "event_gaps": event_gaps,
        "native_load_risk": native_risk,
        "local_binding_status": local_binding, "unverified_capabilities": unverified_caps,
        "unsupported_events": unsupported,
        "unverified_events": {name: reason for name, reason in event_gaps.items() if reason.startswith("UNVERIFIED: ")},
        "host": {"status": host_state, "version": version, "source": source,
                 "compatibility": _text(compatibility.get("status")),
                 "entrypoints": host.get("entrypoints", [])},
        "installed": installed, "trusted_or_loaded": trust, "triggered": "UNKNOWN", "executed": "UNKNOWN",
        "delivered": "UNKNOWN", "effective": "UNKNOWN",
        "next_owner": next_owner, "next_action": next_action,
    }



_CODEX_TRUST_ACTIONS = {
    "not_installed": "由 F‑7 規劃是否配置此事件。",
    "installed_not_loaded": "從 Codex 使用的工作樹重新載入後重查。",
    "installed_untrusted": "在 Codex 核對此 Hook 的來源與命令，再由使用者決定信任。",
    "installed_modified": "比對信任後的定義差異，確認變更後再由使用者決定信任。",
    "installed_trusted": None,
    "disabled": "檢查停用設定，由設定擁有者決定是否維持停用。",
    "trust_unknown": "核對 Codex 是否可讀取本工作樹；修正所列診斷原因後再查。",
}


def _codex_trust_projection(repo: Path, *, query_server: bool) -> dict:
    source = codex_hook_trust_status.inspect_codex_hook_trust(repo, timeout_seconds=2.0, query_server=query_server)
    meanings = {**codex_hook_trust_status.STATE_MEANINGS, "disabled": "Codex 已停用此 Hook"}
    hooks = []
    linked = source.get("linked_worktree") is True
    for item in source.get("hooks", []):
        reported = item.get("state")
        state = reported if reported in meanings else "trust_unknown"
        enabled = item.get("enabled")
        if enabled is False:
            state = "disabled"
        action = _CODEX_TRUST_ACTIONS[state]
        if not query_server and state == "trust_unknown":
            action = "如需即時信任狀態，執行下方既有唯讀診斷。"
        if linked and state == "installed_not_loaded":
            action = "改從 Codex 使用的主工作樹或獨立 clone 重查。"
        hooks.append({"event": item["event"], "group_index": item["group_index"], "hook_index": item["hook_index"],
                      "state": state, "label": meanings[state], "reported_trust_state": reported,
                      "enabled": enabled, "reason": item.get("reason"), "next_action": action})
    states = {hook["state"] for hook in hooks}
    gap_states = {"disabled", "installed_not_loaded", "installed_untrusted", "installed_modified"}
    status = "FAIL" if states & gap_states else "PASS" if states == {"installed_trusted"} else "UNKNOWN"
    return {"status": status, "hooks": hooks, "repo_root": str(repo), "config_path": ".codex/hooks.json",
            "source": "codex_hook_trust_status", "live_query_requested": query_server,
            "probe_attempted": source.get("probe_attempted") is True,
            "linked_worktree": linked, "linked_worktree_warning": source.get("linked_worktree_warning"),
            "diagnostic_command": source.get("diagnostic_command"), "claim_boundary": source.get("claim_boundary")}

def build_report(repo: Path, framework: Path, platforms: dict, *, audit: dict | None = None,
                 include_codex_trust: bool = False, query_codex_trust: bool = False) -> dict:
    """Build a local snapshot, optionally reading Codex trust through its diagnostic."""
    repo, framework = repo.resolve(), framework.resolve()
    catalog = f7_platforms.capability_catalog()
    hosts = hook_host_probe.probe_hosts(native_events=False)
    versions = {name: _dict(hosts.get(name)).get("version") for name in _HOSTS}
    doctor = adoption_doctor.diagnose_hooks(repo, framework, detected_versions=versions, query_codex_trust=False)
    configured = _dict(platforms.get("platforms"))
    prior = _dict(_dict(platforms.get("before")).get("platforms"))
    diagnosed = _dict(doctor.get("platforms"))
    compatibility = _dict(doctor.get("version_compatibility"))
    goal_source = _text(platforms.get("goal_source"))
    rows = {
        name: _host_row(_dict(configured.get(name)), _dict(diagnosed.get(doctor_name)),
                        _dict(hosts.get(name)), _dict(compatibility.get(name)), catalog.get(name, {}),
                        _dict(prior.get(name)), goal_source)
        for name, (_, doctor_name) in _HOSTS.items()
    }
    codex_parser_blocked = rows["codex"]["configuration_reason"] == f7_platforms.CODEX_TOML_UNAVAILABLE
    if (include_codex_trust or query_codex_trust) and not codex_parser_blocked:
        trust = _codex_trust_projection(repo, query_server=query_codex_trust)
        rows["codex"].update(hook_trust=trust, trusted_or_loaded=trust["status"])
    unclassified = sorted(set(configured) - set(rows))
    supplied_target = platforms.get("target_root")
    target = Path(supplied_target).resolve() if isinstance(supplied_target, (str, Path)) and supplied_target else None
    role = _text(platforms.get("repo_role"))
    resources = _common_resources(repo, framework, target, role)
    unclassified_capabilities = {name: row["unclassified_capabilities"] for name, row in rows.items()
                                 if row["unclassified_capabilities"]}
    authorized = sum(len(row["authorized"]) for row in rows.values())
    configured_count = sum(len(row["configured"]) for row in rows.values())
    return {
        "repo_root": str(repo), "framework_root": str(framework), "report_only": True,
        "capability_catalog": catalog, "platforms": rows, "common_resources": resources,
        "repo_role": role, "common_catalog": common_catalog(),
        "target_root": str(target) if target is not None else None,
        "target_revision": _text(platforms.get("target_revision")),
        "inventory": {"authorized": authorized, "configured": configured_count,
                      "goal_source": goal_source, "goal_count": sum(len(row["goal_requested"]) for row in rows.values()),
                      "observed_configured": sum(len(row["observed_configured"]) for row in rows.values()),
                      "gaps": sum(len(row["gaps"]) for row in rows.values()),
                      "unverified": sum(len(row["unverified_capabilities"]) for row in rows.values()),
                      "supported": sum(item["supported"] is True for row in catalog.values() for item in row.values()),
                      "unsupported": sum(item["supported"] is False for row in catalog.values() for item in row.values()),
                      "explicitly_disabled": sum(len(row["disabled"]) for row in rows.values()),
                      "unclassified_platforms": unclassified, "unclassified_capabilities": unclassified_capabilities},
        "planned_files": _items(platforms.get("planned_files")), "changed_files": _items(platforms.get("changed_files")),
        "platform_configuration_complete": (platforms.get("complete") is True and not unclassified
                                            and not unclassified_capabilities),
        "dispatch_support": _support_readback(audit, resources["dispatch_support"]["file_present"] is True),
    }


def format_report(report: dict) -> list[str]:
    """Render the compact local snapshot alongside F-7's existing adoption table."""
    stats = report["inventory"]
    historical = stats.get("goal_source") == "historical_checkpoint"
    denominator = stats.get("goal_count", stats["authorized"]) if historical else stats["authorized"]
    configured = f"{stats['configured']}/{denominator}" if denominator else "不適用（本次無核准配置目標）"
    caption = "前次核准目標重查（未授予寫入權）" if historical else "本次核准的平台能力已配置"
    lines = [f"本機工作樹　{report['repo_root']}", f"框架來源　{report['framework_root']}",
             f"{caption}　{configured}"]
    if report["target_revision"]:
        lines.append("目標框架版本　" + report["target_revision"])
    for resource in report["common_resources"].values():
        if resource["installed_availability"] == "MISSING_FROM_INSTALLED" and resource["applicable"] is not False:
            lines.append(f"共用能力缺口　{resource['label']}（{resource['path']}）；{resource['owner']} {resource['next_action']}")
    if stats["unclassified_platforms"]:
        lines.append("需要分類的平台　" + "、".join(stats["unclassified_platforms"]))
    for name, row in report["platforms"].items():
        title = _HOSTS[name][0]
        host = row["host"]["version"] or ("版本未辨識" if row["host"]["source"] else "未偵測到宿主")
        configured_names = "、".join(row["observed_configured"]) or "待查"
        lines.append(f"{title} （{host}）　已配置 {configured_names}，信任或載入 {_STATUS_ZH[row['trusted_or_loaded']]}，"
                     f"實際生效 {_STATUS_ZH[row['effective']]}")
        entrypoints = row["host"].get("entrypoints", [])
        for entry in entrypoints:
            if len(entrypoints) == 1 and entry["executed"]:
                continue
            state = "已執行版本探測" if entry["executed"] else "僅靜態發現"
            version = entry["version"] or "版本未知"
            lines.append(f"  宿主入口　{entry['id']} / {entry['source']} / {version}（{state}）")
        if row.get("native_load_risk"):
            lines.append("  載入風險　" + row["native_load_risk"])
        trust = row.get("hook_trust")
        if trust:
            for item in trust["hooks"]:
                identity = item["event"]
                if item["group_index"] is not None:
                    identity += f" [{item['group_index']}:{item['hook_index']}]"
                text = f"  {identity}　{item['label']}"
                if item["reason"]:
                    text += "　" + item["reason"]
                lines.append(text)
                if item["next_action"]:
                    lines.append("    下一步　" + item["next_action"])
            if not trust["live_query_requested"] and trust["diagnostic_command"] and any(
                item["state"] == "trust_unknown" for item in trust["hooks"]
            ):
                lines.append("  Codex 即時診斷　" + trust["diagnostic_command"])
        if row["gaps"]:
            lines.append("  待處理　" + ", ".join(row["gaps"]))
        if row["unverified_capabilities"]:
            lines.append("  本機綁定已確認，宿主相容性待查　" + ", ".join(row["unverified_capabilities"]))
        if row["disabled"]:
            lines.append("  已指定停用　" + ", ".join(row["disabled"]))
        if row["unclassified_capabilities"]:
            lines.append("  需要分類　" + ", ".join(row["unclassified_capabilities"]))
        if row["unsupported_events"]:
            lines.append("  此宿主不支援　" + ", ".join(row["unsupported_events"]))
        if row["unverified_events"]:
            lines.append("  此宿主相容性待確認　" + ", ".join(row["unverified_events"]))
        if row["configuration_status"] in {"blocked", "disabled", "partial"} and row["configuration_reason"]:
            lines.append("  配置原因　" + row["configuration_reason"])
        if row["configuration_status"] in {"blocked", "missing", "unverified", "partial"}:
            for event, reason in row["event_gaps"].items():
                lines.append(f"  {event}　{reason}")
        if row["next_action"]:
            lines.append(f"  下一步　{row['next_owner']} {row['next_action']}")
    dispatch = report["dispatch_support"]
    if dispatch["source"]:
        lines.append("本次分工讀回（來自所提供的派工紀錄，採用及成功待查）")
        for item in dispatch["decisions"]:
            owner = {"controller": "主控", "worker": "執行者"}.get(item["responsible"], "待分配")
            label = {"RECOMMENDED": "建議", "SELECTED": "已選定", "APPLIED": "紀錄稱已送交", "UNCONFIRMED": "送達未確認",
                     "BLOCKED": "有阻擋", "DISABLED": "停用", "NOT_APPLICABLE": "不適用"}.get(item["reported_state"], "待查")
            why = {"planning_and_decomposition_qualified": "規劃及拆分有合格證據",
                   "planning_or_decomposition_unconfirmed": "規劃或拆分待確認",
                   "required_tools_unavailable": "缺少所需工具", "controller_plan_required": "需先取得主控計畫"}.get(item["reason"])
            when = "，執行前介入" if item["when"] == "before_executor" else ""
            lines.append(f"  {owner}　{label}{when}" + (f"，{why}" if why else ""))
            if item["handoff_reason"]:
                reason = "模型接收收據未驗證" if item["handoff_reason"] == "model_receipt_unverified" else item["handoff_reason"]
                lines.append("    送達狀態原因　" + reason)
            for name, assignment in item["continuation"].items():
                owner = {"controller": "主控", "native": "宿主原生功能"}.get(assignment["responsible"], "待分配")
                trigger = {"during_current_invocation": "本次呼叫期間", "on_restart": "恢復時"}.get(assignment["when"], "時機待查")
                reason = _CONTINUATION_REASON_ZH.get(assignment["reason"], "依據待查")
                lines.append(f"    {_CONTINUATION_ZH[name]} - {owner} / {trigger} / {reason}")
            if item["checkpoint_ref"]:
                lines.append("    續作檢查點 - " + item["checkpoint_ref"])
    else:
        lines.append("本次分工　尚無派工紀錄")
    return lines



def _experiment_capabilities(value: object) -> list[str] | None:
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(item, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", item) is None for item in value
    ):
        return None
    return _items(value)

def project_experiment(baseline: dict, event: dict | None = None, comparison: dict | None = None) -> dict:
    """Organize supplied experiment records without elevating them to verified outcomes."""
    identity = {key: _text(_dict(baseline.get("identity")).get(key)) for key in _RUN_IDENTITY}
    event = _dict(event)
    bound = bool(all(identity.values()) and all(_dict(event.get("identity")).get(key) == value
                                                for key, value in identity.items()))
    opportunity = event.get("opportunity") if bound else None
    origin = _text(event.get("source")) if bound else None
    triggered = bool(bound and opportunity is True and origin and _text(event.get("event_ref")))
    executed = bool(triggered and _text(event.get("executor_ref")))
    delivered = bool(executed and _text(event.get("receiver_ref")) and _text(event.get("receipt_ref")))
    effective = bool(delivered and _text(event.get("effect_ref")))
    if event and not bound:
        observation = "identity_mismatch_or_incomplete"
    elif opportunity is False:
        observation = "no_trigger_opportunity"
    elif opportunity is True and not triggered:
        observation = "event_not_observed"
    elif executed and not delivered:
        observation = "receiver_or_receipt_missing"
    else:
        observation = "supplied_observation" if triggered else "unknown"
    comparison = _dict(comparison)
    group = _text(baseline.get("group"))
    overlap = _experiment_capabilities(baseline.get("control_overlap"))
    required = _experiment_capabilities(baseline.get("required"))
    loaded = _experiment_capabilities(baseline.get("loaded"))
    disabled = _experiment_capabilities(baseline.get("disabled", []))
    inconsistent = sorted(set(loaded or []) & set(disabled or []))
    missing = sorted(set(required or []) - set(loaded or []))
    if group not in {"native", "governance"}:
        group_status, reason, capabilities = "insufficient_evidence", "group_or_comparison_evidence_incomplete", []
    elif inconsistent:
        group_status, reason, capabilities = "not_comparable", "capabilities_both_loaded_and_disabled", inconsistent
    elif group == "native" and overlap:
        group_status, reason, capabilities = "not_comparable", "native_group_contaminated", overlap
    elif group == "governance" and required and loaded is not None and missing:
        group_status, reason, capabilities = "not_comparable", "required_capabilities_not_loaded", missing
    elif (not bound or not effective or not _text(comparison.get("evidence_ref")) or loaded is None or disabled is None
          or (group == "governance" and not required) or (group == "native" and overlap is None)):
        group_status, reason, capabilities = "insufficient_evidence", "group_or_comparison_evidence_incomplete", []
    else:
        group_status, reason, capabilities = "eligible_for_further_assessment", "reported_group_checks_pass", []
    group_result = {"group": group, "status": group_status, "reason": reason, "affected_capabilities": capabilities}
    return {
        "before": {"identity": identity, "group": group, "required": required, "implemented": _items(baseline.get("implemented")),
                   "applicable": _items(baseline.get("applicable")), "configured": _items(baseline.get("configured")),
                   "loaded": loaded, "disabled": disabled, "control_overlap": overlap,
                   "authorization_ref": _text(baseline.get("authorization_ref")),
                   "assignment_ref": _text(baseline.get("assignment_ref"))},
        "during": {"observation": observation, "opportunity": opportunity if type(opportunity) is bool else None,
                   "source": origin, "triggered": "REPORTED" if triggered else "UNKNOWN",
                   "executed": "REPORTED" if executed else "UNKNOWN", "delivered": "REPORTED" if delivered else "UNKNOWN",
                   "effective": "REPORTED" if effective else "UNKNOWN"},
        "group_assessment": group_result,
        "after": {"benefit": "INSUFFICIENT_EVIDENCE", "comparison_ref": _text(comparison.get("evidence_ref")),
                  "comparison_status": group_status if group else
                  "requires_independent_comparison" if comparison else "no_comparison"},
    }
