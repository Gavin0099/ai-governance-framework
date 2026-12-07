#!/usr/bin/env python3
"""
Promote reviewed candidate memory into durable project memory.
"""

from __future__ import annotations

import argparse
import json
import sys
import re
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory_pipeline.memory_layout import resolve_memory_file


def _ensure_memory_files(memory_root: Path) -> tuple[Path, Path]:
    memory_root.mkdir(parents=True, exist_ok=True)
    active_task = resolve_memory_file(memory_root, "active_task")
    knowledge_base = resolve_memory_file(memory_root, "knowledge_base")
    review_log = resolve_memory_file(memory_root, "review_log")
    archive_dir = memory_root / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    if not active_task.exists():
        active_task.write_text("# Active Task\n\n## Progress\n\n", encoding="utf-8")
    if not knowledge_base.exists():
        knowledge_base.write_text("# Knowledge Base\n\n", encoding="utf-8")
    if not review_log.exists():
        review_log.write_text("# Review Log\n\n", encoding="utf-8")
    return active_task, knowledge_base, review_log, archive_dir / "promotion_manifest.json"


def promote_candidate(
    memory_root: Path,
    candidate_file: Path,
    approved_by: str,
    title: str | None = None,
    project_root: Path | None = None,
) -> dict:
    from governance_tools.memory_record import _ensure_memory_write_path

    boundary = (project_root if project_root is not None else Path.cwd()).absolute()
    targets = [memory_root / name for name in (
        "01_active_task.md", "03_knowledge_base.md", "03_decisions.md",
        "04_review_log.md", "04_validation_log.md", "archive/promotion_manifest.json",
    )] + [candidate_file]
    for target in targets:
        target = target.absolute()
        if not target.is_relative_to(boundary) or not target.resolve().is_relative_to(boundary.resolve()):
            raise ValueError(f"CROSS_WORKTREE_MEMORY_WRITE_BLOCKED: memory write path is outside the project root: {target}")
        _ensure_memory_write_path(boundary, target)
    payload = json.loads(candidate_file.read_text(encoding="utf-8"))
    active_task, knowledge_base, review_log, manifest_path = _ensure_memory_files(memory_root)

    heading = title or payload["task"]
    entry = (
        f"## {heading}\n"
        f"- Captured: {payload['captured_at']}\n"
        f"- Approved by: {approved_by}\n"
        f"- Risk: {payload['risk']}\n"
        f"- Oversight: {payload['oversight']}\n"
        f"- Summary: {payload['summary']}\n\n"
    )

    kb_text = knowledge_base.read_text(encoding="utf-8") if knowledge_base.exists() else ""
    heading_pattern = re.compile(rf"^## {re.escape(heading)}$", re.MULTILINE)
    if not heading_pattern.search(kb_text):
        # Without a trailing newline the new heading would join the last line of the file.
        separator = "\n\n" if kb_text and not kb_text.endswith("\n") else ""
        with knowledge_base.open("a", encoding="utf-8") as fh:
            fh.write(separator + entry)

    at_text = active_task.read_text(encoding="utf-8") if active_task.exists() else ""
    if f"- [x] Promoted memory: {heading}" not in at_text:
        with active_task.open("a", encoding="utf-8") as fh:
            fh.write(f"- [x] Promoted memory: {heading}\n")

    with review_log.open("a", encoding="utf-8") as fh:
        fh.write(
            f"## Promotion: {heading}\n"
            f"- Approved by: {approved_by}\n"
            f"- Candidate: {candidate_file}\n"
            f"- Risk: {payload['risk']}\n"
            f"- Oversight: {payload['oversight']}\n\n"
        )

    manifest = {"promotions": []}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    manifest["promotions"].append(
        {
            "promoted_at": datetime.now(timezone.utc).isoformat(),
            "candidate_file": str(candidate_file),
            "approved_by": approved_by,
            "title": heading,
        }
    )
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    payload["status"] = "promoted"
    candidate_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "active_task": str(active_task),
        "knowledge_base": str(knowledge_base),
        "review_log": str(review_log),
        "manifest_path": str(manifest_path),
        "title": heading,
        "status": "promoted",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Promote candidate memory into durable memory.")
    parser.add_argument("--memory-root", default="memory")
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--candidate-file", required=True)
    parser.add_argument("--approved-by", required=True)
    parser.add_argument("--title")
    args = parser.parse_args()

    result = promote_candidate(
        memory_root=Path(args.memory_root),
        project_root=args.project_root,
        candidate_file=Path(args.candidate_file),
        approved_by=args.approved_by,
        title=args.title,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
