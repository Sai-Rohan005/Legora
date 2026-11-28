"""Resolve parser reference formats and write edges only after all target nodes exist."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any


def reference_target(reference: Any, kind: str) -> str | None:
    """Support section dictionaries, Constitution Reference objects and legacy attributes."""
    get = reference.get if isinstance(reference, Mapping) else lambda key, default=None: getattr(reference, key, default)
    reference_type = str(get("reference_type", kind)).upper()
    if reference_type != kind.upper():
        return None
    value = get("target_" + kind) or get(kind + "_no") or get("reference_value")
    value = str(value).upper() if value is not None else ""
    return value if re.fullmatch(r"\d+[A-Z]{0,3}", value) else None


def sections(document: Any) -> list[Any]:
    """Traverse flat or part-nested section documents without parsing their text again."""
    chapters = getattr(document, "chapters", None)
    if not chapters:
        chapters = [chapter for part in getattr(document, "parts", []) for chapter in part.chapters]
    return [section for chapter in chapters for section in chapter.sections]


def articles(document: Any) -> list[Any]:
    """Traverse Constitution articles directly under parts and under chapters."""
    return [article for part in document.parts for article in [
        *getattr(part, "articles", []),
        *(article for chapter in getattr(part, "chapters", []) for article in chapter.articles),
    ]]
