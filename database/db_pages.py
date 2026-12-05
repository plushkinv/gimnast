"""Persistence for page identity, localized variants, and administrator overrides.

``pages`` stores shared identity and flow/access metadata. All content and
administrator overrides live exclusively in ``page_variants``.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Optional

from .connection import get_db
from .db_locale import get_installation_locale
from localization import locale_candidates, normalize_locale
from .db_page_flow import normalize_registry_names
from .page_access import normalize_access_policy, serialize_access_policy


logger = logging.getLogger(__name__)

DEFAULT_PAGE_LOCALE = "ru"
DEFAULT_PAGE_VARIANT = "default"
PAGE_MEDIA_TYPES = frozenset({"photo", "video", "animation", "document"})
PAGE_CUSTOM_FIELDS = frozenset(
    {"text_custom", "image_custom", "media_type_custom", "buttons_custom", "access_policy"}
)
_LOCALE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$")
_VARIANT_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_UNSET = object()


def _normalize_locale(locale: object) -> str:
    normalized = normalize_locale(locale)
    if normalized is None:
        raise ValueError("invalid page locale")
    return normalized


def _normalize_variant_key(variant_key: object) -> str:
    normalized = str(variant_key or DEFAULT_PAGE_VARIANT).strip().casefold()
    if not _VARIANT_RE.fullmatch(normalized):
        raise ValueError("invalid page variant key")
    return normalized


def _normalize_media_type(value: Any, *, field: str) -> str | None:
    if value is not None and value not in PAGE_MEDIA_TYPES:
        allowed = ", ".join(sorted(PAGE_MEDIA_TYPES))
        raise ValueError(f"{field} must be one of {allowed}, or null")
    return value


def get_page_keys() -> frozenset[str]:
    """Return every stored page identity for startup integrity validation."""
    with get_db() as conn:
        rows = conn.execute("SELECT page_key FROM pages").fetchall()
    return frozenset(str(row["page_key"]) for row in rows)


def get_page(page_key: str) -> Optional[Dict[str, Any]]:
    """Return page identity and shared flow/access metadata without content."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM pages WHERE page_key = ?", (str(page_key),)
        ).fetchone()
    return dict(row) if row else None


def get_page_variant(
    page_key: str,
    *,
    locale: str | None = None,
    variant_key: str = DEFAULT_PAGE_VARIANT,
    include_disabled: bool = False,
) -> Optional[Dict[str, Any]]:
    """Inspect an explicit variant, or resolve the current installation's variant."""
    normalized_variant = _normalize_variant_key(variant_key)
    with get_db() as conn:
        if locale is None:
            return _resolve_variant(conn, page_key, (), normalized_variant) or (
                _resolve_variant(conn, page_key, (), normalized_variant, True) if include_disabled else None)
        normalized_locale = _normalize_locale(locale)
        row = conn.execute(
            """
            SELECT variant.*, page.guard_names, page.hook_names, page.access_policy
            FROM page_variants AS variant
            JOIN pages AS page ON page.page_key = variant.page_key
            WHERE variant.page_key = ? AND variant.locale = ?
              AND variant.variant_key = ? AND (variant.is_enabled = 1 OR ?)
            """,
            (str(page_key), normalized_locale, normalized_variant, include_disabled),
        ).fetchone()
    return dict(row) if row else None


def resolve_page_variant(
    page_key: str,
    *,
    locales: tuple[str, ...] | list[str],
    variant_key: str = DEFAULT_PAGE_VARIANT,
) -> Optional[Dict[str, Any]]:
    """Resolve requested/base, installation/base, then stored locales by creation."""
    normalized_variant = _normalize_variant_key(variant_key)
    with get_db() as conn:
        return _resolve_variant(conn, page_key, locales, normalized_variant)


