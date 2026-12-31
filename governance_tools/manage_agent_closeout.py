#!/usr/bin/env python3
"""
manage_agent_closeout.py — Agent integration manager for session closeout.

Manages installation, verification, repair, uninstallation, and capability
reporting of session closeout integrations across AI agents.

The core closeout pipeline (session_closeout_entry.py) is agent-agnostic.
This tool manages how each agent *triggers* that pipeline. Each agent is
implemented as an adapter with a defined contract:

    detect()        — detect if the agent is present/configured in this repo
    capability()    — report tier, label, surface description
    install()       — install the closeout trigger
    verify()        — verify the trigger is correctly installed
    repair()        — install if missing, re-install if broken
    uninstall()     — remove the installed trigger
    print_manual()  — print manual steps for agents without automation

Capability tiers are assigned based on *integration surface*, not product brand:

    Tier A  Native lifecycle hooks
            Agent has a formal session/lifecycle hook surface.
            Closeout fires automatically.
            Current: Claude Code, Copilot CLI/cloud agent, Gemini CLI, Codex

    Tier B  Wrapper-based integration
            No stable native session-end hook, but can be connected via
            launcher, task wrapper, or equivalent mechanism.
            Current: no adapter is currently assigned to this tier

    Tier C  Manual only
            No reliable automation surface. User must run closeout manually.
            Current: ChatGPT web

    Tier D  Unknown / unverified
            Insufficient documentation to classify. Stub provided.

Usage:
    python -m governance_tools.manage_agent_closeout status
    python -m governance_tools.manage_agent_closeout capabilities
    python -m governance_tools.manage_agent_closeout install --agent claude
    python -m governance_tools.manage_agent_closeout install --agent all
    python -m governance_tools.manage_agent_closeout verify --agent copilot
    python -m governance_tools.manage_agent_closeout repair --agent gemini
    python -m governance_tools.manage_agent_closeout uninstall --agent claude
    python -m governance_tools.manage_agent_closeout print-manual --agent chatgpt-web
"""

from __future__ import annotations

import abc
import argparse
import ast
import base64
import binascii
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runtime_hooks.adapters.codex.session_start import (  # noqa: E402
    POSIX_ROOT as _POSIX_ROOT,
    SESSION_START_MATCHER,
    encode_powershell as _encode_powershell,
    hook_payload as _session_start_payload,
    portable_framework_path,
    portable_hook_payload as _portable_session_start_payload,
    windows_python_prologue as _windows_python_prologue,
)
from governance_tools.codex_session_start_wiring import (  # noqa: E402
    INSTALLED_CORRECTLY,
    INSTALLED_INCORRECTLY,
    NOT_INSTALLED,
    assess_session_start_hooks,
    is_framework_session_start_hook,
)
from governance_tools.hook_infra_installer import (  # noqa: E402
    portable_repo_hook_command,
    portable_repo_hook_script,
)


# ── Capability tier constants ─────────────────────────────────────────────────

TIER_A = "A"
TIER_B = "B"
TIER_C = "C"
TIER_D = "D"

TIER_LABELS = {
    TIER_A: "Native lifecycle hooks (fully automated)",
    TIER_B: "Wrapper-based integration (semi-automated)",
    TIER_C: "Manual only (no automation surface)",
    TIER_D: "Unknown / unverified",
}


# ── Adapter base contract ─────────────────────────────────────────────────────

