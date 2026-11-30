"""CAP0 read-only inventory: which platform identities each governance surface defines.

Derives the sets from the source files rather than from any hand-written table, so the
CAP0 candidate's matrix can be regenerated and checked. Reads only; writes nothing.

Run from the framework root:
    python -I artifacts/experiments/cap0-platform-identity-inventory-20261130/inventory.py
Exits non-zero if a surface cannot be read, so a silent empty set cannot look like a result.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

EVENT_NAMES = {
    "SessionStart", "SessionEnd", "Stop", "UserPromptSubmit",
    "sessionStart", "sessionEnd", "session_start", "session_end",
    "stop", "pre_task", "post_task",
}


def fail(message: str) -> None:
    print(f"ERROR: {message}")
    sys.exit(1)


def adapter_sources() -> dict[str, list[ast.Module]]:
    """Discover adapter directories by their implementation modules."""
    base = ROOT / "runtime_hooks" / "adapters"
    if not base.is_dir():
        fail(f"adapter directory missing: {base}")
    found: dict[str, list[ast.Module]] = {}
    for directory in sorted(base.iterdir()):
        if not directory.is_dir() or directory.name == "__pycache__":
            continue
        modules = [
            ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
            for module in sorted(directory.glob("*.py"))
            if module.name != "__init__.py" and module.is_file()
        ]
        if modules:
            found[directory.name] = modules
    if not found:
        fail("no adapter implementation modules found")
    return found


def delivery_allow_list() -> list[str]:
    """The literal set `format_platform_envelope` accepts, read from the AST."""
    source = ROOT / "runtime_hooks" / "core" / "memory_delivery.py"
    if not source.is_file():
        fail(f"memory delivery module missing: {source}")
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "format_platform_envelope":
            for statement in node.body:
                if not isinstance(statement, ast.If) or not isinstance(statement.test, ast.Compare):
                    continue
                check = statement.test
                if (
                    isinstance(check.left, ast.Name)
                    and check.left.id == "platform"
                    and len(check.ops) == 1
                    and isinstance(check.ops[0], ast.NotIn)
                    and isinstance(check.comparators[0], ast.Set)
                ):
                    values = ast.literal_eval(check.comparators[0])
                    if values and all(isinstance(value, str) for value in values):
                        return sorted(values)
    fail("no literal platform membership guard found in format_platform_envelope")
    return []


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
    sources = adapter_sources()
    adapters = {
        name: sorted({
            node.value
            for module in modules
            for node in ast.walk(module)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in EVENT_NAMES
        })
        for name, modules in sources.items()
    }
    allow = delivery_allow_list()
    wired = [
        name
        for name, modules in sources.items()
        if any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "build_memory_delivery"
            for module in modules
            for node in ast.walk(module)
        )
    ]
    if not wired:
        fail("no direct build_memory_delivery call sites found in adapter implementation modules")
    closeout = closeout_registry()
    registry = model_registry()
    registry_ids = sorted({i for row in registry for i in normalize(row)})

    print("CAP0 platform identity inventory")
    print(f"framework root: {ROOT}")
    print()
    print("[1] adapter implementation directories, with selected hook-name literals")
    for name, events in adapters.items():
        print(f"    {name:14s} {', '.join(events) if events else '(no matching hook-name literals)'}")
    print()
    print("[2] memory delivery allow-list (format_platform_envelope)")
    print(f"    {', '.join(allow)}")
    print()
    print("[3] adapters with direct build_memory_delivery call sites")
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
        "adapter_dir": set(adapters),
        "delivery_allow": set(allow),
        "delivery_dir": set(wired),
        "closeout_id": set(closeout),
        "model_id": set(registry_ids),
    }
    union = sorted(set().union(*sets.values()))
    print("[6] membership of each identifier across the surfaces")
    header = "identifier".ljust(18) + "".join(k.ljust(16) for k in sets)
    print(f"    {header}")
    for identifier in union:
        row = identifier.ljust(18) + "".join(
            ("yes" if identifier in members else "-").ljust(16) for members in sets.values()
        )
        print(f"    {row}")
    print()
    everywhere = sorted(set.intersection(*sets.values()))
    print(f"[7] present on every surface: {', '.join(everywhere) if everywhere else '(none)'}")
    print(f"    identifiers in the union under this normalization: {len(union)}")
    print(f"    identifiers on all five surfaces: {len(everywhere)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