def get_admin_navigation_buttons(locale: str) -> list[dict[str, Any]]:
    """Read the fixed menu from its localized stock variant and repair altered defaults."""
    from .stock_pages import get_stock_pages

    key = "admin_navigation_footer"
    variant = resolve_page_variant(key, locales=(locale,))
    language = variant["locale"] if variant else get_installation_locale()
    stock = next(page for page in get_stock_pages(language) if page["page_key"] == key)
    expected = json.dumps(stock["buttons"], ensure_ascii=False)
    if variant is None or variant["buttons_default"] != expected:
        upsert_page_defaults(key, stock["text"], None, expected, locale=language)
        variant = get_page_variant(key, locale=language, include_disabled=True)
    return json.loads(variant["buttons_default"])


def get_stored_ui_phrase(page_key: str, *, locale: str | None = None) -> str | None:
    """Read a small UI phrase; only an uninitialized database returns ``None``."""
    from .db_installation_inspection import installation_inspection_database
    with installation_inspection_database(), get_db() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='page_variants'").fetchone():
            return None
        row = _resolve_variant(conn, page_key, (locale,) if locale else (), DEFAULT_PAGE_VARIANT)
        if row is None:
            raise KeyError('Stored UI phrase unavailable: ' + page_key)
        return row['text_custom'] if row['text_custom'] is not None else row['text_default']


def _resolve_variant(conn, page_key, locales, variant_key, include_disabled=False):
    ordered = list(locale_candidates(*locales, get_installation_locale(conn)))
    rows = conn.execute(
        "SELECT locale FROM page_variants WHERE page_key = ? "
        "AND (is_enabled = 1 OR ?) GROUP BY locale ORDER BY MIN(id)",
        (str(page_key), include_disabled),
    ).fetchall()
    ordered.extend(row[0] for row in rows if row[0] not in ordered)
    variant_candidates = [variant_key]
    if variant_key != DEFAULT_PAGE_VARIANT:
        variant_candidates.append(DEFAULT_PAGE_VARIANT)
    for candidate_locale in ordered:
        for candidate_variant in variant_candidates:
            row = conn.execute(
                """
                SELECT variant.*, page.guard_names, page.hook_names, page.access_policy
                FROM page_variants AS variant
                JOIN pages AS page ON page.page_key = variant.page_key
                WHERE variant.page_key = ? AND variant.locale = ?
                  AND variant.variant_key = ? AND (variant.is_enabled = 1 OR ?)
                """,
                (str(page_key), candidate_locale, candidate_variant, include_disabled),
            ).fetchone()
            if row:
                return dict(row)
    return None


def list_page_variants(page_key: str) -> list[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT variant.*, page.access_policy
            FROM page_variants AS variant JOIN pages AS page ON page.page_key = variant.page_key
            WHERE variant.page_key = ?
            ORDER BY variant.id
            """,
            (str(page_key),),
        ).fetchall()
    return [dict(row) for row in rows]


def normalize_page_custom_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """Validate a variant override patch and convert JSON values for storage."""
    if not isinstance(patch, dict) or not patch:
        raise ValueError("page patch must be a non-empty object")
    unknown = sorted(set(patch) - PAGE_CUSTOM_FIELDS)
    if unknown:
        raise ValueError(f"page patch contains protected or unknown fields: {unknown}")

    normalized: dict[str, Any] = {}
    for field, value in patch.items():
        if field in {"text_custom", "image_custom"}:
            if value is not None and not isinstance(value, str):
                raise TypeError(f"{field} must be a string or null")
            normalized[field] = value
        elif field == "media_type_custom":
            normalized[field] = _normalize_media_type(value, field=field)
        elif field == "access_policy":
            normalized[field] = serialize_access_policy(value)
        else:
            if value is not None and not isinstance(value, list):
                raise TypeError("buttons_custom must be an array or null")
            if isinstance(value, list) and any(not isinstance(item, dict) for item in value):
                raise TypeError("buttons_custom items must be objects")
            if isinstance(value, list):
                value = [
                    {**item, "access_policy": normalize_access_policy(item["access_policy"])}
                    if "access_policy" in item else dict(item)
                    for item in value
                ]
            normalized[field] = (
                None
                if value is None
                else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            )
    return normalized


def _ensure_variant(conn, page_key: str, locale: str, variant_key: str) -> None:
    page = conn.execute(
        "SELECT page_key FROM pages WHERE page_key = ?", (page_key,)
    ).fetchone()
    if page is None:
        raise KeyError(f"unknown page_key: {page_key}")
    defaults = _resolve_variant(conn, page_key, (locale,), variant_key, True)
    if defaults is None:
        defaults = conn.execute('SELECT * FROM page_variants WHERE page_key = ? ORDER BY id LIMIT 1', (page_key,)).fetchone()
    if defaults is None:
        raise RuntimeError("Page has no stored content variant")
    conn.execute(
        """
        INSERT OR IGNORE INTO page_variants(
            page_key, locale, variant_key,
            text_default, image_default, media_type_default, buttons_default
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            page_key,
            locale,
            variant_key,
            defaults["text_default"],
            defaults["image_default"],
            defaults["media_type_default"],
            defaults["buttons_default"],
        ),
    )