class AgentAdapter(abc.ABC):
    """
    Abstract base for all agent closeout adapters.

    Each adapter knows:
    - Which config files to read/write
    - How to detect whether the agent is present
    - How to install, verify, repair, and uninstall the closeout trigger
    - What tier this agent belongs to (and why)
    - What manual steps to print for partially/non-automated agents
    """

    @property
    @abc.abstractmethod
    def agent_id(self) -> str:
        """Unique identifier, e.g. 'claude', 'copilot', 'gemini'."""

    @property
    @abc.abstractmethod
    def display_name(self) -> str:
        """Human-readable name, e.g. 'Claude Code'."""

    @property
    @abc.abstractmethod
    def tier(self) -> str:
        """Capability tier: A, B, C, or D."""

    @property
    @abc.abstractmethod
    def surface_description(self) -> str:
        """One sentence describing the integration surface and why it has this tier."""

    def capability(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "display_name": self.display_name,
            "tier": self.tier,
            "tier_label": TIER_LABELS.get(self.tier, "Unknown"),
            "surface_description": self.surface_description,
            "auto_trigger_capable": self.tier == TIER_A,
            "fallback_required": self.tier in {TIER_B, TIER_C},
        }

    @abc.abstractmethod
    def detect(self, project_root: Path) -> dict[str, Any]:
        """
        Detect whether this agent appears to be active in the project.
        Returns: {"detected": bool, "evidence": str}
        """

    @abc.abstractmethod
    def install(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        """
        Install the closeout trigger.
        Returns: {"status": str, "location": str|None, "message": str}
        Status values: installed | already_installed | already_configured | manual_only | blocked | error
        """

    @abc.abstractmethod
    def verify(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        """
        Verify the trigger is correctly installed.
        Returns: {"installed": bool, "location": str|None, "note": str,
                  "manual_only": bool}
        """

    def repair(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        """
        Repair the integration. Default: verify then install if missing.
        Adapters may override for agent-specific repair logic.
        """
        v = self.verify(project_root, framework_root)
        if v["installed"] or v.get("manual_only"):
            return {
                "agent": self.agent_id,
                "status": "no_repair_needed",
                "message": "Integration is already correctly configured.",
                "location": v.get("location"),
            }
        result = self.install(project_root, framework_root)
        return {
            "agent": self.agent_id,
            **result,
            "repaired": result.get("status") == "installed",
        }

    def uninstall(self, project_root: Path) -> dict[str, Any]:
        """
        Remove the installed trigger.
        Default implementation: no-op with explanation.
        Override in adapters that write config files.
        """
        return {
            "agent": self.agent_id,
            "status": "not_implemented",
            "message": f"Uninstall not implemented for {self.display_name}.",
        }

    @abc.abstractmethod
    def print_manual(self, framework_root: Path) -> str:
        """
        Return human-readable manual closeout instructions for this agent.
        Always implemented — even Tier A agents benefit from a manual fallback doc.
        """


# ── Shared helpers ────────────────────────────────────────────────────────────

_MAX_SETTINGS_JSON_DEPTH = 128


def _loads_settings(content: str) -> Any:
    """Reject excessive structural nesting before invoking the JSON decoder."""
    depth = 0
    in_string = False
    escaped = False
    for char in content:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > _MAX_SETTINGS_JSON_DEPTH:
                raise ValueError(f"settings JSON nesting exceeds {_MAX_SETTINGS_JSON_DEPTH} levels")
        elif char in "]}":
            depth -= 1
    return json.loads(content)


def _resolve_framework_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _fmt_cmd(template: str, framework_root: Path, project_root: Path | str) -> str:
    """Render a closeout command with an explicit, canonical project root.

    `project_root` is never defaulted to the current directory: the canonical
    artifact root is an explicit contract (owner-ratified 2026-06-23). Callers
    that know the root pass the resolved absolute path; the human-facing manual
    command passes a placeholder the operator must replace.
    """
    rendered = template.replace(
        "{framework_root}", str(framework_root).replace("\\", "/")
    )
    if isinstance(project_root, Path):
        project_root = str(project_root.resolve())
    return rendered.replace("{project_root}", str(project_root).replace("\\", "/"))


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _read_settings_json(path: Path) -> dict[str, Any]:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = _loads_settings(content)
    if not isinstance(data, dict):
        raise ValueError("settings must contain a JSON object")
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


_MANUAL_ROOT_PLACEHOLDER = "<PROJECT_ROOT>"

_CLOSEOUT_CMD = (
    "python {framework_root}/governance_tools/session_closeout_entry.py "
    "--project-root {project_root} 2>/dev/null || true"
)
_CLOSEOUT_CMD_BARE = (
    "python {framework_root}/governance_tools/session_closeout_entry.py "
    "--project-root {project_root}"
)


# Issue #287: the agent cannot observe a session-end hook run during its own
# turn, so for a PREPARED candidate an installed hook means "pending", not
# "failed". Wording only; the existing R2 evidence remains the sole confirmation.
_PENDING_HOOK_NOTE = (
    " If you PREPARED a candidate this session, the closeout is left to this hook"
    " after your turn: report PREPARED / PENDING_HOOK (not NOT PERSISTED), and do"
    " not run manual_fallback, which is refused for R2-prepared candidates. An"
    " installed hook is not proof that it will run or succeed; only the existing R2"
    " evidence confirms VALID / RELEASED afterwards."
)


def _manual_closeout_cmd(framework_root: Path, agent_id: str, trigger_mode: str = "manual_fallback") -> str:
    base = _fmt_cmd(_CLOSEOUT_CMD_BARE, framework_root, _MANUAL_ROOT_PLACEHOLDER)
    if agent_id == "codex":
        base += " --session-id <SESSION_ID>"
    return f"{base} --agent-id {agent_id} --trigger-mode {trigger_mode}"


_PREPARE_ENTRY = "governance_tools/prepare_closeout_candidate.py"
_SUBMODULE_PATH = r"^submodule\..*\.path$"


def _registered_submodule_paths(consumer: Path) -> list[str] | None:
    """Submodule paths registered in the consumer's .gitmodules.

    Returns None when the registration cannot be read, which is reported as
    undetermined rather than as a failed precondition.
    """
    modules = consumer / ".gitmodules"
    if not modules.is_file():
        return []
    # Explicit -C and --file must select the repository and the registration
    # file; inherited Git selectors must not supply a different one.
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("GIT_")}
    try:
        result = subprocess.run(
            ["git", "-C", str(consumer), "config", "--null", "--file", str(modules),
             "--get-regexp", _SUBMODULE_PATH],
            capture_output=True, encoding="utf-8", timeout=15, env=env, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 1:  # documented "no matching key", not a failure
        return []
    if result.returncode != 0:
        return None
    paths = []
    for record in result.stdout.rstrip("\0").split("\0"):
        if not record:
            continue
        _, _, relative = record.partition("\n")
        if relative:
            paths.append(relative)
    return paths


def closeout_execution_readiness(project_root: Path, framework_root: Path, *,
                                 self_hosted_supported: bool = False) -> dict[str, Any]:
    """Report whether the save-progress command an install declares could run.

    `install` writes a hook whose command is rejected outright when the
    framework is not a registered submodule of the project, or when the
    project root is missing its governance markers. Both are stable
    properties of the layout and are cheap to check here, so reporting
    `installed` without checking them overclaims (#257).

    ``self_hosted_supported`` is for agents whose pipeline accepts the
    framework's own checkout as the project (Claude publication, #532). Only
    then is the same path ready, and only for the framework source checkout
    that carries the declared entry and its Git metadata (the publication
    preflight requires `.git`); every other agent still needs a registered
    submodule.

    Only those stable preconditions are checked. A dirty framework checkout
    or a moved gitlink is transient and stays with the pipeline's own
    fail-closed validation. `unmet` and `undetermined` are kept apart so a
    layout that could not be read is never reported as a failed precondition.
    """
    unmet: list[str] = []
    undetermined: list[str] = []
    try:
        consumer = project_root.resolve(strict=True)
        framework = framework_root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        return {"ready": False, "unmet": [], "undetermined": [f"PATHS_UNRESOLVABLE: {exc}"],
                "declared_entry": _PREPARE_ENTRY}

    # The pipeline's own root predicate, so this reports what it would report.
    # Imported here to keep the closeout pipeline off this CLI import path, and
    # guarded: that pipeline pulls in runtime dependencies (PyYAML today, via
    # session_end_hook -> runtime_hooks.core.session_end -> runtime_phase_policy),
    # and a report-only check must never turn into an install prerequisite for
    # someone inspecting or repairing an integration on stdlib-only Python.
    # Reported as undetermined, not duplicated here: a second copy of the marker
    # list would drift from the predicate it is supposed to mirror.
    try:
        from governance_tools.session_closeout_entry import (
            RootBindingError, _validate_explicit_project_root,
        )
    except ImportError as exc:
        undetermined.append(f"ROOT_PREDICATE_UNAVAILABLE: {exc}")
    else:
        try:
            _validate_explicit_project_root(str(consumer))
        except RootBindingError as exc:
            unmet.append(f"ROOT_BINDING_WOULD_FAIL: {exc}")

    from governance_tools.hook_install_validator import is_self_hosted_framework

    if (self_hosted_supported and framework == consumer and is_self_hosted_framework(consumer)
            and (framework / _PREPARE_ENTRY).is_file() and (framework / ".git").exists()):
        pass
    elif framework == consumer or not framework.is_relative_to(consumer):
        unmet.append("FRAMEWORK_NOT_INSIDE_PROJECT: the declared command requires the "
                     "framework to be a registered submodule of the project root")
    else:
        registrations = _registered_submodule_paths(consumer)
        if registrations is None:
            undetermined.append("SUBMODULE_REGISTRATION_UNREADABLE: .gitmodules could not be read")
        else:
            matched = []
            for relative in registrations:
                try:
                    candidate = (consumer / relative).resolve()
                except (OSError, RuntimeError):
                    continue
                if candidate == framework:
                    matched.append(relative)
            if len(matched) != 1:
                unmet.append("FRAMEWORK_NOT_REGISTERED_SUBMODULE: the framework path has "
                             f"{len(matched)} submodule registrations in .gitmodules, not 1")
    return {"ready": not unmet and not undetermined, "unmet": unmet,
            "undetermined": undetermined, "declared_entry": _PREPARE_ENTRY}


def _readiness_note(readiness: dict[str, Any]) -> str:
    """One sentence naming what would reject the declared command, or nothing."""
    if readiness["ready"]:
        return ""
    reasons = list(readiness["unmet"]) + list(readiness["undetermined"])
    return (" The declared save-progress command cannot be shown to run in this layout: "
            + "; ".join(reasons) + ".")


# ── Claude Code adapter ───────────────────────────────────────────────────────

class _ClaudeSettingsReadError(ValueError):
    def __init__(self, path: Path, cause: Exception):
        super().__init__(str(cause))
        self.path = path


class ClaudeAdapter(AgentAdapter):
    """
    Claude Code (claude.ai/code, VS Code extension, CLI).

    Integration surface: .claude/settings.json or ~/.claude/settings.json
    Hook events: SessionStart, SessionEnd, PreToolUse and either PostToolBatch
    or PostToolUse, depending on the host.

    Claude Code's Stop fires every time Claude finishes a response, not at
    session end, so governance no longer closes out on Stop (a legacy
    governance Stop hook is removed on install).  SessionStart establishes the
    root-bound identity and reads back the latest checkpoint; SessionEnd writes
    a resumable checkpoint within a 5 s budget.  Formal closeout is an explicit
    operation.  Design: docs/proposals/2026-10-claude-code-session-lifecycle.md.
    """

    LIFECYCLE_SCRIPT = "runtime_hooks/adapters/claude_code/session_lifecycle.py"
    RECOVERY_SCRIPT = "runtime_hooks/adapters/claude_code/compact_recovery_guard.py"
    RECOVERY_EVENTS = ("PreToolUse", "PostToolBatch")
    BATCH_EVENT = "PostToolBatch"
    SINGLE_EVENT = "PostToolUse"
    SESSION_END_TIMEOUT = 5
    MANAGED_EVENTS = ("SessionStart", "SessionEnd", *RECOVERY_EVENTS, SINGLE_EVENT, "Stop")

    @property
    def agent_id(self) -> str:
        return "claude"

    @property
    def display_name(self) -> str:
        return "Claude Code"

    @property
    def tier(self) -> str:
        return TIER_A

    @property
    def surface_description(self) -> str:
        return (
            "Claude Code identity, checkpoint and compact recovery hooks in "
            ".claude/settings.json. Formal closeout is explicit."
        )

    def detect(self, project_root: Path) -> dict[str, Any]:
        has_dir = (project_root / ".claude").is_dir()
        return {
            "detected": has_dir,
            "evidence": ".claude/ directory present" if has_dir else "no .claude/ directory",
        }

    @classmethod
    def _command(cls, project_root: Path, framework_root: Path, event: str | None = None) -> str:
        project = project_root.resolve()
        script = cls.RECOVERY_SCRIPT if event is None else cls.LIFECYCLE_SCRIPT
        framework = framework_root.resolve()
        if framework.is_relative_to(project):
            flags = ("-I", "-S") if event is None else ()
            args = [] if event is None else ["--event", event]
            return portable_repo_hook_command(
                "python", framework.relative_to(project), script, [*args, "--project-root", "."],
                flags=flags, env_hint="CLAUDE_PROJECT_DIR",
            )
        root = shlex.quote(project.as_posix())
        entry = shlex.quote((framework / script).as_posix())
        command = f"python -I -S {entry}" if event is None else f"python {entry} --event {shlex.quote(event)}"
        return f"{command} --project-root {root}"

    @classmethod
    def _expected_hooks(cls, project_root: Path, framework_root: Path, *,
                        completion_event: str = BATCH_EVENT) -> dict[str, dict[str, Any]]:
        recovery = {
            "type": "command", "timeout": 5,
            "command": cls._command(project_root, framework_root),
        }
        return {
            "SessionStart": {"type": "command",
                             "command": cls._command(project_root, framework_root, "session_start"),
                             "statusMessage": "Establishing governance session identity..."},
            "SessionEnd": {"type": "command",
                           "command": cls._command(project_root, framework_root, "session_end"),
                           "timeout": cls.SESSION_END_TIMEOUT},
            "PreToolUse": recovery,
            completion_event: recovery,
        }

    @classmethod
    def _completion_binding(cls) -> tuple[str | None, str]:
        from governance_tools.hook_host_probe import parse_version, probe_host

        host = probe_host("claude")
        version = host.get("version")
        parsed = parse_version(version)
        events = host.get("events")
        # 2.1.55 rejects the entire settings file when this key is present.
        # Keep the existing layout for offline installs and other versions
        # unless a host probe can positively identify an unsupported event.
        if (parsed and parsed[0] == (2, 1, 55)) or (events is not None and cls.BATCH_EVENT not in events):
            unavailable = f" PostToolBatch unavailable on Claude Code {version or '(version unknown)'}."
            if events is not None and cls.SINGLE_EVENT not in events:
                return None, unavailable + " PostToolUse is also unavailable."
            return cls.SINGLE_EVENT, unavailable + " PostToolUse tracks compact recovery rereads."
        return cls.BATCH_EVENT, ""

    @classmethod
    def _is_governance_hook(cls, hook: Any) -> bool:
        """Recognize governance lifecycle, recovery and legacy closeout hooks."""
        if not isinstance(hook, dict) or hook.get("type", "command") != "command":
            return False
        try:
            tokens = shlex.split(hook.get("command", ""))
        except (ValueError, TypeError):
            return False
        if not tokens or tokens[0] not in ("python", "python3"):
            return False
        args = hook.get("args", [])
        if isinstance(args, list) and all(isinstance(arg, str) for arg in args):
            tokens.extend(args)
        if len(tokens) < 2:
            return False
        if len(tokens) == 3 and tokens[1] == "-c":
            return tokens[2].startswith("# governance:claude-closeout-v1\n")
        if portable_repo_hook_script(tokens) in (cls.LIFECYCLE_SCRIPT, cls.RECOVERY_SCRIPT):
            return True
        index = 1
        while index < len(tokens) and tokens[index] in ("-I", "-S", "-B"):
            index += 1
        if index == len(tokens):
            return False
        target = tokens[index].replace("\\", "/")
        return (target.endswith("/governance_tools/session_closeout_entry.py")
                or target.endswith("/" + cls.LIFECYCLE_SCRIPT)
                or target.endswith("/" + cls.RECOVERY_SCRIPT))

    def _binding_state(self, project_root: Path, framework_root: Path, *,
                       completion_event: str) -> tuple[str, str | None]:
        expected = self._expected_hooks(project_root, framework_root, completion_event=completion_event)
        found: dict[str, list[tuple[bool, str]]] = {event: [] for event in self.MANAGED_EVENTS}
        unsupported_batch_loc: str | None = None
        for path in (project_root / ".claude/settings.json",
                     project_root / ".claude/settings.local.json",
                     Path.home() / ".claude/settings.json"):
            try:
                hooks = _read_settings_json(path).get("hooks", {})
            except (OSError, ValueError, RecursionError) as exc:
                raise _ClaudeSettingsReadError(path, exc) from exc
            if not isinstance(hooks, dict):
                continue
            if completion_event != self.BATCH_EVENT and self.BATCH_EVENT in hooks and unsupported_batch_loc is None:
                unsupported_batch_loc = str(path)
            for event in self.MANAGED_EVENTS:
                for group in hooks.get(event, []) if isinstance(hooks.get(event), list) else []:
                    if not isinstance(group, dict):
                        continue
                    for hook in group.get("hooks", []):
                        if not self._is_governance_hook(hook):
                            continue
                        want = expected.get(event)
                        current = (want is not None
                                   and hook.get("command") == want["command"]
                                   and "args" not in hook
                                   and hook.get("timeout") == want.get("timeout")
                                   and (event not in ("PreToolUse", completion_event) or "onFailure" not in hook)
                                   and not hook.get("async", False)
                                   and not hook.get("asyncRewake", False)
                                   and not hook.get("if") and not group.get("matcher"))
                        found[event].append((current, str(path)))
        if unsupported_batch_loc is not None:
            return "STALE_OR_WRONG_BINDING", unsupported_batch_loc
        complete = all(
            entries == [] if event not in expected else len(entries) == 1 and entries[0][0]
            for event, entries in found.items()
        )
        if complete:
            return "CORRECTLY_INSTALLED", found["SessionStart"][0][1]
        for event in self.MANAGED_EVENTS:
            if found[event]:
                return "STALE_OR_WRONG_BINDING", found[event][0][1]
        return "NOT_INSTALLED", None

    def _find_installed(self, project_root: Path, framework_root: Path) -> tuple[bool, str | None]:
        completion_event, _ = self._completion_binding()
        if completion_event is None:
            return False, None
        state, location = self._binding_state(project_root, framework_root, completion_event=completion_event)
        return state == "CORRECTLY_INSTALLED", location

    @classmethod
    def _read_settings_for_install(cls, path: Path) -> dict[str, Any]:
        """Read the settings to be rewritten without treating errors as empty data."""
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = _loads_settings(content)
        if not isinstance(data, dict):
            raise ValueError("settings must contain a JSON object")
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError("settings hooks must be an object")
        for event in cls.MANAGED_EVENTS:
            groups = hooks.get(event, [])
            if not isinstance(groups, list):
                raise ValueError(f"settings hooks.{event} must be a list")
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("hooks", []), list):
                    raise ValueError(f"settings {event} groups must be objects with hook lists")
        return data

    @classmethod
    def _remove_governance_hooks(cls, hooks: dict[str, Any]) -> bool:
        """Drop governance hooks; groups and events emptied by that removal go too."""
        changed = False
        for event in cls.MANAGED_EVENTS:
            groups = hooks.get(event)
            if not isinstance(groups, list):
                continue
            kept_groups = []
            event_changed = False
            for group in groups:
                if not isinstance(group, dict) or "hooks" not in group:
                    kept_groups.append(group)
                    continue
                kept = [h for h in group["hooks"] if not cls._is_governance_hook(h)]
                if len(kept) != len(group["hooks"]):
                    event_changed = True
                    if not kept:
                        continue
                    group["hooks"] = kept
                kept_groups.append(group)
            if kept_groups:
                hooks[event] = kept_groups
            elif event_changed:
                del hooks[event]
            changed = changed or event_changed
        return changed

    def install(self, project_root: Path, framework_root: Path, *, preflight: bool = False) -> dict[str, Any]:
        from governance_tools.hook_installer import install_claude_instructions
        from governance_tools.hook_install_validator import is_self_hosted_framework

        completion_event, limitation = self._completion_binding()
        settings_path = project_root / ".claude/settings.json"
        if completion_event is None:
            return {"status": "blocked", "location": str(settings_path),
                    "message": "Compact recovery needs a supported read completion hook." + limitation}
        path = settings_path
        try:
            data = self._read_settings_for_install(settings_path)
            for path in (project_root / ".claude/settings.local.json",
                         Path.home() / ".claude/settings.json"):
                hooks = _read_settings_json(path).get("hooks", {})
                if limitation and isinstance(hooks, dict) and self.BATCH_EVENT in hooks:
                    return {"status": "blocked", "location": str(path),
                            "message": "Remove the unsupported PostToolBatch key from these settings." + limitation}
        except (OSError, ValueError, RecursionError) as exc:
            return {"status": "blocked", "location": str(path),
                    "message": f"Unable to safely read Claude settings; not modified: {exc}"}
        state, loc = self._binding_state(project_root, framework_root, completion_event=completion_event)
        if state != "CORRECTLY_INSTALLED":
            for path in (project_root / ".claude/settings.local.json",
                         Path.home() / ".claude/settings.json"):
                hooks = _read_settings_json(path).get("hooks", {})
                for event in self.MANAGED_EVENTS:
                    groups = hooks.get(event, []) if isinstance(hooks, dict) else []
                    for group in groups if isinstance(groups, list) else []:
                        if isinstance(group, dict) and any(self._is_governance_hook(h)
                                                          for h in group.get("hooks", [])):
                            return {"status": "blocked", "location": str(path),
                                    "message": "Conflicting Governance hook outside scoped settings.json; not modified."}
        hooks = data.setdefault("hooks", {})
        had_gov_batch = (
            isinstance(hooks.get(self.BATCH_EVENT), list)
            and any(
                isinstance(g, dict) and any(self._is_governance_hook(h) for h in g.get("hooks", []))
                for g in hooks[self.BATCH_EVENT]
            )
        )
        removed = state != "CORRECTLY_INSTALLED" and self._remove_governance_hooks(hooks)
        if limitation and self.BATCH_EVENT in hooks:
            if hooks[self.BATCH_EVENT] or not had_gov_batch:
                return {"status": "blocked", "location": str(settings_path),
                        "message": "Custom PostToolBatch configuration needs manual removal." + limitation}
            del hooks[self.BATCH_EVENT]
        if preflight:
            return {"status": "ready"}
        framework = framework_root.resolve()
        self_hosted = (framework == project_root.resolve() and is_self_hosted_framework(framework)
                       and (framework / _PREPARE_ENTRY).is_file() and (framework / ".git").exists())
        guidance = ""
        if not self_hosted:
            instructions = install_claude_instructions(project_root, framework_root)
            if not instructions.ok:
                return {"status": "blocked", "location": str(settings_path),
                        "message": "Unable to project Claude instructions: " + "; ".join(instructions.errors)}
            if instructions.installed_files:
                guidance = " Formal closeout guidance is in CLAUDE.md and AGENTS.md."
        readiness = closeout_execution_readiness(project_root, framework_root, self_hosted_supported=True)
        if state == "CORRECTLY_INSTALLED":
            return {"status": "already_installed", "location": loc,
                    "closeout_readiness": readiness,
                    "message": "Governance lifecycle and compact recovery hooks match the requested binding."
                               + limitation + guidance + _readiness_note(readiness)}
        for event, hook in self._expected_hooks(project_root, framework_root,
                                                 completion_event=completion_event).items():
            hooks.setdefault(event, []).append({"hooks": [hook]})
        _write_json(settings_path, data)
        return {"status": "installed", "previous_binding_state": state,
                "location": str(settings_path), "closeout_readiness": readiness,
                "message": ("Governance lifecycle and compact recovery hooks installed"
                            + ("; previous governance hooks (incl. any Stop closeout) replaced." if removed else ".")
                            + limitation + guidance + _readiness_note(readiness))}

    def verify(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        completion_event, limitation = self._completion_binding()
        readiness = closeout_execution_readiness(project_root, framework_root, self_hosted_supported=True)
        if completion_event is None:
            return {"installed": False, "manual_only": False, "status": "blocked",
                    "binding_state": "UNSUPPORTED_EVENTS", "location": None, "closeout_readiness": readiness,
                    "note": "Compact recovery needs a supported read completion hook." + limitation}
        try:
            state, loc = self._binding_state(project_root, framework_root, completion_event=completion_event)
        except _ClaudeSettingsReadError as exc:
            return {"installed": False, "manual_only": False, "status": "blocked",
                    "binding_state": "STALE_OR_WRONG_BINDING", "location": str(exc.path),
                    "closeout_readiness": readiness,
                    "note": f"Unable to safely read Claude settings: {exc}"}
        return {"installed": state == "CORRECTLY_INSTALLED", "manual_only": False,
                "binding_state": state, "location": loc, "closeout_readiness": readiness,
                # No pending-hook note: Claude's SessionEnd hook only writes a
                # resumable checkpoint; it never runs the formal closeout (#287).
                "note": "Configuration binding only; native execution is not verified."
                        + limitation + _readiness_note(readiness)}

    def uninstall(self, project_root: Path) -> dict[str, Any]:
        settings_path = project_root / ".claude" / "settings.json"
        try:
            data = _read_settings_json(settings_path)
        except (OSError, ValueError, RecursionError) as exc:
            return {"agent": self.agent_id, "status": "blocked", "location": str(settings_path),
                    "message": f"Unable to safely read Claude settings; not modified: {exc}"}
        hooks = data.get("hooks", {})
        if isinstance(hooks, dict) and self._remove_governance_hooks(hooks):
            _write_json(settings_path, data)
            return {
                "agent": self.agent_id,
                "status": "uninstalled",
                "location": str(settings_path),
                "message": "Governance Claude hooks removed from .claude/settings.json",
            }
        return {
            "agent": self.agent_id,
            "status": "not_found",
            "message": "No governance Claude hook found to remove.",
        }

    def print_manual(self, framework_root: Path) -> str:
        entry = (framework_root / "governance_tools" / "claude_formal_closeout.py").as_posix()
        base = (f"python {entry} --project-root <PROJECT_ROOT> --session-id <SESSION_ID> "
                f"--transcript-path <SESSION_JSONL>")
        return (
            f"[{self.display_name}] Exiting only writes a resumable checkpoint; formal "
            f"closeout is a separate explicit operation. Prepare the closeout candidate "
            f"first, then run one of:\n\n"
            f"When the owner asks for it in this session:\n\n"
            f"    {base} --owner-request \"<what the owner asked>\"\n\n"
            f"When the owner authorized the closeout in advance, in an [Owner Closeout "
            f"Authorization] block committed before this session started, and its "
            f"condition is met:\n\n"
            f"    {base} --authorization-ref <path>@<commit> --condition-met \"<condition met>\"\n\n"
            f"Never close out on a plan line, a memory next_step, task DONE alone, or an "
            f"authorization you wrote yourself. manual_fallback stays rejected.\n\n"
            f"Install the lifecycle and compact recovery hooks:\n\n"
            f"    python -m governance_tools.manage_agent_closeout install --agent claude"
        )


# ── Copilot adapter ───────────────────────────────────────────────────────────

class CopilotAdapter(AgentAdapter):
    """
    GitHub Copilot CLI / cloud agent.

    Integration surface: .github/hooks/session-end.json (or session_end.json)
    Hook key: hooks.sessionEnd[].bash / .powershell
    Reference: https://docs.github.com/en/copilot/reference/hooks-configuration

    Tier A: Copilot CLI and cloud agent have a native sessionEnd lifecycle hook
    stored in .github/hooks/. Confirmed in official GitHub documentation.

    Fallback: .vscode/tasks.json task (for VS Code-only usage without CLI hooks).
    The fallback is NOT the primary path — it is recorded as secondary only.
    """

    HOOKS_DIR = ".github/hooks"
    HOOK_FILE = "session-end.json"

    @property
    def agent_id(self) -> str:
        return "copilot"

    @property
    def display_name(self) -> str:
        return "GitHub Copilot"

    @property
    def tier(self) -> str:
        return TIER_A

    @property
    def surface_description(self) -> str:
        return (
            "Copilot CLI / cloud agent: native sessionEnd lifecycle hook "
            "in .github/hooks/session-end.json. "
            "VS Code task in .vscode/tasks.json is a secondary fallback only."
        )

    def detect(self, project_root: Path) -> dict[str, Any]:
        has_github = (project_root / ".github").is_dir()
        return {
            "detected": has_github,
            "evidence": ".github/ directory present" if has_github else "no .github/ directory",
        }

    def _hook_path(self, project_root: Path) -> Path:
        return project_root / self.HOOKS_DIR / self.HOOK_FILE

    @staticmethod
    def _is_governance_hook(hook: Any) -> bool:
        if not isinstance(hook, dict):
            return False

        def recognized(tokens: list[str]) -> bool:
            if len(tokens) < 2 or not all(isinstance(t, str) for t in tokens):
                return False
            # Deliberately narrow: python/python3 (optionally a path), then
            # optional -B, then the entrypoint. No wrapper or shell grammar.
            interpreter = tokens[0].replace("\\", "/").rsplit("/", 1)[-1]
            if interpreter not in ("python", "python3"):
                return False
            index = 2 if tokens[1] == "-B" else 1
            return len(tokens) > index and tokens[index].replace("\\", "/").endswith(
                "/governance_tools/session_closeout_entry.py")

        args = hook.get("args", [])
        if isinstance(hook.get("exec"), str) and isinstance(args, list):
            if recognized([hook["exec"], *args]):
                return True
        for field in ("bash", "powershell", "command"):
            command = hook.get(field)
            if not isinstance(command, str):
                continue
            try:
                tokens = shlex.split(command)
            except ValueError:
                continue
            if recognized(tokens):
                return True
        return False

    @staticmethod
    def _hook_payload(project_root: Path, framework_root: Path) -> dict[str, Any]:
        entry = (framework_root.resolve() / "governance_tools" /
                 "session_closeout_entry.py").as_posix()
        root = project_root.resolve().as_posix()
        # Quote each shell independently. Preserve the existing failure policy.
        bash = (f"python {shlex.quote(entry)} --project-root {shlex.quote(root)} "
                "2>/dev/null || true")
        quote_ps = lambda value: "'" + value.replace("'", "''") + "'"
        powershell = (f"python {quote_ps(entry)} --project-root {quote_ps(root)} "
                      "2>$null; exit 0")
        return {"type": "command", "bash": bash, "powershell": powershell,
                "timeoutSec": 30}

    def _configuration_blockers(self, project_root: Path) -> list[str]:
        """Read only the managed file and repository hook-directory conflicts.

        This is not a check of user, policy, plugin or inline settings sources.
        """
        managed = self._hook_path(project_root)
        blockers = []
        for path in sorted(managed.parent.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeError):
                if path == managed:
                    blockers.append(f"Unreadable configuration: {path}")
                continue
            if not isinstance(data, dict):
                if path == managed:
                    blockers.append(f"Invalid configuration object: {path}")
                continue
            if data.get("disableAllHooks") is True:
                if path == managed:
                    blockers.append(f"Hooks explicitly disabled: {path}")
                continue
            events = data.get("hooks", {})
            if (not isinstance(events, dict)
                    or any(not isinstance(value, list) for value in events.values())):
                if path == managed:
                    blockers.append(f"Invalid event-list structure: {path}")
                continue
            # Structurally invalid sibling files are rejected independently by
            # the platform. Never repair or delete those files here.
            if path == managed or type(data.get("version")) is not int or data["version"] != 1:
                continue
            if any(self._is_governance_hook(h) for h in events.get("sessionEnd", [])):
                blockers.append(f"Additional governance sessionEnd hook: {path}")
        return blockers

    def _binding_state(self, project_root: Path, framework_root: Path) -> str:
        if self._configuration_blockers(project_root):
            return "STALE_OR_WRONG_BINDING"
        path = self._hook_path(project_root)
        if not path.exists():
            return "NOT_INSTALLED"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
                return "STALE_OR_WRONG_BINDING"
            hooks = data["hooks"].get("sessionEnd", [])
            if (type(data.get("version")) is not int or data["version"] != 1
                    or not isinstance(hooks, list)):
                return "STALE_OR_WRONG_BINDING"
        except (OSError, ValueError, UnicodeError):
            return "STALE_OR_WRONG_BINDING"
        found = [h for h in hooks if self._is_governance_hook(h)]
        if not found:
            return "NOT_INSTALLED"
        expected = self._hook_payload(project_root, framework_root)
        if len(found) == 1 and found[0] == expected:
            return "CORRECTLY_INSTALLED"
        return "STALE_OR_WRONG_BINDING"

    def install(self, project_root: Path, framework_root: Path, *, preflight: bool = False) -> dict[str, Any]:
        hook_path = self._hook_path(project_root)
        blockers = self._configuration_blockers(project_root)
        if blockers:
            return {"status": "error", "location": str(hook_path),
                    "message": "; ".join(blockers)}
        if self._binding_state(project_root, framework_root) == "CORRECTLY_INSTALLED":
            return {"status": "already_installed", "location": str(hook_path),
                    "message": "Copilot sessionEnd hook already present."}
        # Do not discard unreadable or structurally ambiguous user configuration.
        try:
            data = json.loads(hook_path.read_text(encoding="utf-8")) if hook_path.exists() else {}
            if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
                raise ValueError("expected a hook configuration object")
            hooks = data.get("hooks", {}).get("sessionEnd", [])
            if not isinstance(hooks, list):
                raise ValueError("sessionEnd must be a list")
        except (OSError, ValueError, UnicodeError) as exc:
            return {"status": "error", "location": str(hook_path),
                    "message": f"Cannot safely repair Copilot hook configuration: {exc}"}
        if preflight:
            return {"status": "ready"}
        data["version"] = 1
        data.setdefault("hooks", {})["sessionEnd"] = [
            h for h in hooks if not self._is_governance_hook(h)
        ] + [self._hook_payload(project_root, framework_root)]
        _write_json(hook_path, data)
        return {"status": "installed", "location": str(hook_path),
                "message": f"Copilot sessionEnd hook written to {hook_path}."}

    def verify(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        """Report each Copilot closeout execution point on its own.

        The lifecycle wiring is judged by the hook validator's own checks
        (copilot_closeout_wiring). For a prepared session, VS Code Stop closes
        out after the turn and CLI sessionEnd closes out when the session ends.
        The pending report's after-turn note applies only to VS Code.
        """
        from governance_tools.hook_install_validator import copilot_closeout_wiring

        state = self._binding_state(project_root, framework_root)
        wiring = copilot_closeout_wiring(project_root, framework_root=framework_root)
        hooks_dir = project_root / ".github" / "hooks"
        parts = [
            "VS Code Copilot Stop (agent_stop): "
            + ("installed; a prepared VS Code Copilot session's closeout is left to it"
               if wiring["vscode_stop"] else "not installed"),
            "Copilot CLI sessionEnd (lifecycle bridge): "
            + ("installed; a prepared CLI session's closeout is left to this hook at sessionEnd, "
               "when the CLI session ends (not after the turn); other sessions use the generic session_end closeout"
               if wiring["cli_session_end"] else "not installed"),
            f"legacy {self.HOOK_FILE} sessionEnd binding: {state}",
        ]
        blockers = self._configuration_blockers(project_root)
        note = ("; ".join(parts) + ". Configuration binding only; native execution is not verified."
                + (" " + "; ".join(blockers) if blockers else "")
                + (_PENDING_HOOK_NOTE if wiring["vscode_stop"] else ""))
        location = (hooks_dir / "ai-governance-vscode.json" if wiring["vscode_stop"]
                    else hooks_dir / "ai-governance-copilot.json" if wiring["cli_session_end"]
                    else self._hook_path(project_root) if state != "NOT_INSTALLED" else None)
        return {"installed": bool(wiring["vscode_stop"] or wiring["cli_session_end"]
                                  or state == "CORRECTLY_INSTALLED"),
                "manual_only": False,
                "binding_state": state,
                "vscode_stop": wiring["vscode_stop"],
                "cli_session_end": wiring["cli_session_end"],
                "location": str(location) if location else None,
                "note": note}

    def uninstall(self, project_root: Path) -> dict[str, Any]:
        hook_path = self._hook_path(project_root)
        data = _read_json(hook_path)
        hooks = data.get("hooks", {}).get("sessionEnd", [])
        before = len(hooks)
        data["hooks"]["sessionEnd"] = [
            h for h in hooks
            if "session_closeout_entry" not in h.get("bash", "")
        ]
        if len(data["hooks"]["sessionEnd"]) < before:
            _write_json(hook_path, data)
            return {
                "agent": self.agent_id,
                "status": "uninstalled",
                "location": str(hook_path),
                "message": "Governance sessionEnd hook removed.",
            }
        return {"agent": self.agent_id, "status": "not_found", "message": "No governance hook found to remove."}

    def print_manual(self, framework_root: Path) -> str:
        cmd = _manual_closeout_cmd(framework_root, self.agent_id, "manual_fallback")
        return (
            f"[{self.display_name}] Manual closeout (if native hook is not active):\n\n"
            f"    {cmd}\n\n"
            f"Primary integration: sessionEnd hook in {self.HOOKS_DIR}/{self.HOOK_FILE}\n"
            f"Install with: python -m governance_tools.manage_agent_closeout install --agent copilot"
        )


# ── Gemini CLI adapter ────────────────────────────────────────────────────────

class GeminiAdapter(AgentAdapter):
    """
    Gemini CLI (and VS Code Gemini Code Assist in agent mode, which is CLI-driven).

    Integration surface: .gemini/settings.json (project) or ~/.gemini/settings.json (user)
    Hook keys: hooks.SessionStart / hooks.SessionEnd [].hooks[].command
    Reference: https://geminicli.com/docs/hooks/reference/

    Gemini CLI treats SessionEnd as best-effort on exit, so governance does not
    run formal closeout in SessionEnd (any legacy SessionEnd closeout hook is
    removed on install).  SessionStart establishes the root-bound identity
    (provider ``gemini``) and reads back the latest checkpoint; SessionEnd
    writes a resumable checkpoint within a 5,000 ms (5 s) timeout budget.
    Gemini CLI loads project hooks from `<launch_dir>/.gemini/settings.json`,
    so governed sessions must be launched from the consumer Git worktree root.
    Formal closeout is an explicit operation via ``gemini_formal_closeout.py``.
    """

    CONFIG_PATH = ".gemini/settings.json"
    LIFECYCLE_SCRIPT = "runtime_hooks/adapters/gemini/session_lifecycle.py"
    # Gemini CLI HookRunner.executeCommandHook measures hook timeout in milliseconds.
    SESSION_END_TIMEOUT = 5000
    MANAGED_EVENTS = ("SessionStart", "SessionEnd")

    @property
    def agent_id(self) -> str:
        return "gemini"

    @property
    def display_name(self) -> str:
        return "Gemini CLI"

    @property
    def tier(self) -> str:
        return TIER_A

    @property
    def surface_description(self) -> str:
        return (
            "Gemini CLI SessionStart (identity, read-back) and SessionEnd (resumable "
            "checkpoint) hooks in .gemini/settings.json; formal closeout is explicit."
        )

    def detect(self, project_root: Path) -> dict[str, Any]:
        has_dir = (project_root / ".gemini").is_dir()
        return {
            "detected": has_dir,
            "evidence": ".gemini/ directory present" if has_dir else "no .gemini/ directory",
        }

    def _settings_path(self, project_root: Path) -> Path:
        return project_root / self.CONFIG_PATH

    @classmethod
    def _user_settings_path(cls) -> Path:
        configured = os.environ.get("GEMINI_CLI_HOME", "").strip()
        base = Path(configured).expanduser() if configured else Path.home()
        return base / cls.CONFIG_PATH

    @staticmethod
    def _quote_arg(value: str) -> str:
        """Quote an argument for both Gemini CLI's Windows PowerShell and POSIX Bash runners."""
        if "'" not in value:
            return shlex.quote(value)
        if not any(ch in value for ch in ('"', "$", "`", "\\")):
            return f'"{value}"'
        if os.name == "nt":
            return "'" + value.replace("'", "''") + "'"
        return shlex.quote(value)

    @classmethod
    def _command(cls, project_root: Path, framework_root: Path, event: str) -> str:
        script = (framework_root.resolve() / cls.LIFECYCLE_SCRIPT).as_posix()
        args = [script, "--event", event, "--project-root", project_root.resolve().as_posix()]
        return "python " + " ".join(cls._quote_arg(arg) for arg in args)

    @classmethod
    def _expected_hooks(cls, project_root: Path, framework_root: Path) -> dict[str, dict[str, Any]]:
        return {
            "SessionStart": {"type": "command",
                             "command": cls._command(project_root, framework_root, "session_start")},
            "SessionEnd": {"type": "command",
                           "command": cls._command(project_root, framework_root, "session_end"),
                           "timeout": cls.SESSION_END_TIMEOUT},
        }

    @classmethod
    def _is_governance_hook(cls, hook: Any) -> bool:
        """Governance-owned hooks: the lifecycle entry, or the legacy SessionEnd closeout."""
        if not isinstance(hook, dict) or hook.get("type", "command") != "command":
            return False
        try:
            tokens = shlex.split(hook.get("command", ""))
        except (ValueError, TypeError):
            return False
        if len(tokens) < 2 or tokens[0] not in ("python", "python3"):
            return False
        target = tokens[1].replace("\\", "/")
        return (target.endswith("/governance_tools/session_closeout_entry.py")
                or target.endswith("/" + cls.LIFECYCLE_SCRIPT))

    @staticmethod
    def _strip_jsonc_comments(content: str) -> str:
        """Strip // and /* */ comments outside JSON string literals, matching Gemini CLI strip-json-comments."""
        out: list[str] = []
        i = 0
        n = len(content)
        in_str = False
        while i < n:
            ch = content[i]
            if in_str:
                out.append(ch)
                if ch == "\\" and i + 1 < n:
                    out.append(content[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
                i += 1
                continue
            if ch == '"':
                in_str = True
                out.append(ch)
                i += 1
                continue
            if ch == "/" and i + 1 < n and content[i + 1] == "/":
                i += 2
                while i < n and content[i] not in "\r\n":
                    i += 1
                continue
            if ch == "/" and i + 1 < n and content[i + 1] == "*":
                end_idx = content.find("*/", i + 2)
                if end_idx == -1:
                    raise ValueError("unterminated block comment in settings.json")
                i = end_idx + 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    @classmethod
    def _read_user_settings(cls, path: Path) -> dict[str, Any]:
        """Read user-level Gemini settings (allowing JSONC comments); fail closed on invalid content."""
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = _loads_settings(cls._strip_jsonc_comments(content))
        if not isinstance(data, dict):
            raise ValueError("user settings must contain a JSON object")
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError("user settings hooks must be an object")
        return data

    @classmethod
    def _disabled_reasons(
        cls,
        project_data: dict[str, Any],
        user_data: dict[str, Any],
        expected: dict[str, dict[str, Any]],
        installed_hooks: dict[str, list[dict[str, Any]]],
    ) -> list[str]:
        """Detect hooksConfig.enabled=false or hooksConfig.disabled disabling managed hooks."""
        reasons: list[str] = []
        proj_cfg = project_data.get("hooksConfig") if isinstance(project_data, dict) else None
        user_cfg = user_data.get("hooksConfig") if isinstance(user_data, dict) else None
        proj_hooks = project_data.get("hooks") if isinstance(project_data, dict) else None
        user_hooks = user_data.get("hooks") if isinstance(user_data, dict) else None

        proj_enabled = proj_cfg.get("enabled") if isinstance(proj_cfg, dict) else None
        user_enabled = user_cfg.get("enabled") if isinstance(user_cfg, dict) else None
        if proj_enabled is False or (proj_enabled is None and user_enabled is False):
            reasons.append("hooksConfig.enabled is false")
        if ((isinstance(proj_hooks, dict) and proj_hooks.get("enabled") is False)
                or (isinstance(user_hooks, dict) and user_hooks.get("enabled") is False)):
            reasons.append("hooks.enabled is false")

        disabled_names: set[str] = set()
        for source in (proj_cfg, user_cfg, proj_hooks, user_hooks):
            if isinstance(source, dict) and isinstance(source.get("disabled"), list):
                disabled_names.update(item for item in source["disabled"] if isinstance(item, str))

        for event in ("SessionStart", "SessionEnd"):
            candidates = {expected[event]["command"]}
            for hook in installed_hooks.get(event, []):
                name = hook.get("name") or hook.get("command")
                if isinstance(name, str):
                    candidates.add(name)
            matched = sorted(candidates & disabled_names)
            if matched:
                reasons.append(f"{event} hook listed in hooksConfig.disabled")
        return reasons

    def _binding_state(self, project_root: Path, framework_root: Path) -> tuple[str, str | None]:
        expected = self._expected_hooks(project_root, framework_root)
        found: dict[str, list[tuple[bool, str]]] = {event: [] for event in self.MANAGED_EVENTS}
        matched_hooks: dict[str, list[dict[str, Any]]] = {event: [] for event in self.MANAGED_EVENTS}
        user_path = self._user_settings_path()
        try:
            user_data = self._read_user_settings(user_path)
        except (OSError, ValueError, RecursionError):
            return "STALE_OR_WRONG_BINDING", str(user_path)

        project_path = project_root / self.CONFIG_PATH
        try:
            project_data = _read_settings_json(project_path)
        except (OSError, ValueError, RecursionError):
            return "STALE_OR_WRONG_BINDING", str(project_path)
        for path, data in ((project_path, project_data), (user_path, user_data)):
            hooks = data.get("hooks", {}) if isinstance(data, dict) else {}
            if not isinstance(hooks, dict):
                continue
            for event in self.MANAGED_EVENTS:
                for group in hooks.get(event, []) if isinstance(hooks.get(event), list) else []:
                    if not isinstance(group, dict):
                        continue
                    if "hooks" not in group and self._is_governance_hook(group):
                        found[event].append((False, str(path)))
                        continue
                    group_hooks = group.get("hooks", [])
                    for hook in group_hooks if isinstance(group_hooks, list) else []:
                        if not self._is_governance_hook(hook):
                            continue
                        want = expected.get(event)
                        current = (want is not None
                                   and hook.get("type") == "command"
                                   and hook.get("command") == want["command"]
                                   and hook.get("timeout") == want.get("timeout")
                                   and not group.get("matcher"))
                        found[event].append((current, str(path)))
                        if current:
                            matched_hooks[event].append(hook)
        complete = all(
            len(found[event]) == 1 and found[event][0][0] for event in ("SessionStart", "SessionEnd")
        )
        if complete:
            disabled = self._disabled_reasons(project_data, user_data, expected, matched_hooks)
            if disabled:
                return "DISABLED_BY_SETTINGS", found["SessionStart"][0][1]
            return "CORRECTLY_INSTALLED", found["SessionStart"][0][1]
        for event in self.MANAGED_EVENTS:
            if found[event]:
                return "STALE_OR_WRONG_BINDING", found[event][0][1]
        return "NOT_INSTALLED", None

    @classmethod
    def _read_settings_for_install(cls, path: Path) -> dict[str, Any]:
        """Read the settings to be rewritten without treating errors as empty data."""
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        data = _loads_settings(content)
        if not isinstance(data, dict):
            raise ValueError("settings must contain a JSON object")
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError("settings hooks must be an object")
        for event in cls.MANAGED_EVENTS:
            groups = hooks.get(event, [])
            if not isinstance(groups, list):
                raise ValueError(f"settings hooks.{event} must be a list")
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("hooks", []), list):
                    raise ValueError(f"settings {event} groups must be objects with hook lists")
        return data

    @classmethod
    def _remove_governance_hooks(cls, hooks: dict[str, Any]) -> bool:
        """Drop governance hooks; groups and events emptied by that removal go too."""
        changed = False
        for event in cls.MANAGED_EVENTS:
            groups = hooks.get(event)
            if not isinstance(groups, list):
                continue
            kept_groups = []
            event_changed = False
            for group in groups:
                if not isinstance(group, dict):
                    kept_groups.append(group)
                    continue
                if "hooks" not in group:
                    if cls._is_governance_hook(group):
                        event_changed = True
                        continue
                    kept_groups.append(group)
                    continue
                if not isinstance(group["hooks"], list):
                    kept_groups.append(group)
                    continue
                kept = [h for h in group["hooks"] if not cls._is_governance_hook(h)]
                if len(kept) != len(group["hooks"]):
                    event_changed = True
                    if not kept:
                        continue
                    group["hooks"] = kept
                kept_groups.append(group)
            if kept_groups:
                hooks[event] = kept_groups
            elif event_changed:
                del hooks[event]
            changed = changed or event_changed
        return changed

    def install(self, project_root: Path, framework_root: Path, *, preflight: bool = False) -> dict[str, Any]:
        from governance_tools.hook_installer import install_gemini_instructions

        settings_path = self._settings_path(project_root)
        try:
            data = self._read_settings_for_install(settings_path)
        except (OSError, ValueError, RecursionError) as exc:
            return {"status": "blocked", "location": str(settings_path),
                    "message": f"Unable to safely read Gemini settings; not modified: {exc}"}
        user_path = self._user_settings_path()
        try:
            user_data = self._read_user_settings(user_path)
        except (OSError, ValueError, RecursionError) as exc:
            return {"status": "blocked", "location": str(user_path),
                    "message": f"Unable to safely read user Gemini settings; not modified: {exc}"}
        state, loc = self._binding_state(project_root, framework_root)
        if state == "DISABLED_BY_SETTINGS":
            return {"status": "blocked", "location": loc,
                    "message": "Governance Gemini hooks are configured but disabled by hooksConfig; not re-enabled automatically."}
        if state != "CORRECTLY_INSTALLED":
            hooks = user_data.get("hooks", {})
            for event in self.MANAGED_EVENTS:
                groups = hooks.get(event, []) if isinstance(hooks, dict) else []
                for group in groups if isinstance(groups, list) else []:
                    if not isinstance(group, dict):
                        continue
                    if ("hooks" not in group and self._is_governance_hook(group)) or any(
                        self._is_governance_hook(h)
                        for h in (group.get("hooks", []) if isinstance(group.get("hooks"), list) else [])
                    ):
                        return {"status": "blocked", "location": str(user_path),
                                "message": "Conflicting Governance hook outside scoped settings.json; not modified."}
        if preflight:
            return {"status": "ready"}
        instructions = install_gemini_instructions(project_root, framework_root)
        if not instructions.ok:
            return {"status": "blocked", "location": str(settings_path),
                    "message": "Unable to project Gemini instructions: " + "; ".join(instructions.errors)}
        readiness = closeout_execution_readiness(project_root, framework_root)
        guidance = " Formal closeout guidance is in GEMINI.md and AGENTS.md." if instructions.installed_files else ""
        if state == "CORRECTLY_INSTALLED":
            return {"status": "already_installed", "location": loc,
                    "closeout_readiness": readiness,
                    "message": "Governance SessionStart/SessionEnd hooks match the requested binding."
                               + guidance + _readiness_note(readiness)}
        hooks = data.setdefault("hooks", {})
        removed = self._remove_governance_hooks(hooks)
        for event, hook in self._expected_hooks(project_root, framework_root).items():
            hooks.setdefault(event, []).append({"hooks": [hook]})
        _write_json(settings_path, data)
        return {"status": "installed", "previous_binding_state": state,
                "location": str(settings_path), "closeout_readiness": readiness,
                "message": ("Governance SessionStart/SessionEnd hooks installed"
                            + ("; previous governance hooks replaced." if removed else ".")
                            + guidance + _readiness_note(readiness))}

    def verify(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        for path, reader in ((self._settings_path(project_root), self._read_settings_for_install),
                             (self._user_settings_path(), self._read_user_settings)):
            try:
                reader(path)
            except (OSError, ValueError, RecursionError) as exc:
                return {"installed": False, "manual_only": False, "status": "blocked",
                        "binding_state": "STALE_OR_WRONG_BINDING", "location": str(path),
                        "closeout_readiness": closeout_execution_readiness(project_root, framework_root),
                        "note": f"Unable to safely read Gemini settings: {exc}"}
        state, loc = self._binding_state(project_root, framework_root)
        readiness = closeout_execution_readiness(project_root, framework_root)
        disabled_note = (
            " Hooks are configured but disabled by Gemini hooksConfig; enable them explicitly to restore execution."
            if state == "DISABLED_BY_SETTINGS" else ""
        )
        return {"installed": state == "CORRECTLY_INSTALLED", "manual_only": False,
                "binding_state": state, "location": loc, "closeout_readiness": readiness,
                # No pending-hook note: Gemini's SessionEnd hook only writes a
                # resumable checkpoint; it never runs the formal closeout.
                "note": "Configuration binding only; native execution is not verified."
                        + disabled_note + _readiness_note(readiness)}

    def uninstall(self, project_root: Path) -> dict[str, Any]:
        settings_path = self._settings_path(project_root)
        try:
            data = _read_settings_json(settings_path)
        except (OSError, ValueError, RecursionError) as exc:
            return {"agent": self.agent_id, "status": "blocked", "location": str(settings_path),
                    "message": f"Unable to safely read Gemini settings; not modified: {exc}"}
        hooks = data.get("hooks", {})
        if isinstance(hooks, dict) and self._remove_governance_hooks(hooks):
            _write_json(settings_path, data)
            return {
                "agent": self.agent_id,
                "status": "uninstalled",
                "location": str(settings_path),
                "message": "Governance Gemini hooks removed from .gemini/settings.json",
            }
        return {
            "agent": self.agent_id,
            "status": "not_found",
            "message": "No governance Gemini hook found to remove.",
        }

    def print_manual(self, framework_root: Path) -> str:
        entry = self._quote_arg((framework_root / "governance_tools" / "gemini_formal_closeout.py").as_posix())
        base = (f"python {entry} --project-root <PROJECT_ROOT> --session-id <SESSION_ID> "
                f"--transcript-path <SESSION_JSONL>")
        return (
            f"[{self.display_name}] Exiting only writes a resumable checkpoint; formal "
            f"closeout is a separate explicit operation. Prepare the closeout candidate "
            f"first, then run one of:\n\n"
            f"When the owner asks for it in this session:\n\n"
            f"    {base} --owner-request \"<what the owner asked>\"\n\n"
            f"When the owner authorized the closeout in advance, in an [Owner Closeout "
            f"Authorization] block committed before this session started, and its "
            f"condition is met:\n\n"
            f"    {base} --authorization-ref <path>@<commit> --condition-met \"<condition met>\"\n\n"
            f"Never close out on a plan line, a memory next_step, task DONE alone, or an "
            f"authorization you wrote yourself. manual_fallback stays rejected.\n\n"
            f"Install the SessionStart/SessionEnd hooks:\n\n"
            f"    python -m governance_tools.manage_agent_closeout install --agent gemini"
        )


# ── ChatGPT web adapter ───────────────────────────────────────────────────────

class ChatGPTWebAdapter(AgentAdapter):
    """
    ChatGPT web product (chat.openai.com).

    No local session lifecycle hook surface exists.
    ChatGPT web does not interact with local repo files or have a hook
    mechanism that can trigger local commands.

    Tier C: Manual only. Closeout must be run explicitly by the user.
    """

    @property
    def agent_id(self) -> str:
        return "chatgpt-web"

    @property
    def display_name(self) -> str:
        return "ChatGPT (web)"

    @property
    def tier(self) -> str:
        return TIER_C

    @property
    def surface_description(self) -> str:
        return (
            "ChatGPT web has no local session lifecycle hook. "
            "No automated integration is possible. Manual closeout only."
        )

    def detect(self, project_root: Path) -> dict[str, Any]:
        return {"detected": False, "evidence": "ChatGPT web leaves no detectable local artifacts"}

    def install(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        return {
            "status": "manual_only",
            "location": None,
            "message": (
                "ChatGPT web has no local hook surface. No installation possible.\n"
                f"Run manually: {_fmt_cmd(_CLOSEOUT_CMD_BARE, framework_root, project_root)}"
            ),
        }

    def verify(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        return {
            "installed": False,
            "manual_only": True,
            "location": None,
            "note": "Manual only — no automatable integration surface exists for ChatGPT web",
        }

    def uninstall(self, project_root: Path) -> dict[str, Any]:
        return {
            "agent": self.agent_id,
            "status": "not_applicable",
            "message": "ChatGPT web has no installed integration to remove.",
        }

    def print_manual(self, framework_root: Path) -> str:
        cmd = _manual_closeout_cmd(framework_root, self.agent_id, "manual_fallback")
        return (
            f"[{self.display_name}] Manual closeout — run this before ending each ChatGPT session:\n\n"
            f"    {cmd}\n\n"
            f"ChatGPT web has no local hook surface. Automation is not possible.\n"
            f"Recommended: add this command to your session-end checklist or shell alias."
        )


# ── Codex CLI adapter ─────────────────────────────────────────────────────────

class CodexCLIAdapter(AgentAdapter):
    """
    OpenAI Codex CLI and desktop app.

    Integration surface: project-local .codex/hooks.json, SessionStart and Stop.
    SessionStart establishes the root-bound identity required for closeout.
    A Stop hook runs when Codex completes a turn.  The closeout entrypoint uses
    JSON output because Codex requires JSON on stdout for successful Stop hooks.

    Tier A: Codex has a documented project-local lifecycle hook surface.
    Verify/install/repair share a configuration classifier. Project entries
    are preserved, with optional exact binding in .codex/closeout-adapter.json;
    neither a declaration nor configuration success proves native execution.
    """

    _POSIX_CLOSEOUT_MARKER = "# governance:codex-closeout-v1\n"

    @property
    def agent_id(self) -> str:
        return "codex"

    @property
    def display_name(self) -> str:
        return "OpenAI Codex CLI"

    @property
    def tier(self) -> str:
        return TIER_A

    @property
    def surface_description(self) -> str:
        return (
            "Codex SessionStart and Stop hooks in .codex/hooks.json. "
            "Establishes session identity, then runs closeout when Codex completes a turn."
        )

    def detect(self, project_root: Path) -> dict[str, Any]:
        hook_path = self._hook_path(project_root)
        verification = self.verify(project_root, _resolve_framework_root())
        return {
            "detected": hook_path.exists(),
            "installed": verification["installed"],
            "session_start_state": verification["session_start_state"],
            "configuration_state": verification["configuration_state"],
            "evidence": (
                ".codex/hooks.json present. " + verification["note"] if hook_path.exists()
                else "no .codex/hooks.json"
            ),
        }

    @staticmethod
    def _hook_path(project_root: Path) -> Path:
        return project_root / ".codex" / "hooks.json"

    @staticmethod
    def _command_segments(command: str) -> list[list[str]]:
        """Inspect command syntax without running a shell or project code.

        Encoded PowerShell is transport, not evidence of execution or trust.
        This intentionally does not attempt to analyze arbitrary wrapper files.
        """
        try:
            outer = shlex.split(command)
            if (len(outer) >= 3 and outer[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
                    in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}):
                if outer[-2].lower() == "-encodedcommand":
                    command = base64.b64decode(outer[-1], validate=True).decode("utf-16-le")
                elif outer[-2].lower() == "-command":
                    command = outer[-1]
            lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
            lexer.whitespace_split = True
            lexer.commenters = ""
            segments: list[list[str]] = [[]]
            for token in lexer:
                if token in {";", "&&", "||", "|", "&", "then", "else", "{", "}"}:
                    segments.append([])
                else:
                    segments[-1].append(token)
            return [segment for segment in segments if segment]
        except (ValueError, UnicodeError, binascii.Error):
            return []

    @classmethod
    def _looks_like_project_entry(cls, hook: Any) -> bool:
        """Conservative closeout *candidate*, never proof of delegation.

        Invocation with the native Codex identity/trigger pair, or invocation
        of the formal module (including an inline Python import), reserves the
        entry for human verification. Filename/diagnostic text is insufficient.
        """
        if not isinstance(hook, dict) or hook.get("type", "command") != "command":
            return False
        for field in ("command", "commandWindows"):
            command = hook.get(field)
            if not isinstance(command, str):
                continue
            owned_command = cls._is_governance_hook({"type": "command", field: command})
            for tokens in cls._command_segments(command):
                executable = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
                if executable in {"echo", "printf", "write-output", "write-host"}:
                    continue
                # A recognized direct entry remains framework-owned, including
                # stale bindings. Other invocations in the same hook are still
                # inspected, so a mixed direct/project command is not replaced.
                is_python = executable in {"python", "python3", "python.exe", "python3.exe", "$python"}
                if is_python and len(tokens) > 1:
                    entry = tokens[1].replace("\\", "/")
                    if entry.split("/")[-2:] == ["governance_tools", "session_closeout_entry.py"]:
                        if owned_command:
                            continue
                        return True
                    if len(tokens) == 2 and entry == "session_closeout_entry.py":
                        if owned_command:
                            continue
                        return True
                    if tokens[1:3] == ["-m", "governance_tools.session_closeout_entry"]:
                        return True
                    if tokens[1] == "-c" and len(tokens) > 2:
                        if owned_command and tokens[2].startswith((
                            "# governance:claude-closeout-v1\n", cls._POSIX_CLOSEOUT_MARKER,
                        )):
                            continue
                        try:
                            tree = ast.parse(tokens[2])
                        except SyntaxError:
                            tree = ast.Module(body=[], type_ignores=[])
                        for node in ast.walk(tree):
                            if isinstance(node, ast.Import) and any(
                                alias.name == "governance_tools.session_closeout_entry" for alias in node.names
                            ):
                                return True
                            if isinstance(node, ast.ImportFrom) and (
                                node.module == "governance_tools.session_closeout_entry"
                                or (node.module == "governance_tools" and any(
                                    alias.name == "session_closeout_entry" for alias in node.names
                                ))
                            ):
                                return True
                def has_arg(name: str, value: str) -> bool:
                    return any(token == name + "=" + value or (
                        token == name and index + 1 < len(tokens) and tokens[index + 1] == value
                    ) for index, token in enumerate(tokens))
                if has_arg("--agent-id", "codex") and has_arg("--trigger-mode", "native_hook"):
                    return True
        return False

    @staticmethod
    def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def _configuration(self, project_root: Path, framework_root: Path) -> tuple[str, dict, dict]:
        """One classification shared by verify, install and repair."""
        path = self._hook_path(project_root)
        source = "{}\n"
        data: dict[str, Any] = {}
        try:
            if path.exists():
                source = path.read_bytes().decode("utf-8")
                data = json.loads(source, object_pairs_hook=self._json_object)
            if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
                raise ValueError("Expected hooks object")
            for event in ("SessionStart", "Stop"):
                groups = data.get("hooks", {}).get(event, [])
                if not isinstance(groups, list) or any(
                    not isinstance(group, dict) or not isinstance(group.get("hooks", []), list)
                    or any(not isinstance(hook, dict) for hook in group.get("hooks", []))
                    for group in groups
                ):
                    raise ValueError(f"Expected {event} hook groups")
            groups = data.get("hooks", {}).get("Stop", [])
        except (OSError, UnicodeError, ValueError):
            return source, data, {
                "configuration_state": "invalid", "formal_closeout_count": 0,
                "note": "Codex hooks configuration is unreadable or malformed; it was not treated as missing.",
            }

        declaration_path = project_root / ".codex" / "closeout-adapter.json"
        declared = declaration_path.exists()
        declaration: dict[str, Any] = {}
        valid_declaration = False
        if declared:
            try:
                declaration = json.loads(declaration_path.read_text(encoding="utf-8"),
                                         object_pairs_hook=self._json_object)
                if (not isinstance(declaration, dict)
                        or set(declaration) - {"command", "commandWindows", "delegates_to"}
                        or not isinstance(declaration.get("command"), str) or not declaration["command"].strip()
                        or ("commandWindows" in declaration and (
                            not isinstance(declaration["commandWindows"], str) or not declaration["commandWindows"].strip()
                        )) or not isinstance(declaration.get("delegates_to"), str)
                        or not declaration["delegates_to"].strip()):
                    raise ValueError("Invalid adapter declaration")
                target = (project_root / declaration["delegates_to"]).resolve()
                expected = (framework_root / "governance_tools/session_closeout_entry.py").resolve()
                valid_declaration = target == expected and expected.is_file()
            except (OSError, UnicodeError, ValueError):
                declaration = {}

        entries = []
        for group_index, group in enumerate(groups):
            for hook_index, hook in enumerate(group.get("hooks", [])):
                matches = bool(declaration.get("command")) and hook.get("type", "command") == "command" and all(
                    hook.get(field) == declaration.get(field) for field in ("command", "commandWindows")
                )
                owned = self._is_governance_hook(hook)
                project_entry = self._looks_like_project_entry(hook)
                if owned or project_entry or matches:
                    entries.append(((group_index, hook_index), hook, owned, project_entry, matches))

        count = len(entries)
        assessment: dict[str, Any] = {"formal_closeout_count": count}
        if count > 1 and not declared and all(entry[2] and not entry[3] for entry in entries):
            state = "standard_duplicate"
            assessment["replace_positions"] = [entry[0] for entry in entries]
            note = (f"Found {count} framework-owned Codex Stop closeout entries; "
                    "install/repair can consolidate them into one requested framework binding.")
        elif count > 1:
            state = "conflict"
            note = f"Found {count} possible formal Codex Stop closeout entries; configuration conflicts."
        elif declared:
            if count == 1 and valid_declaration and entries[0][4]:
                state = "project_adapter_verified"
                note = ("One project adapter matches .codex/closeout-adapter.json and the requested framework entry. "
                        "Verified here means declaration/configuration binding only; runtime delegation is not verified.")
            else:
                state = "project_adapter_unverified"
                note = (f"Found {count} possible formal Codex Stop closeout entries, but "
                        ".codex/closeout-adapter.json is invalid, does not match the Stop commands, "
                        "or does not name the existing requested framework entry.")
        elif count == 0:
            state = "missing"
            note = "No formal Codex Stop closeout entry was identified."
        elif entries[0][2] and not entries[0][3]:
            if self._is_current_hook(entries[0][1], framework_root, project_root):
                state = "standard"
                note = f"Single governance Codex Stop hook matches requested framework root {framework_root}."
            else:
                state = "standard_stale"
                assessment["replace_positions"] = [entries[0][0]]
                note = "One framework-owned Codex Stop entry is stale or bound to a different framework root."
        else:
            state = "project_adapter_unverified"
            note = ("One possible project-owned formal Codex Stop closeout entry is unverified; "
                    "it is not a missing framework hook.")
        assessment.update(configuration_state=state, note=note)
        return source, data, assessment

    @staticmethod
    def _json_span(source: str, path: tuple) -> tuple[int, int]:
        """Locate one JSON value so unrelated values retain their exact bytes."""
        decoder = json.JSONDecoder()
        start = len(source) - len(source.lstrip())
        _, end = decoder.raw_decode(source, start)
        for part in path:
            cursor = start + 1
            index = 0
            found = False
            while cursor < end - 1:
                cursor += len(source[cursor:]) - len(source[cursor:].lstrip())
                if source[cursor] in "}]":
                    break
                key = index
                if source[start] == "{":
                    key, cursor = decoder.raw_decode(source, cursor)
                    cursor = source.index(":", cursor) + 1
                    cursor += len(source[cursor:]) - len(source[cursor:].lstrip())
                value_start = cursor
                _, cursor = decoder.raw_decode(source, cursor)
                if key == part:
                    start, end = value_start, cursor
                    found = True
                    break
                index += 1
                cursor += len(source[cursor:]) - len(source[cursor:].lstrip())
                if source[cursor] == ",":
                    cursor += 1
            if not found:
                raise KeyError(path)
        return start, end

    @classmethod
    def _set_json_value(cls, source: str, path: tuple, value: Any) -> str:
        replacement = json.dumps(value, ensure_ascii=False)
        try:
            start, end = cls._json_span(source, path)
        except KeyError:
            try:
                start, end = cls._json_span(source, path[:-1])
            except KeyError:
                return cls._set_json_value(source, path[:-1], {path[-1]: value})
            comma = "," if json.loads(source[start:end]) else ""
            return source[:end - 1] + comma + json.dumps(path[-1]) + ": " + replacement + source[end - 1:]
        return source[:start] + replacement + source[end:]

    @classmethod
    def _without_hook(cls, source: str, event: str, group: int, index: int) -> str:
        array_path = ("hooks", event, group, "hooks")
        start, end = cls._json_span(source, array_path + (index,))
        if index:
            start = cls._json_span(source, array_path + (index - 1,))[1]
        else:
            array_start, array_end = cls._json_span(source, array_path)
            if len(json.loads(source[array_start:array_end])) > 1:
                end = cls._json_span(source, array_path + (index + 1,))[0]
        return source[:start] + source[end:]

    @classmethod
    def _without_json_value(cls, source: str, path: tuple) -> str:
        """Remove one group/event without reserializing surviving user values."""
        parent_start, parent_end = cls._json_span(source, path[:-1])
        parent = json.loads(source[parent_start:parent_end])
        keys = list(parent) if isinstance(parent, dict) else list(range(len(parent)))
        position = keys.index(path[-1])
        start, end = cls._json_span(source, path)
        if position:
            start = cls._json_span(source, path[:-1] + (keys[position - 1],))[1]
        else:
            if isinstance(parent, dict):
                start = parent_start + 1
            if len(keys) > 1:
                while source[end].isspace():
                    end += 1
                # _configuration already validated this JSON and its unique keys.
                end += 1  # comma before the next member
        return source[:start] + source[end:]

    def _with_standard_hook(self, source: str, data: dict, assessment: dict,
                            project_root: Path, framework_root: Path) -> str:
        # Replace only framework-owned entries approved by the classifier,
        # retaining installer ordering and the exact bytes of other handlers.
        # Remove backwards so remaining positions stay valid across deletions.
        for group, index in sorted(assessment.get("replace_positions", []), reverse=True):
            source = self._without_hook(source, "Stop", group, index)
        payload = self._hook_payload(framework_root, project_root)
        try:
            start, end = self._json_span(source, ("hooks", "Stop", 0, "hooks"))
        except KeyError:
            if data.get("hooks", {}).get("Stop"):
                source = self._set_json_value(source, ("hooks", "Stop", 0, "hooks"), [payload])
            else:
                source = self._set_json_value(source, ("hooks", "Stop"), [{"hooks": [payload]}])
        else:
            comma = "," if json.loads(source[start:end]) else ""
            source = source[:end - 1] + comma + json.dumps(payload, ensure_ascii=False) + source[end - 1:]
        return source

    @staticmethod
    def _is_governance_hook(hook: Any) -> bool:
        if not isinstance(hook, dict) or hook.get("type", "command") != "command":
            return False
        python_names = {"python", "python3", "python.exe", "python3.exe"}
        for field in ("command", "commandWindows"):
            command = hook.get(field, "")
            if not isinstance(command, str):
                continue
            try:
                tokens = shlex.split(command)
                windows_script = len(tokens) == 4 and tokens[:2] == ["powershell", "-NoProfile"]
                if windows_script and tokens[2] == "-EncodedCommand":
                    tokens = shlex.split(base64.b64decode(tokens[3], validate=True).decode("utf-16-le"))
                elif windows_script and tokens[2] == "-Command":
                    tokens = shlex.split(tokens[3])
                else:
                    windows_script = False
            except (ValueError, TypeError, UnicodeError, binascii.Error):
                continue

            # Recognize the direct legacy entry and marked Claude wrapper,
            # plus our generated shell invocations. A textual mention alone
            # does not give the installer ownership of a custom hook.
            if len(tokens) >= 2 and tokens[0].replace("\\", "/").rsplit("/", 1)[-1] in python_names:
                entry = tokens[1].replace("\\", "/")
                # Keep the exact historical bare command, but a same-named
                # custom executable elsewhere is not owned by Governance.
                if (entry.split("/")[-2:] == ["governance_tools", "session_closeout_entry.py"]
                        or (len(tokens) == 2 and entry == "session_closeout_entry.py")):
                    return True
                if len(tokens) == 3 and tokens[1] == "-c" and tokens[2].startswith("# governance:claude-closeout-v1\n"):
                    return True
            native_posix = command.startswith('repo_root="$(git rev-parse --show-toplevel)" && ')
            for index in range(2, len(tokens)):
                if tokens[index].replace("\\", "/").split("/")[-2:] != ["governance_tools", "session_closeout_entry.py"]:
                    continue
                if windows_script and tokens[index - 2:index] == ["&", "$python"]:
                    return True
                if (native_posix and index >= 4 and tokens[index - 4] in ("then", "else")
                        and tokens[index - 3].rsplit("/", 1)[-1] in python_names
                        and tokens[index - 2] == "-c"
                        and tokens[index - 1].startswith(CodexCLIAdapter._POSIX_CLOSEOUT_MARKER)):
                    return True
                if (native_posix and tokens[index - 2] in ("then", "else")
                        and tokens[index - 1].replace("\\", "/").rsplit("/", 1)[-1] in python_names):
                    return True
        return False

    @classmethod
    def _is_current_hook(cls, hook: Any, framework_root: Path,
                         project_root: Path | None = None) -> bool:
        if not cls._is_governance_hook(hook):
            return False
        # The absolute form stays current so existing consumers are not
        # reported stale; the portable form is current for a framework
        # checkout inside the consumer (#288).
        candidates = [cls._hook_payload(framework_root)]
        if project_root is not None and portable_framework_path(project_root, framework_root):
            candidates.append(cls._hook_payload(framework_root, project_root))
        return any(
            hook.get("type") == expected["type"]
            and all(hook.get(field) == expected[field]
                    for field in ("command", "commandWindows"))
            for expected in candidates
        )

    @staticmethod
    def _hook_payload(framework_root: Path, project_root: Path | None = None) -> dict[str, Any]:
        """Stop closeout hook. With project_root, and a framework checkout
        inside it, the entry is resolved from the repository root at run time,
        so a committed .codex/hooks.json works on any machine or clone (#288).
        """
        # A Python startup failure can look like a successful Stop or a retry.
        blocked = ("Governance closeout blocked (NOT_PERSISTED): "
                   "missing or unreadable framework entrypoint session_closeout_entry.py.")

        def posix_run(entry):
            # Read and execute the same bytes, leaving the entry's exit status intact.
            loader = CodexCLIAdapter._POSIX_CLOSEOUT_MARKER + (
                "import os, stat, sys\n"
                "\n"
                "def load_entry(entry):\n"
                "    def open_nonblocking(path, flags):\n"
                "        return os.open(path, flags | getattr(os, 'O_NONBLOCK', 0))\n"
                "\n"
                "    try:\n"
                "        with open(entry, 'rb', opener=open_nonblocking) as stream:\n"
                "            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):\n"
                "                raise OSError('entrypoint is not a regular file')\n"
                "            return stream.read()\n"
                "    except OSError:\n"
                f"        print({blocked!r}, file=sys.stderr)\n"
                "        sys.exit(1)\n"
                "\n"
                "sys.argv = sys.argv[1:]\n"
                "__file__ = sys.argv[0]\n"
                "if not getattr(sys.flags, 'safe_path', False):\n"
                "    sys.path[0] = os.path.dirname(os.path.realpath(__file__))\n"
                "exec(compile(load_entry(__file__), __file__, 'exec'))\n"
            )
            args = (
                f'-c {shlex.quote(loader)} {entry} --format json '
                '--agent-id codex --trigger-mode native_hook --project-root "$repo_root"'
            )
            return (
                f'if [ -x "$repo_root/.venv/bin/python" ]; then "$repo_root/.venv/bin/python" {args}; '
                f'else python3 {args}; fi'
            )

        def windows_run(entry):
            # OpenRead denies writers while Python runs. Reading the stream
            # also detects a mandatory byte-range lock on an openable file.
            return (
                "$stream = $null; try { "
                f"$stream = [System.IO.File]::OpenRead({entry}); "
                "$stream.CopyTo([System.IO.Stream]::Null) "
                "} catch { "
                "if ($null -ne $stream) { $stream.Dispose() }; "
                f"[Console]::Error.WriteLine('{blocked}'); exit 1 "
                "}; try { "
                f"& $python {entry} --project-root $repo --format json "
                "--agent-id codex --trigger-mode native_hook; exit $LASTEXITCODE "
                "} finally { $stream.Dispose() }"
            )

        rel = portable_framework_path(project_root, framework_root) if project_root is not None else None
        if rel:
            posix_entry = f'"$repo_root/{rel}/governance_tools/session_closeout_entry.py"'
            windows_entry = f'"$repo/{rel}/governance_tools/session_closeout_entry.py"'
            posix_command = _POSIX_ROOT + posix_run(posix_entry)
            windows_script = (
                _windows_python_prologue("Codex closeout")
                + windows_run(windows_entry)
            )
            return {
                "type": "command",
                "command": posix_command,
                "commandWindows": _encode_powershell(windows_script),
                "timeout": 30,
                "statusMessage": "Running governance session closeout...",
            }
        entrypoint = framework_root / "governance_tools" / "session_closeout_entry.py"
        posix_command = (
            'repo_root="$(git rev-parse --show-toplevel)" && '
            + posix_run(shlex.quote(entrypoint.as_posix()))
        )
        windows_entrypoint = "'" + entrypoint.as_posix().replace("'", "''") + "'"
        windows_script = (
            '$repo = git rev-parse --show-toplevel; '
            "$candidates = @((Join-Path $repo '.venv-ci\\Scripts\\python.exe'), "
            "(Join-Path $repo '.venv\\Scripts\\python.exe')); "
            '$python = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1; '
            "if (-not $python) { $python = (Get-Command python -ErrorAction SilentlyContinue).Source }; "
            "if (-not $python) { Write-Error 'No Python interpreter found for Codex closeout'; exit 1 }; "
            + windows_run(windows_entrypoint)
        )
        # Transport the literal script through the outer native-hook shell.
        # Quoted -Command lets outer PowerShell expand our variables too early.
        windows_command = "powershell -NoProfile -EncodedCommand " + base64.b64encode(
            windows_script.encode("utf-16-le")
        ).decode("ascii")
        return {
            "type": "command",
            "command": posix_command,
            "commandWindows": windows_command,
            "timeout": 30,
            "statusMessage": "Running governance session closeout...",
        }

    def _find_current_hook(self, project_root: Path, framework_root: Path) -> bool:
        return self.verify(project_root, framework_root)["installed"]

    def install(self, project_root: Path, framework_root: Path, *, preflight: bool = False) -> dict[str, Any]:
        hook_path = self._hook_path(project_root)
        source, data, assessment = self._configuration(project_root, framework_root)
        state = assessment["configuration_state"]
        if state not in {"missing", "standard_stale", "standard_duplicate", "standard", "project_adapter_verified"}:
            return {
                "status": "blocked",
                "configuration_state": state,
                "formal_closeout_count": assessment["formal_closeout_count"],
                "location": str(hook_path),
                "message": assessment["note"] + (
                    " No configuration changed. The human must decide which formal entry to retain, "
                    "check or correct the project adapter declaration, or explicitly remove the conflict. "
                    "Do not add a direct entry alongside a project adapter. "
                    "Configuration binding only; native execution is not verified."
                ),
            }
        start_state, start_reasons = assess_session_start_hooks(data.get("hooks", {}), project_root, framework_root)
        if start_state == INSTALLED_INCORRECTLY:
            return {
                "status": "blocked",
                "configuration_state": state,
                "session_start_state": start_state,
                "location": str(hook_path),
                "message": "SessionStart wiring needs review: " + "; ".join(start_reasons)
                + ". No configuration changed; differing identity bindings are never replaced automatically.",
            }
        if state == "standard" and start_state == INSTALLED_CORRECTLY:
            return {
                "status": "already_installed",
                "configuration_state": state,
                "location": str(hook_path),
                "message": "Governance Codex SessionStart and Stop hooks already match the requested framework binding.",
            }
        if state == "project_adapter_verified" and start_state == INSTALLED_CORRECTLY:
            return {
                "status": "already_configured",
                "configuration_state": state,
                "formal_closeout_count": assessment["formal_closeout_count"],
                "location": str(hook_path),
                "message": assessment["note"] + (
                    " No configuration changed. Configuration binding only; native execution, "
                    "hook trust and formal closeout are not verified."
                ),
            }
        if preflight:
            return {"status": "ready"}
        # Preflight both events before writing either. A declared Stop adapter
        # stays intact when its missing SessionStart identity hook is added.
        if state not in {"standard", "project_adapter_verified"}:
            source = self._with_standard_hook(source, data, assessment, project_root, framework_root)
        if start_state == NOT_INSTALLED:
            payload = _portable_session_start_payload(project_root, framework_root) \
                or _session_start_payload(project_root, framework_root)
            group = {"matcher": SESSION_START_MATCHER, "hooks": [payload]}
            try:
                start, end = self._json_span(source, ("hooks", "SessionStart"))
            except KeyError:
                source = self._set_json_value(source, ("hooks", "SessionStart"), [group])
            else:
                comma = "," if json.loads(source[start:end]) else ""
                source = source[:end - 1] + comma + json.dumps(group, ensure_ascii=False) + source[end - 1:]
        hook_path.parent.mkdir(parents=True, exist_ok=True)
        hook_path.write_bytes(source.encode("utf-8"))
        portable = bool(portable_framework_path(project_root, framework_root))
        return {
            "status": "installed",
            "configuration_state": "project_adapter_verified" if state == "project_adapter_verified" else "standard",
            "location": str(hook_path),
            "portable": portable,
            "message": f"Governance Codex SessionStart and Stop hooks configured in {hook_path}." + (
                "" if portable else
                " It uses absolute paths (framework outside the consumer, or a path that needs"
                " shell quoting), so it is not portable to another machine or clone."
            ) + " Hook trust remains an explicit user action in Codex /hooks; it was not changed.",
        }

    def repair(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        # Reuse the classifier and successful no-op for a verified adapter;
        # its configuration match never authorizes replacing the project entry.
        result = self.install(project_root, framework_root)
        if result["status"] in {"already_installed", "already_configured"}:
            result["status"] = "no_repair_needed"
        return {"agent": self.agent_id, **result, "repaired": result["status"] == "installed"}

    def verify(self, project_root: Path, framework_root: Path) -> dict[str, Any]:
        hook_path = self._hook_path(project_root)
        _, data, assessment = self._configuration(project_root, framework_root)
        state = assessment["configuration_state"]
        if state == "invalid":
            start_state, start_reasons = INSTALLED_INCORRECTLY, ["SessionStart wiring cannot be verified"]
        else:
            start_state, start_reasons = assess_session_start_hooks(data.get("hooks", {}), project_root, framework_root)
        installed = state in {"standard", "project_adapter_verified"} and start_state == INSTALLED_CORRECTLY
        return {
            "installed": installed,
            "configuration_state": state,
            "session_start_state": start_state,
            "formal_closeout_count": assessment["formal_closeout_count"],
            "manual_only": False,
            "location": str(hook_path) if hook_path.exists() else None,
            "note": assessment["note"] + " "
            + ("SessionStart identity hook matches the requested framework and project root."
               if start_state == INSTALLED_CORRECTLY else "; ".join(start_reasons) + ".")
            + " Configuration binding only; native execution is not verified."
            + (_PENDING_HOOK_NOTE if installed else ""),
        }

    def uninstall(self, project_root: Path) -> dict[str, Any]:
        hook_path = self._hook_path(project_root)
        framework_root = _resolve_framework_root()
        source, data, assessment = self._configuration(project_root, framework_root)
        state = assessment["configuration_state"]
        if state in {"invalid", "conflict", "project_adapter_unverified"}:
            return {"agent": self.agent_id, "status": "blocked", "location": str(hook_path),
                    "message": assessment["note"] + " No configuration changed; review before uninstalling."}
        positions = []
        for event in ("SessionStart", "Stop"):
            for group_index, group in enumerate(data.get("hooks", {}).get(event, [])):
                for index, hook in enumerate(group.get("hooks", [])):
                    if event == "Stop":
                        removable = state != "project_adapter_verified" and self._is_governance_hook(hook)
                    else:
                        # A textual mention or a different binding is reserved
                        # for review, not installer ownership of a user hook.
                        removable = is_framework_session_start_hook(group, hook, project_root)
                    if removable:
                        positions.append((event, group_index, index))
        if positions:
            for event, group, index in sorted(positions, reverse=True):
                source = self._without_hook(source, event, group, index)
                group_path = ("hooks", event, group)
                start, end = self._json_span(source, group_path + ("hooks",))
                if not json.loads(source[start:end]):
                    source = self._without_json_value(source, group_path)
                    start, end = self._json_span(source, ("hooks", event))
                    if not json.loads(source[start:end]):
                        source = self._without_json_value(source, ("hooks", event))
            hook_path.write_bytes(source.encode("utf-8"))
            return {
                "agent": self.agent_id,
                "status": "uninstalled",
                "location": str(hook_path),
                "message": "Matching governance Codex SessionStart/Stop hooks removed; project hooks preserved.",
            }
        return {
            "agent": self.agent_id,
            "status": "not_found",
            "message": "No matching governance Codex SessionStart/Stop hooks found to remove.",
        }

    def print_manual(self, framework_root: Path) -> str:
        cmd = _manual_closeout_cmd(framework_root, self.agent_id, "manual_fallback")
        return (
            f"[{self.display_name}] Manual closeout (fallback if Stop hook is not installed):\n\n"
            f"    {cmd}\n\n"
            f"Not for a PREPARED (R2) candidate: manual_fallback is refused for it "
            f"(RELEASE_PROOF_INVALID).\n\n"
            f"First inspect the SessionStart and Stop configuration (run from the framework checkout):\n\n"
            f"    python -m governance_tools.manage_agent_closeout --project-root <PROJECT_ROOT> verify --agent codex\n\n"
            f"Install/repair add missing SessionStart identity wiring. For Stop, they add only when missing, "
            f"replace one stale framework entry, or consolidate duplicates when all formal entries are "
            f"framework-owned. A verified project adapter is preserved; when SessionStart is also correct, "
            f"installation is a successful no-op. Unverified adapters, conflicts and invalid settings remain blocked. "
            f"An adapter match verifies configuration only, not execution, hook trust or formal closeout. "
            f"Do not add a direct entry alongside an adapter. See docs/hook-coverage-model.md "
            f"for the .codex/closeout-adapter.json declaration."
        )


# ── Registry ──────────────────────────────────────────────────────────────────

_ADAPTERS: dict[str, AgentAdapter] = {
    a.agent_id: a for a in [
        ClaudeAdapter(),
        CopilotAdapter(),
        GeminiAdapter(),
        ChatGPTWebAdapter(),
        CodexCLIAdapter(),
    ]
}

KNOWN_AGENTS = list(_ADAPTERS.keys())


def get_adapter(agent_id: str) -> AgentAdapter | None:
    return _ADAPTERS.get(agent_id)


# ── Operations ────────────────────────────────────────────────────────────────

def op_status(project_root: Path, framework_root: Path) -> list[dict[str, Any]]:
    results = []
    for agent_id, adapter in _ADAPTERS.items():
        v = adapter.verify(project_root, framework_root)
        cap = adapter.capability()
        fallback_required = bool(cap.get("fallback_required")) or not bool(v["installed"])
        enforcement_level = "NATIVE_HOOK" if cap.get("auto_trigger_capable", False) else "MANUAL_FALLBACK"
        compliance_status = "READY" if v["installed"] else "PENDING_INSTALL"
        if v.get("configuration_state") in {"project_adapter_unverified", "conflict", "invalid"}:
            compliance_status = "NEEDS_DECISION"
        if enforcement_level == "MANUAL_FALLBACK":
            compliance_status = "PENDING_MANUAL_ACTION"
        results.append({
            "agent": agent_id,
            "display_name": cap["display_name"],
            "tier": cap["tier"],
            "tier_label": cap["tier_label"],
            "hook_surface": cap["surface_description"],
            "enforcement_level": enforcement_level,
            "installed": v["installed"],
            "manual_only": v.get("manual_only", False),
            "auto_trigger_capable": cap.get("auto_trigger_capable", False),
            "fallback_required": fallback_required,
            "compliance_status": compliance_status,
            "location": v.get("location"),
            "note": v.get("note"),
            **{key: v[key] for key in ("configuration_state", "formal_closeout_count") if key in v},
        })
    return results


def _run_synthetic_smoke(project_root: Path, framework_root: Path, agent_id: str) -> dict[str, Any]:
    import subprocess

    cmd = [
        sys.executable,
        str(framework_root / "governance_tools" / "session_closeout_entry.py"),
        "--project-root",
        str(project_root),
        "--format",
        "json",
        "--agent-id",
        agent_id,
        "--trigger-mode",
        "synthetic_smoke",
    ]
    if agent_id == "codex":
        from uuid import uuid4
        from runtime_hooks.core._canonical_closeout import write_session_envelope

        # Synthetic execution owns a fresh identity; never consume a live
        # session candidate through the repository-wide fallback pointer.
        session_id = f"codex-smoke-{uuid4().hex}"
        write_session_envelope(session_id, project_root, provider="codex")
        cmd.extend(["--session-id", session_id])
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    stdout = proc.stdout.strip()
    payload: dict[str, Any] = {}
    if stdout:
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            payload = {"raw_stdout": stdout}

    evidence_path = project_root / "artifacts" / "runtime" / "closeout-trigger-evidence.ndjson"
    receipt_dir = project_root / "artifacts" / "runtime" / "closeout-receipts"
    receipt_recorded = False
    receipt_path_latest: str | None = None
    receipt_exit_code_ok = False
    receipt_artifact_exists = False
    memory_eligibility_evaluated = False
    memory_write_required = False
    memory_write_performed = False
    evidence_recorded = False
    if evidence_path.exists():
        lines = [line for line in evidence_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for line in reversed(lines[-20:]):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("agent_id") == agent_id and row.get("trigger_mode") == "synthetic_smoke":
                evidence_recorded = True
                break
    if receipt_dir.exists():
        for receipt in sorted(receipt_dir.glob("closeout_receipt_*.json"), reverse=True):
            try:
                data = json.loads(receipt.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if data.get("agent_id") == agent_id and data.get("trigger_mode") == "synthetic_smoke":
                receipt_recorded = True
                receipt_path_latest = str(receipt)
                receipt_exit_code_ok = data.get("exit_code") == 0
                artifact_path = str(data.get("closeout_artifact_path") or "").strip()
                receipt_artifact_exists = bool(artifact_path) and Path(artifact_path).exists()
                memory_eligibility_evaluated = bool(data.get("memory_eligibility_evaluated"))
                memory_write_required = bool(data.get("memory_write_required"))
                memory_write_performed = bool(data.get("memory_write_performed"))
                break

    compliant = (
        proc.returncode == 0
        and evidence_recorded
        and receipt_recorded
        and receipt_exit_code_ok
        and receipt_artifact_exists
        and memory_eligibility_evaluated
        and (not memory_write_required or memory_write_performed)
    )
    return {
        "agent": agent_id,
        "status": "pass" if compliant else "fail",
        "compliance_status": "COMPLIANT" if compliant else "NON_COMPLIANT",
        "exit_code": proc.returncode,
        "evidence_recorded": evidence_recorded,
        "evidence_path": str(evidence_path) if evidence_path.exists() else None,
        "receipt_recorded": receipt_recorded,
        "receipt_exit_code_ok": receipt_exit_code_ok,
        "receipt_artifact_exists": receipt_artifact_exists,
        "memory_eligibility_evaluated": memory_eligibility_evaluated,
        "memory_write_required": memory_write_required,
        "memory_write_performed": memory_write_performed,
        "receipt_path": receipt_path_latest,
        "closeout_artifact_path": payload.get("canonical_closeout_artifact"),
    }


def op_capabilities() -> list[dict[str, Any]]:
    return [a.capability() for a in _ADAPTERS.values()]


def _antigravity_handoff(project_root: Path, session_id: str) -> dict[str, Any]:
    """Point a successor to this worktree's state after an explicitly requested handoff."""
    from runtime_hooks.core._canonical_closeout import read_session_envelope

    envelope = read_session_envelope(session_id, project_root)
    result = {"agent": "antigravity", "session_id": session_id, "project_root": str(project_root),
              "formal_closeout": "NOT_PERSISTED"}
    if not envelope or envelope.get("schema_version") != "1.1" or envelope.get("provider") != "antigravity":
        return {**result, "status": "blocked", "message": "A matching root-bound Antigravity session is required."}
    sources = ["PLAN.md", "memory/01_active_task.md"]
    for relative in sources:
        path = project_root / relative
        if not path.is_file() or path.resolve() != path:
            return {**result, "status": "blocked", "message": f"Missing or redirected handoff source: {relative}"}
    return {**result, "status": "manual_handoff", "sources": sources,
            "message": "Open a fresh session in this worktree. Read PLAN.md and memory/01_active_task.md "
                       "and confirm the current authorized task before acting."}


# ── Output formatting ─────────────────────────────────────────────────────────

def _fmt_status_human(results: list[dict[str, Any]]) -> str:
    lines = ["[manage_agent_closeout] status\n"]
    for r in results:
        if r["installed"]:
            marker = "✓"
        elif r["manual_only"]:
            marker = "—"
        else:
            marker = "✗"
        lines.append(
            f"  {marker} {r['display_name']:<24} "
            f"Tier {r['tier']}  {r['note']}"
        )
    lines += [
        "",
        "Legend: ✓ installed   ✗ not installed   — manual/stub only",
    ]
    return "\n".join(lines)


def _fmt_capabilities_human(caps: list[dict[str, Any]]) -> str:
    lines = ["[manage_agent_closeout] capabilities\n"]
    for c in caps:
        lines.append(f"  {c['display_name']:<24} Tier {c['tier']}  {c['tier_label']}")
        lines.append(f"      {c['surface_description']}")
        lines.append("")
    return "\n".join(lines)


def _fmt_op_human(result: dict[str, Any], operation: str) -> str:
    agent = result.get("agent", "?")
    if "installed" in result and operation in ("verify",):
        status_val = (
            "installed" if result["installed"]
            else "manual_only" if result.get("manual_only")
            else "not_installed"
        )
    else:
        status_val = result.get("status", "?")
    lines = [
        f"[manage_agent_closeout] {operation} --agent {agent}",
        f"status={status_val}",
    ]
    if result.get("location"):
        lines.append(f"location={result['location']}")
    if operation == "smoke":
        lines.append(f"exit_code={result.get('exit_code')}")
        lines.append(f"evidence_recorded={result.get('evidence_recorded')}")
        lines.append(f"receipt_recorded={result.get('receipt_recorded')}")
        lines.append(f"receipt_exit_code_ok={result.get('receipt_exit_code_ok')}")
        lines.append(f"receipt_artifact_exists={result.get('receipt_artifact_exists')}")
        lines.append(f"memory_eligibility_evaluated={result.get('memory_eligibility_evaluated')}")
        lines.append(f"memory_write_required={result.get('memory_write_required')}")
        lines.append(f"memory_write_performed={result.get('memory_write_performed')}")
        lines.append(f"compliance_status={result.get('compliance_status')}")
        if result.get("evidence_path"):
            lines.append(f"evidence_path={result['evidence_path']}")
        if result.get("receipt_path"):
            lines.append(f"receipt_path={result['receipt_path']}")
        if result.get("closeout_artifact_path"):
            lines.append(f"closeout_artifact_path={result['closeout_artifact_path']}")
    msg = result.get("message") or result.get("note", "")
    if msg:
        lines.append(f"message={msg}")
    return "\n".join(lines)


# ── CLI ───────────────────────────────────────────────────────────────────────

def _preflight_all_settings(project_root: Path, framework_root: Path) -> dict[str, Any] | None:
    """Check every managed JSON input before a multi-agent install writes."""
    claude = ClaudeAdapter()
    gemini = GeminiAdapter()
    copilot = CopilotAdapter()
    checks = [
        ("claude", project_root / ".claude/settings.json", claude._read_settings_for_install),
        ("claude", project_root / ".claude/settings.local.json", _read_settings_json),
        ("claude", Path.home() / ".claude/settings.json", _read_settings_json),
        ("gemini", gemini._settings_path(project_root), gemini._read_settings_for_install),
        ("gemini", gemini._user_settings_path(), gemini._read_user_settings),
        ("codex", project_root / ".codex/hooks.json", _read_settings_json),
    ]
    checks.extend(("copilot", path, _read_settings_json)
                  for path in sorted(copilot._hook_path(project_root).parent.glob("*.json")))
    for agent, path, reader in checks:
        try:
            reader(path)
        except (OSError, ValueError, RecursionError) as exc:
            return {"agent": agent, "status": "blocked", "location": str(path),
                    "message": f"Unable to safely read settings; not modified: {exc}"}
    for adapter in (claude, copilot, gemini, CodexCLIAdapter()):
        result = adapter.install(project_root, framework_root, preflight=True)
        if result.get("status") in {"blocked", "error"}:
            return {"agent": adapter.agent_id, **result}
    from governance_tools import hook_installer
    source = framework_root / hook_installer.AGENT_CONTRACT_TEMPLATE_REL
    if source.is_file():
        path = source
        agent = "claude"
        try:
            block = hook_installer._extract_managed_block(
                hook_installer._read_text(source), hook_installer.AGENT_CONTRACT_BLOCK_BEGIN,
                hook_installer.AGENT_CONTRACT_BLOCK_END)
            for agent, filename in (("claude", "CLAUDE.md"), ("claude", "AGENTS.md"),
                                    ("gemini", "GEMINI.md")):
                path = project_root / filename
                existing = path.read_bytes().decode("utf-8") if path.is_file() else None
                hook_installer._splice_agent_contract(existing, block)
        except (OSError, ValueError) as exc:
            return {"agent": agent, "status": "blocked",
                    "location": str(path), "message": f"Unable to project instructions; not modified: {exc}"}
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Manage session closeout integrations for AI agents. "
            "The core closeout pipeline (session_closeout_entry.py) is agent-agnostic. "
            "This tool manages how each agent triggers that pipeline."
        )
    )
    parser.add_argument("--project-root", default=".", help="Project root (default: .)")
    parser.add_argument("--format", choices=["human", "json"], default="human")

    sub = parser.add_subparsers(dest="operation", required=True)

    sub.add_parser("status", help="Show integration status for all agents")
    sub.add_parser("capabilities", help="Show capability tiers for all agents")

    for op in ("install", "verify", "repair", "uninstall", "smoke"):
        codex_help = (
            " For Codex, verify checks SessionStart identity wiring and classifies formal Stop entries. "
            "Install/repair add missing SessionStart wiring. For Stop, they add only when missing, "
            "replace one stale framework entry, or consolidate duplicates only when all formal entries "
            "are framework-owned. A verified project adapter is preserved, with a successful no-op "
            "when SessionStart is also correct; "
            "unverified adapters, conflicts and invalid settings remain blocked for a human decision. "
            "A matching .codex/closeout-adapter.json declaration verifies configuration only, "
            "not execution, hook trust or formal closeout. "
            "See docs/hook-coverage-model.md."
        ) if op in {"install", "verify", "repair"} else ""
        p = sub.add_parser(op, help=f"{op.capitalize()} integration for an agent",
                           description=f"{op.capitalize()} integration for an agent." + codex_help)
        p.add_argument("--agent", choices=KNOWN_AGENTS + ["all"], required=True)

    pm = sub.add_parser("print-manual", help="Print manual closeout instructions for an agent")
    pm.add_argument("--agent", choices=[*KNOWN_AGENTS, "antigravity"], required=True)

    handoff = sub.add_parser("handoff", help="Print read-only continuation instructions for a bound session")
    handoff.add_argument("--agent", choices=["antigravity"], required=True)
    handoff.add_argument("--session-id", required=True, help="ID of the Antigravity conversation being handed off")

    args = parser.parse_args()
    project_root = Path(args.project_root).resolve()
    framework_root = _resolve_framework_root()

    if args.operation == "status":
        results = op_status(project_root, framework_root)
        if args.format == "json":
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            print(_fmt_status_human(results))
        return 0

    if args.operation == "capabilities":
        caps = op_capabilities()
        if args.format == "json":
            print(json.dumps(caps, ensure_ascii=False, indent=2))
        else:
            print(_fmt_capabilities_human(caps))
        return 0

    if args.operation == "print-manual":
        if args.agent == "antigravity":
            print("On an explicit handoff, use the conversation ID from Antigravity's SessionStart:\n"
                  "  python -m governance_tools.manage_agent_closeout --project-root <worktree> "
                  "--format json handoff --agent antigravity --session-id <conversation-id>\n"
                  "This prints continuation instructions. Formal closeout remains NOT_PERSISTED. "
                  "An ordinary Stop is a turn boundary.")
            return 0
        adapter = get_adapter(args.agent)
        if not adapter:
            print(f"Unknown agent: {args.agent}", file=sys.stderr)
            return 1
        print(adapter.print_manual(framework_root))
        return 0

    if args.operation == "handoff":
        result = _antigravity_handoff(project_root, args.session_id)
        if args.format == "json":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"{result['status']} ({result['project_root']}, session {result['session_id']})\n"
                  f"{result['message']}\nFormal closeout: {result['formal_closeout']}")
        return 0 if result["status"] == "manual_handoff" else 1

    # install / verify / repair / uninstall
    agents = KNOWN_AGENTS if args.agent == "all" else [args.agent]
    results = []
    if args.operation == "install" and args.agent == "all":
        blocked = _preflight_all_settings(project_root, framework_root)
        if blocked:
            results.append(blocked)
    for agent_id in agents if not results else []:
        adapter = get_adapter(agent_id)
        if not adapter:
            results.append({"agent": agent_id, "status": "unknown_agent"})
            continue
        if args.operation == "install":
            r = adapter.install(project_root, framework_root)
            results.append({"agent": agent_id, **r})
        elif args.operation == "verify":
            r = adapter.verify(project_root, framework_root)
            results.append({"agent": agent_id, **r})
        elif args.operation == "repair":
            results.append(adapter.repair(project_root, framework_root))
        elif args.operation == "uninstall":
            results.append(adapter.uninstall(project_root))
        elif args.operation == "smoke":
            results.append(_run_synthetic_smoke(project_root, framework_root, agent_id))

    if args.format == "json":
        out = results[0] if len(results) == 1 else results
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for r in results:
            print(_fmt_op_human(r, args.operation))

    if args.operation == "verify":
        all_ok = all(r.get("installed") or r.get("manual_only") for r in results)
        return 0 if all_ok else 1
    if args.operation == "smoke":
        all_ok = all(r.get("status") == "pass" for r in results)
        return 0 if all_ok else 1
    if args.operation in {"install", "repair", "uninstall"}:
        failed = any(r.get("status") in {"blocked", "error", "unknown_agent"} for r in results)
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
