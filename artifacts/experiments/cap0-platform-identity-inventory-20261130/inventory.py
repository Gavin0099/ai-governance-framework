"""CAP0 read-only inventory: which platform identities each governance surface defines.

Derives the sets from the source files rather than from any hand-written table, so the
CAP0 candidate's matrix can be regenerated and checked. Reads only; writes nothing.

Run from the framework root:
    python -I artifacts/experiments/cap0-platform-identity-inventory-20261130/inventory.py
Exits non-zero if a surface cannot be read, so a silent empty set cannot look like a result.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

KNOWN = (
    "antigravity", "chatgpt", "claude", "claude_code", "codex", "codex_cli",
    "copilot", "copilot_cli", "gemini", "hermes", "vscode_copilot",
)


def fail(message: str) -> None:
    print(f"ERROR: {message}")
    sys.exit(1)


def adapter_surface() -> dict[str, list[str]]:
    """Adapter modules on disk, and the lifecycle event names each one mentions."""
    base = ROOT / "runtime_hooks" / "adapters"
    if not base.is_dir():
        fail(f"adapter directory missing: {base}")
    events = re.compile(
        r'"(session_start|session_end|SessionStart|SessionEnd|Stop|stop|pre_task|post_task)"'
    )
    found: dict[str, list[str]] = {}
    for directory in sorted(p for p in base.iterdir() if p.is_dir()):
        names: set[str] = set()
        for module in sorted(directory.glob("*.py")):
            names.update(events.findall(module.read_text(encoding="utf-8", errors="replace")))
        found[directory.name] = sorted(names)
    return found


def delivery_allow_list() -> list[str]:
    """The literal set `format_platform_envelope` accepts, read from the AST."""
    source = ROOT / "runtime_hooks" / "core" / "memory_delivery.py"
    if not source.is_file():
        fail(f"memory delivery module missing: {source}")
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "format_platform_envelope":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Set):
                    values = [e.value for e in inner.elts if isinstance(e, ast.Constant)]
                    if values:
                        return sorted(values)
    fail("no platform set literal found in format_platform_envelope")
    return []


def delivery_wiring() -> list[str]:
    """Adapters that actually call build_memory_delivery."""
    base = ROOT / "runtime_hooks" / "adapters"
    wired = []
    for directory in sorted(p for p in base.iterdir() if p.is_dir()):
        for module in directory.glob("*.py"):
            if "build_memory_delivery" in module.read_text(encoding="utf-8", errors="replace"):
                wired.append(directory.name)
                break
    return sorted(set(wired))


def closeout_registry() -> list[str]:
    """agent_id values the closeout manager defines."""
    source = ROOT / "governance_tools" / "manage_agent_closeout.py"
    if not source.is_file():
        fail(f"closeout manager missing: {source}")
    tree = ast.parse(source.read_text(encoding="utf-8"))
    ids: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "agent_id":
            for inner in ast.walk(node):
                if isinstance(inner, ast.Return) and isinstance(inner.value, ast.Constant):
                    if isinstance(inner.value.value, str):
                        ids.add(inner.value.value)
    if not ids:
        fail("no agent_id return literals found")
    return sorted(ids)


def model_registry() -> list[str]:
    """Platform labels in the model capability registry table."""
    source = ROOT / ".agent" / "model-routing.md"
    if not source.is_file():
        fail(f"model routing doc missing: {source}")
    rows = []
    in_table = False
    for line in source.read_text(encoding="utf-8").splitlines():
        if line.startswith("## Model Capability Registry"):
            in_table = True
            continue
        if in_table:
            if line.startswith("## "):
                break
            if line.startswith("|") and "---" not in line:
                cell = line.split("|")[1].strip()
                if cell and not cell.startswith("Platform"):
                    rows.append(cell)
    if not rows:
        fail("model capability registry table is empty")
    return rows


def normalize(label: str) -> set[str]:
    """Map a free-text registry label onto the known identifier vocabulary."""
    text = label.lower()
    hits = set()
    if "codex" in text:
        hits.add("codex_cli" if "cli" in text else "codex")
    if "claude" in text:
        hits.add("claude_code")
    if "copilot" in text:
        hits.add("copilot_cli" if "cli" in text else "copilot")
    if "gemini" in text:
        hits.add("gemini")
    if "antigravity" in text:
        hits.add("antigravity")
    return hits


def main() -> int:
    adapters = adapter_surface()
    allow = delivery_allow_list()
    wired = delivery_wiring()
    closeout = closeout_registry()
    registry = model_registry()
    registry_ids = sorted({i for row in registry for i in normalize(row)})

    print("CAP0 platform identity inventory")
    print(f"framework root: {ROOT}")
    print()
    print("[1] adapter modules on disk, with lifecycle event names mentioned")
    for name, events in adapters.items():
        print(f"    {name:14s} {', '.join(events) if events else '(no lifecycle event literals)'}")
    print()
    print("[2] memory delivery allow-list (format_platform_envelope)")
    print(f"    {', '.join(allow)}")
    print()
    print("[3] adapters that call build_memory_delivery")
    print(f"    {', '.join(wired)}")
    print()
    print("[4] closeout manager agent_id values")
    print(f"    {', '.join(closeout)}")
    print()
    print("[5] model capability registry rows")
    for row in registry:
        print(f"    {row}")
    print(f"    -> normalized: {', '.join(registry_ids)}")
    print()

    sets = {
        "adapters": set(adapters),
        "delivery_allow_list": set(allow),
        "delivery_wired": set(wired),
        "closeout_registry": set(closeout),
        "model_registry": set(registry_ids),
    }
    union = sorted(set().union(*sets.values()))
    print("[6] membership of each identifier across the surfaces")
    header = "identifier".ljust(18) + "".join(k[:12].ljust(14) for k in sets)
    print(f"    {header}")
    for identifier in union:
        row = identifier.ljust(18) + "".join(
            ("yes" if identifier in members else "-").ljust(14) for members in sets.values()
        )
        print(f"    {row}")
    print()
    everywhere = sorted(set.intersection(*sets.values()))
    print(f"[7] present on every surface: {', '.join(everywhere) if everywhere else '(none)'}")
    print(f"    identifiers in the union: {len(union)}")
    print(f"    identifiers on all five surfaces: {len(everywhere)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