def apply_page_custom_patch(
    page_key: str,
    patch: dict[str, Any],
    *,
    locale: str | None = None,
    variant_key: str = DEFAULT_PAGE_VARIANT,
    expected_text: object = _UNSET,
) -> bool:
    """Atomically update a variant and shared page access metadata."""
    if page_key == "admin_navigation_footer":
        raise ValueError("the administrator navigation footer is fixed")
    normalized = normalize_page_custom_patch(patch)
    normalized_variant = _normalize_variant_key(variant_key)
    page_key = str(page_key)

    with get_db() as conn:
        if expected_text is not _UNSET:
            conn.execute('BEGIN IMMEDIATE')
        selected = (_resolve_variant(conn, page_key, (), normalized_variant) or
                    _resolve_variant(conn, page_key, (), normalized_variant, True)) if locale is None else None
        normalized_locale = _normalize_locale(locale) if locale is not None else (
            selected['locale'] if selected else get_installation_locale(conn)
        )
        if selected:
            normalized_variant = selected['variant_key']
        _ensure_variant(conn, page_key, normalized_locale, normalized_variant)
        if expected_text is not _UNSET:
            row = conn.execute("SELECT COALESCE(text_custom,text_default,'') FROM page_variants "
                               "WHERE page_key=? AND locale=? AND variant_key=?",
                               (page_key, normalized_locale, normalized_variant)).fetchone()
            if row is None or row[0] != expected_text:
                raise ValueError('page text revision conflict')
        variant_patch = {key: value for key, value in normalized.items() if key != "access_policy"}
        if variant_patch:
            assignments = [f"{field} = ?" for field in variant_patch]
            values = list(variant_patch.values())
            conn.execute(
                f"UPDATE page_variants SET {', '.join(assignments)}, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE page_key = ? AND locale = ? AND variant_key = ?",
                (*values, page_key, normalized_locale, normalized_variant),
            )
        if "access_policy" in normalized:
            conn.execute(
                "UPDATE pages SET access_policy = ?, updated_at = CURRENT_TIMESTAMP WHERE page_key = ?",
                (normalized["access_policy"], page_key),
            )
    logger.info(
        "Page variant override applied: page=%s locale=%s variant=%s",
        page_key,
        normalized_locale,
        normalized_variant,
    )
    return True


def update_page_flow(
    page_key: str,
    guard_names: list[str] | tuple[str, ...] | str | None = None,
    hook_names: list[str] | tuple[str, ...] | str | None = None,
    *,
    access_policy: object = _UNSET,
) -> None:
    """Update page-level guards/hooks, which are shared by all variants."""
    if page_key == "admin_navigation_footer":
        raise ValueError("the administrator navigation footer is fixed")
    updates: list[str] = []
    params: list[Any] = []
    if guard_names is not None:
        updates.append("guard_names = ?")
        params.append(normalize_registry_names(guard_names))
    if hook_names is not None:
        updates.append("hook_names = ?")
        params.append(normalize_registry_names(hook_names))
    if access_policy is not _UNSET:
        updates.append("access_policy = ?")
        params.append(serialize_access_policy(access_policy))
    if not updates:
        return
    params.append(str(page_key))
    with get_db() as conn:
        conn.execute(
            f"UPDATE pages SET {', '.join(updates)}, "
            "updated_at = CURRENT_TIMESTAMP WHERE page_key = ?",
            params,
        )


