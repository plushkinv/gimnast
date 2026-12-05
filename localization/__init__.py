"""File-backed stock translations; installed Telegram presentation lives in SQLite."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

SUPPORTED_LANGUAGES = ("ru", "en")
DEFAULT_LANGUAGE = "ru"
CATALOG_ROOT = Path(__file__).resolve().parent.parent / "locales"
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$")


def normalize_locale(value: object, *, default: str | None = None) -> str | None:
    """Normalize the existing compact BCP-47 contract without consulting storage."""
    raw = str(value or "").strip().replace("_", "-")
    if not raw or len(raw) > 32 or not _LOCALE_RE.fullmatch(raw):
        return default
    parts = raw.split("-")
    return "-".join([parts[0].casefold()] + [
        part.upper() if len(part) in {2, 3} else part.casefold() for part in parts[1:]
    ])


def locale_candidates(*values: object) -> tuple[str, ...]:
    """Keep exact/base language order without assigning Russian special priority."""
    result: list[str] = []
    for value in values:
        locale = normalize_locale(value)
        if locale:
            for candidate in (locale, locale.split("-", 1)[0]):
                if candidate not in result:
                    result.append(candidate)
    return tuple(result)


@lru_cache(maxsize=32)
def catalog(language: str, namespace: str = "core") -> dict[str, str]:
    if language not in SUPPORTED_LANGUAGES or not re.fullmatch(r"[a-z_]+", namespace):
        raise ValueError("unsupported stock catalog")
    data = json.loads((CATALOG_ROOT / language / (namespace + ".json")).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in data.items()):
        raise ValueError("catalog must contain string keys and values")
    return data


def text(key: str, language: str, *, namespace: str = "core") -> str:
    """Read a stock phrase, never an installation's saved Telegram override."""
    order = dict.fromkeys((*locale_candidates(language), *sorted(SUPPORTED_LANGUAGES)))
    for candidate in order:
        if candidate in SUPPORTED_LANGUAGES:
            values = catalog(candidate, namespace)
            if key in values:
                return values[key]
    raise KeyError(f"unknown translation key: {namespace}.{key}")
