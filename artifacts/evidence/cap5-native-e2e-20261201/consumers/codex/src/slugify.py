"""Minimal real task surface for the CAP5 native closed-loop validation."""

import re


def slugify(title: str) -> str:
    title = re.sub(r"[^\w\s-]", "", title.lower())
    return re.sub(r"[\s-]+", "-", title).strip("-")