def create_custom_page(
    page_key: str,
    *,
    text: str = "",
    image: str | None = None,
    media_type: str | None = None,
    buttons: list[dict[str, Any]] | None = None,
    access_policy: object = _UNSET,
    locale: str | None = None,
    variant_key: str = DEFAULT_PAGE_VARIANT,
) -> None:
    """Create one new custom identity and its content atomically; never overwrite."""
    if not isinstance(page_key, str) or not re.fullmatch(r"custom_[a-z0-9_]+", page_key):
        raise ValueError("custom page key must start with custom_ and use lowercase identifiers")
    if not isinstance(text, str):
        raise TypeError("page text must be a string")
    normalized = normalize_page_custom_patch({
        "text_custom": text, "image_custom": image,
        "media_type_custom": media_type, "buttons_custom": [] if buttons is None else buttons,
        "access_policy": {} if access_policy is _UNSET else access_policy,
    })
    normalized_variant = _normalize_variant_key(variant_key)
    with get_db() as conn:
        normalized_locale = _normalize_locale(locale) if locale is not None else get_installation_locale(conn)
        conn.execute(
            "INSERT INTO pages(page_key, access_policy) VALUES (?, ?)",
            (page_key, normalized['access_policy']),
        )
        conn.execute(
            "INSERT INTO page_variants(page_key, locale, variant_key, text_default, "
            "image_default, media_type_default, buttons_default) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (page_key, normalized_locale, normalized_variant, text, image,
             media_type or ('photo' if image else None), normalized['buttons_custom']),
        )


def upsert_page_defaults(
    page_key: str,
    text: str,
    image: Optional[str],
    buttons: str,
    media_type: Optional[str] = None,
    *,
    locale: str | None = None,
    variant_key: str = DEFAULT_PAGE_VARIANT,
) -> None:
    """Insert or refresh developer defaults without touching administrator overrides."""
    normalized_variant = _normalize_variant_key(variant_key)
    normalized_media_type = _normalize_media_type(
        media_type, field="media_type_default"
    )
    if image and normalized_media_type is None:
        normalized_media_type = "photo"
    with get_db() as conn:
        normalized_locale = _normalize_locale(locale) if locale is not None else get_installation_locale(conn)
        conn.execute(
            """
            INSERT OR IGNORE INTO pages(page_key) VALUES (?)
            """,
            (page_key,),
        )
        conn.execute(
            """
            INSERT INTO page_variants(
                page_key, locale, variant_key, text_default, image_default,
                media_type_default, buttons_default
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(page_key, locale, variant_key) DO UPDATE SET
                text_default = excluded.text_default,
                image_default = excluded.image_default,
                media_type_default = excluded.media_type_default,
                buttons_default = excluded.buttons_default,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                page_key,
                normalized_locale,
                normalized_variant,
                text,
                image,
                normalized_media_type,
                buttons,
            ),
        )


__all__ = [
    "DEFAULT_PAGE_LOCALE",
    "DEFAULT_PAGE_VARIANT",
    "PAGE_CUSTOM_FIELDS",
    "PAGE_MEDIA_TYPES",
    "apply_page_custom_patch",
    "create_custom_page",
    "get_admin_navigation_buttons",
    "get_page",
    "get_page_keys",
    "get_page_variant",
    "get_stored_ui_phrase",
    "list_page_variants",
    "normalize_page_custom_patch",
    "resolve_page_variant",
    "update_page_flow",
    "upsert_page_defaults",
]
