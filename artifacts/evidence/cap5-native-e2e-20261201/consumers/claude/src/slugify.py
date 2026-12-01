"""Minimal real task surface for the CAP5 native closed-loop validation."""

import re


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug
