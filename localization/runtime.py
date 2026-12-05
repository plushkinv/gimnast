"""DB-backed small phrases for existing service/UI boundaries, without cached content."""
from __future__ import annotations
import re
from html import unescape
from localization import text, DEFAULT_LANGUAGE


def ui_text(key: str, *, locale: str | None = None, **values) -> str:
    from database.requests import get_stored_ui_phrase
    stored = get_stored_ui_phrase(key.replace('.', '_'), locale=locale)
    # Pre-initialization validation has no installed UI to customize.
    template = text(key, locale or DEFAULT_LANGUAGE) if stored is None else unescape(stored)
    return re.sub(r'\{(p\d+)\}', lambda match: str(values[match[1]]) if match[1] in values else match[0], template)
