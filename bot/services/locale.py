"""Account and resource locale preferences with transport-neutral fallback policy."""

from __future__ import annotations

from dataclasses import dataclass, replace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from database.requests import get_locale_resolution_inputs, get_setting
from localization import normalize_locale, locale_candidates
from bot.application.context import ExecutionContext


DEFAULT_LOCALE = "ru"
DEFAULT_TIMEZONE = "UTC"
DEFAULT_LOCALE_SETTING = "default_locale"
DEFAULT_TIMEZONE_SETTING = "default_timezone"


@dataclass(frozen=True)
class ResolvedLocaleContext:
    locale: str
    timezone: str
    locale_source: str
    timezone_source: str


def normalize_iana_timezone(
    value: object,
    *,
    default: str | None = None,
) -> str | None:
    """Return a valid IANA timezone name (including the canonical ``UTC`` alias)."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 64:
        return default
    try:
        ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError):
        return default
    return raw


def installation_locale() -> str:
    return normalize_locale(
        get_setting(DEFAULT_LOCALE_SETTING, DEFAULT_LOCALE),
        default=DEFAULT_LOCALE,
    ) or DEFAULT_LOCALE


def installation_timezone() -> str:
    return normalize_iana_timezone(
        get_setting(DEFAULT_TIMEZONE_SETTING, DEFAULT_TIMEZONE),
        default=DEFAULT_TIMEZONE,
    ) or DEFAULT_TIMEZONE


def locale_fallback_chain(
    requested_locale: object,
    *,
    fallback_locale: object | None = None,
) -> tuple[str, ...]:
    """Build requested/base -> installation/base; storage supplies remaining locales."""
    return locale_candidates(
        requested_locale, installation_locale() if fallback_locale is None else fallback_locale,
    )


def resolve_locale_context(
    *,
    actor_id: int | None,
    resource_id: int | None = None,
    source_locale: object | None = None,
    source_locale_source: str = "interface",
) -> ResolvedLocaleContext:
    """Resolve resource/account preferences before adapter, installation, and stock defaults."""
    inputs = get_locale_resolution_inputs(
        actor_id=actor_id,
        resource_id=resource_id,
    )
    locale_candidates = (
        (inputs.get("resource_locale"), "resource"),
        (inputs.get("user_locale"), "user"),
        (source_locale, source_locale_source),
        (installation_locale(), "installation"),
        (DEFAULT_LOCALE, "stock"),
    )
    timezone_candidates = (
        (inputs.get("resource_timezone"), "resource"),
        (inputs.get("user_timezone"), "user"),
        (installation_timezone(), "installation"),
        (DEFAULT_TIMEZONE, "stock"),
    )
    locale, locale_source = next(
        (normalized, source)
        for value, source in locale_candidates
        if (normalized := normalize_locale(value)) is not None
    )
    timezone, timezone_source = next(
        (normalized, source)
        for value, source in timezone_candidates
        if (normalized := normalize_iana_timezone(value)) is not None
    )
    return ResolvedLocaleContext(locale, timezone, locale_source, timezone_source)


def recipient_execution_context(execution: ExecutionContext, recipient_id: int) -> ExecutionContext:
    """Retarget trusted continuations without borrowing another account's scope."""
    if execution.actor_id == recipient_id:
        return execution
    preferences = resolve_locale_context(actor_id=recipient_id)
    return replace(
        execution, actor_id=recipient_id, locale=preferences.locale,
        timezone=preferences.timezone, resource_id=None, source_metadata={},
    )


def set_installation_locale(locale: object) -> str:
    from database.requests import set_setting

    normalized = normalize_locale(locale)
    if normalized is None:
        raise ValueError("invalid installation locale")
    set_setting(DEFAULT_LOCALE_SETTING, normalized)
    return normalized


def set_installation_timezone(timezone: object) -> str:
    from database.requests import set_setting

    normalized = normalize_iana_timezone(timezone)
    if normalized is None:
        raise ValueError("invalid installation timezone")
    set_setting(DEFAULT_TIMEZONE_SETTING, normalized)
    return normalized


def set_user_locale_preferences(
    actor_id: int,
    *,
    locale: object | None,
    timezone: object | None,
) -> tuple[str | None, str | None]:
    from database.requests import set_user_locale_preferences as persist

    normalized_locale = normalize_locale(locale) if locale is not None else None
    normalized_timezone = (
        normalize_iana_timezone(timezone) if timezone is not None else None
    )
    if locale is not None and normalized_locale is None:
        raise ValueError("invalid user locale")
    if timezone is not None and normalized_timezone is None:
        raise ValueError("invalid user timezone")
    if not persist(
        int(actor_id),
        locale=normalized_locale,
        timezone=normalized_timezone,
    ):
        raise KeyError("unknown user")
    return normalized_locale, normalized_timezone


def set_resource_locale_preferences(
    resource_id: int,
    *,
    locale: object | None,
    timezone: object | None,
) -> tuple[str | None, str | None]:
    from database.requests import set_managed_resource_locale_preferences

    normalized_locale = normalize_locale(locale) if locale is not None else None
    normalized_timezone = (
        normalize_iana_timezone(timezone) if timezone is not None else None
    )
    if locale is not None and normalized_locale is None:
        raise ValueError("invalid resource locale")
    if timezone is not None and normalized_timezone is None:
        raise ValueError("invalid resource timezone")
    if not set_managed_resource_locale_preferences(
        int(resource_id),
        locale=normalized_locale,
        timezone=normalized_timezone,
    ):
        raise KeyError("unknown managed Telegram resource")
    return normalized_locale, normalized_timezone


__all__ = [
    "DEFAULT_LOCALE",
    "DEFAULT_LOCALE_SETTING",
    "DEFAULT_TIMEZONE",
    "DEFAULT_TIMEZONE_SETTING",
    "ResolvedLocaleContext",
    "installation_locale",
    "installation_timezone",
    "locale_fallback_chain",
    "normalize_iana_timezone",
    "normalize_locale",
    "resolve_locale_context",
    "recipient_execution_context",
    "set_installation_locale",
    "set_installation_timezone",
    "set_resource_locale_preferences",
    "set_user_locale_preferences",
]
