"""Validated catalog definitions, listings, archive policy, and snapshots."""

from __future__ import annotations
from localization import text as stock_text
from bot.services.locale import installation_locale

import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any, Mapping

from bot.services.form_definitions import (
    decode_localized_text,
    normalize_localized_text,
    resolve_localized_text,
)
from bot.services.access import normalize_offer_access_config
from bot.application.context import ExecutionContext
from bot.services.authorization import require_permission
from bot.utils.numbers import normalize_integer
from database.requests import (
    catalog_summary_record,
    create_offer_record,
    create_product_group_record,
    create_product_record,
    create_product_with_offer_records,
    get_available_offer_record,
    get_form_revision,
    get_offer_by_key_record,
    get_offer_record,
    get_product_by_key_record,
    get_product_group_by_key_record,
    get_product_group_record,
    get_product_record,
    get_setting,
    get_workflow_revision,
    list_available_offer_records,
    list_available_product_group_records,
    list_available_product_records,
    list_offer_records,
    list_product_group_records,
    list_product_records,
    set_offer_archived_record,
    set_product_archived_record,
    set_product_group_archived_record,
    set_setting,
    update_offer_record,
    update_product_group_record,
    update_product_record,
)
from bot.services.money import (
    format_minor,
    normalize_currency as normalize_money_currency,
    parse_money,
    validate_minor,
)


CATALOG_MEDIA_TYPES = frozenset({"photo", "video", "animation", "document"})
CATALOG_SNAPSHOT_VERSION = 1
MAX_CATALOG_METADATA_BYTES = 16 * 1024
MAX_CATALOG_PAGE_SIZE = 50

_CATALOG_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_GROUP_SPEC_FIELDS = frozenset(
    {
        "group_key",
        "name",
        "description",
        "media_file_id",
        "media_type",
        "sort_order",
        "visible",
        "active",
    }
)
_PRODUCT_SPEC_FIELDS = frozenset(
    {
        "group_id",
        "product_key",
        "name",
        "short_description",
        "full_description",
        "media_file_id",
        "media_type",
        "sort_order",
        "visible",
        "active",
        "metadata",
    }
)
_OFFER_SPEC_FIELDS = frozenset(
    {
        "product_id",
        "offer_key",
        "name",
        "description",
        "price_minor",
        "currency",
        "purchase_limit",
        "quantity_mode",
        "pre_payment_form_revision_id",
        "fulfillment_workflow_revision_id",
        "access_config",
        "sort_order",
        "visible",
        "active",
    }
)


def normalize_catalog_key(value: object, *, field: str = "catalog key") -> str:
    normalized = str(value or "").strip().casefold()
    if not _CATALOG_KEY_RE.fullmatch(normalized):
        raise ValueError(f"invalid {field}")
    return normalized


def generated_catalog_key(prefix: str) -> str:
    normalized_prefix = normalize_catalog_key(prefix, field="catalog key prefix")
    return f"{normalized_prefix}_{uuid.uuid4().hex[:12]}"


def _reject_unknown_fields(
    spec: Mapping[str, Any], allowed: frozenset[str], *, entity: str
) -> None:
    unknown = sorted(set(spec) - allowed)
    if unknown:
        raise ValueError(f"unsupported {entity} fields: {unknown}")


def _strict_bool(value: object, *, field: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise TypeError(f"{field} must be bool")
    return value


def _bounded_int(
    value: object,
    *,
    field: str,
    minimum: int,
    maximum: int,
    nullable: bool = False,
) -> int | None:
    if nullable and (value is None or value == ""):
        return None
    normalized = normalize_integer(value, field=field)
    if normalized < minimum or normalized > maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}")
    return normalized


def _positive_reference(value: object, *, field: str) -> int | None:
    return _bounded_int(
        value,
        field=field,
        minimum=1,
        maximum=9_223_372_036_854_775_807,
        nullable=True,
    )


def _localized(
    value: object,
    *,
    field: str,
    max_length: int,
    required: bool = False,
) -> str:
    return normalize_localized_text(
        value,
        field=field,
        max_length=max_length,
        required=required,
    )


def _json_value(value: object, *, field: str) -> tuple[str, Any]:
    source = {} if value is None else value
    if not isinstance(source, Mapping):
        raise TypeError(f"{field} must be an object")

    items_seen = 0

    def normalize(item: Any, depth: int) -> Any:
        nonlocal items_seen
        if depth > 8:
            raise ValueError(f"{field} exceeds the nesting limit")
        if item is None or isinstance(item, (str, int, float, bool)):
            if isinstance(item, str) and len(item) > 4096:
                raise ValueError(f"{field} contains an oversized string")
            if isinstance(item, float) and (item != item or item in {float("inf"), -float("inf")}):
                raise ValueError(f"{field} contains a non-finite number")
            return item
        if isinstance(item, Mapping):
            normalized: dict[str, Any] = {}
            for raw_key, raw_value in item.items():
                items_seen += 1
                if items_seen > 512:
                    raise ValueError(f"{field} contains too many values")
                if not isinstance(raw_key, str) or not raw_key or len(raw_key) > 128:
                    raise ValueError(f"{field} contains an invalid key")
                normalized[raw_key] = normalize(raw_value, depth + 1)
            return normalized
        if isinstance(item, (list, tuple)):
            if len(item) > 256:
                raise ValueError(f"{field} contains an oversized array")
            return [normalize(child, depth + 1) for child in item]
        raise TypeError(f"{field} must contain JSON-compatible values")

    normalized_value = normalize(source, 0)
    encoded = json.dumps(
        normalized_value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if len(encoded.encode("utf-8")) > MAX_CATALOG_METADATA_BYTES:
        raise ValueError(f"{field} exceeds {MAX_CATALOG_METADATA_BYTES} bytes")
    return encoded, normalized_value


def _media(file_id: object, media_type: object) -> tuple[str | None, str | None]:
    normalized_id = str(file_id or "").strip() or None
    normalized_type = str(media_type or "").strip().casefold() or None
    if normalized_id is not None and len(normalized_id) > 2048:
        raise ValueError("catalog media file_id is too long")
    if (normalized_id is None) != (normalized_type is None):
        raise ValueError("catalog media file_id and media_type must be set together")
    if normalized_type is not None and normalized_type not in CATALOG_MEDIA_TYPES:
        raise ValueError("unsupported catalog media type")
    return normalized_id, normalized_type


def normalize_currency(value: object | None = None) -> str:
    raw = value if value not in {None, ""} else get_setting("base_currency", "RUB")
    return normalize_money_currency(raw or "RUB")


def parse_price_minor(value: object, currency: object | None = None) -> int:
    """Convert an administrator amount to the currency's integer minor units."""
    return parse_money(
        value,
        normalize_currency(currency),
        allow_zero=True,
    )


def format_price_minor(price_minor: object, currency: object) -> str:
    minor = _bounded_int(
        price_minor,
        field="price_minor",
        minimum=0,
        maximum=9_000_000_000_000_000,
    )
    return format_minor(int(minor), normalize_currency(currency))


def _hydrate_localized(row: Mapping[str, Any], locale: object | None) -> dict[str, Any]:
    result = dict(row)
    if "offer_key" in result and "price_minor" in result:
        from database.requests import get_stock_record
        stock = get_stock_record(result["id"])
        result.update(stock_enabled=stock["enabled"], available_quantity=stock["available"])
    for source, target, fallback in (
        ("name_json", "name", result.get("group_key") or result.get("product_key") or result.get("offer_key") or ""),
        ("description_json", "description", ""),
        ("short_description_json", "short_description", ""),
        ("full_description_json", "full_description", ""),
        ("group_name_json", "group_name", result.get("group_key") or ""),
        ("product_name_json", "product_name", result.get("product_key") or ""),
    ):
        if source in result:
            result[target] = resolve_localized_text(result.get(source), locale, fallback=str(fallback))
    for source, target in (
        ("metadata_json", "metadata"),
        ("access_config_json", "access_config"),
    ):
        if source in result:
            try:
                decoded = json.loads(result.get(source) or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                decoded = {}
            result[target] = decoded if isinstance(decoded, dict) else {}
    if "price_minor" in result and "currency" in result:
        result["price"] = format_price_minor(result["price_minor"], result["currency"])
    return result


def _require_current_group(group_id: object) -> dict[str, Any]:
    normalized_id = int(_positive_reference(group_id, field="group_id"))
    group = get_product_group_record(normalized_id)
    if group is None or bool(group["is_archived"]):
        raise ValueError("product group is unavailable")
    return group


def _require_current_product(product_id: object) -> dict[str, Any]:
    normalized_id = int(_positive_reference(product_id, field="product_id"))
    product = get_product_record(normalized_id)
    if product is None or bool(product["is_archived"]):
        raise ValueError("product is unavailable")
    if bool(product["group_is_archived"]):
        raise ValueError("product group is archived")
    return product


def _revision_reference(value: object, *, kind: str) -> int | None:
    reference = _positive_reference(value, field=f"{kind}_revision_id")
    if reference is None:
        return None
    row = get_form_revision(reference) if kind == "form" else get_workflow_revision(reference)
    if row is None or str(row.get("status")) not in {"published", "superseded"}:
        raise ValueError(f"{kind} revision must be immutable and published")
    return reference


def _group_record(spec: Mapping[str, Any], *, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
    _reject_unknown_fields(spec, _GROUP_SPEC_FIELDS, entity="product group")
    source = dict(spec)
    base = dict(current or {})
    file_id, media_type = _media(
        source.get("media_file_id", base.get("media_file_id")),
        source.get("media_type", base.get("media_type")),
    )
    if file_id and file_id.startswith('app-file:') and file_id != base.get('media_file_id'):
        raise ValueError('common files require the owned catalog media binding operation')
    return {
        "group_key": normalize_catalog_key(
            source.get("group_key", base.get("group_key")), field="group_key"
        ),
        "name_json": _localized(
            source.get("name", decode_localized_text(base.get("name_json"))),
            field="group name",
            max_length=160,
            required=True,
        ),
        "description_json": _localized(
            source.get("description", decode_localized_text(base.get("description_json"))),
            field="group description",
            max_length=4000,
        ),
        "media_file_id": file_id,
        "media_type": media_type,
        "sort_order": int(_bounded_int(source.get("sort_order", base.get("sort_order", 0)), field="sort_order", minimum=-1_000_000, maximum=1_000_000)),
        "is_visible": int(_strict_bool(source.get("visible"), field="visible", default=bool(base.get("is_visible", 1)))),
        "is_active": int(_strict_bool(source.get("active"), field="active", default=bool(base.get("is_active", 1)))),
        "is_system": int(bool(base.get("is_system", False))),
    }


def create_product_group(spec: Mapping[str, Any], *, execution: ExecutionContext) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    if not isinstance(spec, Mapping):
        raise TypeError("product group specification must be an object")
    record = _group_record(spec)
    return _hydrate_localized(create_product_group_record(record), None)


def update_product_group_definition(
    group_id: int,
    updates: Mapping[str, Any],
    *, execution: ExecutionContext,
    expected_version: int | None = None,
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    group_id = int(_positive_reference(group_id, field="group_id"))
    current = get_product_group_record(group_id)
    if current is None:
        raise KeyError("product group not found")
    if "group_key" in updates and normalize_catalog_key(updates["group_key"], field="group_key") != current["group_key"]:
        raise ValueError("product group key is immutable")
    normalized = _group_record(updates, current=current)
    normalized.pop("group_key")
    normalized.pop("is_system")
    row = update_product_group_record(
        int(group_id), normalized,
        expected_version=current["version"] if expected_version is None else expected_version,
    )
    if row is None:
        raise RuntimeError("product group changed concurrently")
    return _hydrate_localized(row, None)


def set_product_group_archived(
    group_id: int, archived: bool, *, execution: ExecutionContext, expected_version: int | None = None
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    group_id = int(_positive_reference(group_id, field="group_id"))
    current = get_product_group_record(int(group_id))
    if current is None:
        raise KeyError("product group not found")
    if archived and bool(current["is_system"]):
        raise ValueError("protected product group cannot be archived")
    row = set_product_group_archived_record(
        int(group_id), bool(archived), expected_version=expected_version
    )
    if row is None:
        raise RuntimeError("product group changed concurrently")
    return _hydrate_localized(row, None)


def _product_record(spec: Mapping[str, Any], *, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
    _reject_unknown_fields(spec, _PRODUCT_SPEC_FIELDS, entity="product")
    source = dict(spec)
    base = dict(current or {})
    group = _require_current_group(source.get("group_id", base.get("group_id")))
    file_id, media_type = _media(
        source.get("media_file_id", base.get("media_file_id")),
        source.get("media_type", base.get("media_type")),
    )
    if file_id and file_id.startswith('app-file:') and file_id != base.get('media_file_id'):
        raise ValueError('common files require the owned catalog media binding operation')
    metadata_json, _ = _json_value(
        source.get("metadata", json.loads(base.get("metadata_json") or "{}")),
        field="product metadata",
    )
    return {
        "group_id": int(group["id"]),
        "product_key": normalize_catalog_key(
            source.get("product_key", base.get("product_key")), field="product_key"
        ),
        "name_json": _localized(source.get("name", decode_localized_text(base.get("name_json"))), field="product name", max_length=160, required=True),
        "short_description_json": _localized(source.get("short_description", decode_localized_text(base.get("short_description_json"))), field="product short description", max_length=1000),
        "full_description_json": _localized(source.get("full_description", decode_localized_text(base.get("full_description_json"))), field="product full description", max_length=8000),
        "media_file_id": file_id,
        "media_type": media_type,
        "sort_order": int(_bounded_int(source.get("sort_order", base.get("sort_order", 0)), field="sort_order", minimum=-1_000_000, maximum=1_000_000)),
        "is_visible": int(_strict_bool(source.get("visible"), field="visible", default=bool(base.get("is_visible", 1)))),
        "is_active": int(_strict_bool(source.get("active"), field="active", default=bool(base.get("is_active", 1)))),
        "metadata_json": metadata_json,
    }


def create_product(spec: Mapping[str, Any], *, execution: ExecutionContext) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    if not isinstance(spec, Mapping):
        raise TypeError("product specification must be an object")
    return _hydrate_localized(create_product_record(_product_record(spec)), None)


def update_product_definition(
    product_id: int,
    updates: Mapping[str, Any],
    *, execution: ExecutionContext,
    expected_version: int | None = None,
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    product_id = int(_positive_reference(product_id, field="product_id"))
    current = get_product_record(product_id)
    if current is None:
        raise KeyError("product not found")
    if "product_key" in updates and normalize_catalog_key(updates["product_key"], field="product_key") != current["product_key"]:
        raise ValueError("product key is immutable")
    normalized = _product_record(updates, current=current)
    normalized.pop("product_key")
    row = update_product_record(
        int(product_id), normalized,
        expected_version=current["version"] if expected_version is None else expected_version,
    )
    if row is None:
        raise RuntimeError("product changed concurrently")
    return _hydrate_localized(row, None)


def set_product_archived(
    product_id: int, archived: bool, *, execution: ExecutionContext, expected_version: int | None = None
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    product_id = int(_positive_reference(product_id, field="product_id"))
    if get_product_record(int(product_id)) is None:
        raise KeyError("product not found")
    row = set_product_archived_record(
        int(product_id), bool(archived), expected_version=expected_version
    )
    if row is None:
        raise RuntimeError("product changed concurrently")
    return _hydrate_localized(row, None)


def _offer_record(spec: Mapping[str, Any], *, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
    _reject_unknown_fields(spec, _OFFER_SPEC_FIELDS, entity="offer")
    source = dict(spec)
    base = dict(current or {})
    product = _require_current_product(source.get("product_id", base.get("product_id")))
    access_config_json, _ = _json_value(
        normalize_offer_access_config(
            source.get(
                "access_config",
                json.loads(base.get("access_config_json") or "{}"),
            )
        ),
        field="offer access configuration",
    )
    from bot.services.commerce_quantity import QUANTITY_MODES, quantity_terms
    quantity_mode = source.get("quantity_mode", base.get("quantity_mode", "single"))
    if quantity_mode not in QUANTITY_MODES:
        raise ValueError("unsupported quantity mode")
    quantity_terms({"offer": {"quantity_mode": quantity_mode, "access_config": json.loads(access_config_json)}}, 1)
    price_value = source.get("price_minor", base.get("price_minor", 0))
    price_minor = validate_minor(normalize_integer(price_value, field="price_minor"))
    return {
        "product_id": int(product["id"]),
        "offer_key": normalize_catalog_key(
            source.get("offer_key", base.get("offer_key")), field="offer_key"
        ),
        "name_json": _localized(source.get("name", decode_localized_text(base.get("name_json"))), field="offer name", max_length=160, required=True),
        "description_json": _localized(source.get("description", decode_localized_text(base.get("description_json"))), field="offer description", max_length=4000),
        "price_minor": int(price_minor),
        "quantity_mode": quantity_mode,
        "currency": normalize_currency(source.get("currency", base.get("currency"))),
        "purchase_limit": _bounded_int(source.get("purchase_limit", base.get("purchase_limit")), field="purchase_limit", minimum=1, maximum=1_000_000, nullable=True),
        "pre_payment_form_revision_id": _revision_reference(source.get("pre_payment_form_revision_id", base.get("pre_payment_form_revision_id")), kind="form"),
        "fulfillment_workflow_revision_id": _revision_reference(source.get("fulfillment_workflow_revision_id", base.get("fulfillment_workflow_revision_id")), kind="workflow"),
        "access_config_json": access_config_json,
        "sort_order": int(_bounded_int(source.get("sort_order", base.get("sort_order", 0)), field="sort_order", minimum=-1_000_000, maximum=1_000_000)),
        "is_visible": int(_strict_bool(source.get("visible"), field="visible", default=bool(base.get("is_visible", 1)))),
        "is_active": int(_strict_bool(source.get("active"), field="active", default=bool(base.get("is_active", 1)))),
    }


def create_offer(spec: Mapping[str, Any], *, execution: ExecutionContext) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    if not isinstance(spec, Mapping):
        raise TypeError("offer specification must be an object")
    return _hydrate_localized(create_offer_record(_offer_record(spec)), None)


def update_offer_definition(
    offer_id: int,
    updates: Mapping[str, Any],
    *, execution: ExecutionContext,
    expected_version: int | None = None,
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    offer_id = int(_positive_reference(offer_id, field="offer_id"))
    current = get_offer_record(offer_id)
    if current is None:
        raise KeyError("offer not found")
    if "offer_key" in updates and normalize_catalog_key(updates["offer_key"], field="offer_key") != current["offer_key"]:
        raise ValueError("offer key is immutable")
    normalized = _offer_record(updates, current=current)
    normalized.pop("offer_key")
    row = update_offer_record(
        int(offer_id), normalized,
        expected_version=current["version"] if expected_version is None else expected_version,
    )
    if row is None:
        raise RuntimeError("offer changed concurrently")
    return _hydrate_localized(row, None)


def set_offer_archived(
    offer_id: int, archived: bool, *, execution: ExecutionContext, expected_version: int | None = None
) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    offer_id = int(_positive_reference(offer_id, field="offer_id"))
    if get_offer_record(int(offer_id)) is None:
        raise KeyError("offer not found")
    row = set_offer_archived_record(
        int(offer_id), bool(archived), expected_version=expected_version
    )
    if row is None:
        raise RuntimeError("offer changed concurrently")
    return _hydrate_localized(row, None)


def create_product_with_default_offer(
    *, execution: ExecutionContext,
    group_id: int,
    name: object,
    price_minor: int,
    currency: object | None = None,
    product_key: object | None = None,
    offer_key: object | None = None,
    offer_name: object | None = None,
    short_description: object | None = None,
    full_description: object | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create the simple-admin Product and its default Offer atomically."""
    require_permission(execution.require_actor(), "core.catalog.manage")
    product_spec = {
        "group_id": group_id,
        "product_key": product_key or generated_catalog_key("product"),
        "name": name,
        "short_description": short_description,
        "full_description": full_description,
    }
    offer_spec = {
        "product_id": 1,
        "offer_key": offer_key or generated_catalog_key("offer"),
        "name": offer_name or {installation_locale(): stock_text('catalog.default_offer', installation_locale())},
        "price_minor": price_minor,
        "currency": currency,
    }
    product_record = _product_record(product_spec)
    # Validate all Offer fields before the transaction. Product ownership is
    # overwritten by the persistence primitive after the Product insert.
    _require_current_group(group_id)
    offer_record = {
        "offer_key": normalize_catalog_key(offer_spec["offer_key"], field="offer_key"),
        "name_json": _localized(offer_spec["name"], field="offer name", max_length=160, required=True),
        "description_json": "{}",
        "price_minor": validate_minor(normalize_integer(price_minor, field="price_minor")),
        "currency": normalize_currency(currency),
        "purchase_limit": None,
        "quantity_mode": "workflow" if get_setting("catalog_manual_fulfillment", "0") == "1" else "single",
        "pre_payment_form_revision_id": None,
        "fulfillment_workflow_revision_id": None,
        "access_config_json": "{}",
        "sort_order": 0,
        "is_visible": 1,
        "is_active": 1,
    }
    product, offer = create_product_with_offer_records(product_record, offer_record)
    return _hydrate_localized(product, None), _hydrate_localized(offer, None)


def create_quick_product(*, execution: ExecutionContext, group_id: int, name: str, price: str,
                         idempotency_key: str) -> dict[str, Any]:
    """Retry the same seller submission against one atomic product-and-offer pair."""
    require_permission(execution.require_actor(), "core.catalog.manage")
    locale = execution.locale or installation_locale()
    amount = parse_price_minor(price)
    key = hashlib.sha256(f"{execution.actor_id}:{idempotency_key}".encode()).hexdigest()[:40]
    product_key, offer_key = "product_" + key, "offer_" + key
    try:
        product, _ = create_product_with_default_offer(execution=execution, group_id=group_id,
            name={locale: name.strip()}, price_minor=amount, product_key=product_key, offer_key=offer_key)
        return product
    except sqlite3.IntegrityError:
        product = get_product_by_key_record(product_key)
        offer = get_offer_by_key_record(offer_key)
        if not product or not offer or offer["product_id"] != product["id"]:
            raise
        if (product["group_id"] != group_id or json.loads(product["name_json"]).get(locale) != name.strip()
                or offer["price_minor"] != amount):
            raise ValueError("the product submission was already used for different values")
        return _hydrate_localized(product, locale)


def catalog_is_available() -> bool:
    """The existing catalog visibility switch applies to every public adapter."""
    return get_setting('catalog_enabled', '1') == '1'


def _require_catalog_available() -> None:
    if not catalog_is_available():
        raise PermissionError('catalog is disabled')


def list_catalog_groups(
    *, locale: object | None, offset: int = 0, limit: int = MAX_CATALOG_PAGE_SIZE
) -> tuple[list[dict[str, Any]], int]:
    _require_catalog_available()
    rows, total = list_available_product_group_records(offset=offset, limit=limit)
    return [_hydrate_localized(row, locale) for row in rows], total


def list_catalog_products(
    group_id: int,
    *,
    locale: object | None,
    offset: int = 0,
    limit: int = MAX_CATALOG_PAGE_SIZE,
) -> tuple[list[dict[str, Any]], int]:
    _require_catalog_available()
    rows, total = list_available_product_records(group_id, offset=offset, limit=limit)
    return [_hydrate_localized(row, locale) for row in rows], total


def list_catalog_offers(
    product_id: int,
    *,
    locale: object | None,
    offset: int = 0,
    limit: int = MAX_CATALOG_PAGE_SIZE,
) -> tuple[list[dict[str, Any]], int]:
    _require_catalog_available()
    rows, total = list_available_offer_records(product_id, offset=offset, limit=limit)
    return [_hydrate_localized(row, locale) for row in rows], total


def get_catalog_offer(
    *,
    locale: object | None,
    offer_id: int | None = None,
    offer_key: str | None = None,
    allow_hidden: bool = False,
) -> dict[str, Any] | None:
    _require_catalog_available()
    row = get_available_offer_record(
        offer_id=offer_id,
        offer_key=offer_key,
        allow_hidden=allow_hidden,
    )
    return _hydrate_localized(row, locale) if row else None


def _localized_snapshot(value: object, locale: object | None) -> dict[str, Any]:
    names = decode_localized_text(value)
    return {
        "localized": names,
        "display": resolve_localized_text(value, locale),
    }


def build_offer_snapshot(
    *,
    offer_id: int | None = None,
    offer_key: str | None = None,
    locale: object | None = None,
    allow_hidden: bool = False,
) -> dict[str, Any]:
    """Build one detached, fingerprinted catalog snapshot for a future Order."""
    row = get_available_offer_record(
        offer_id=offer_id,
        offer_key=offer_key,
        allow_hidden=allow_hidden,
    )
    if row is None:
        raise KeyError("offer is unavailable")
    try:
        metadata = json.loads(row.get("metadata_json") or "{}")
        access_config = json.loads(row.get("access_config_json") or "{}")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("catalog JSON integrity check failed") from exc
    from database.requests import get_stock_record

    snapshot: dict[str, Any] = {
        "schema_version": CATALOG_SNAPSHOT_VERSION,
        "group": {
            "id": int(row["group_id"]),
            "key": str(row["group_key"]),
            "name": _localized_snapshot(row["group_name_json"], locale),
            "description": _localized_snapshot(row["group_description_json"], locale),
            "media_file_id": row.get("group_media_file_id"),
            "media_type": row.get("group_media_type"),
        },
        "product": {
            "id": int(row["product_id"]),
            "key": str(row["product_key"]),
            "name": _localized_snapshot(row["product_name_json"], locale),
            "short_description": _localized_snapshot(row["short_description_json"], locale),
            "full_description": _localized_snapshot(row["full_description_json"], locale),
            "media_file_id": row.get("product_media_file_id"),
            "media_type": row.get("product_media_type"),
            "metadata": metadata,
        },
        "offer": {
            "id": int(row["id"]),
            "key": str(row["offer_key"]),
            "name": _localized_snapshot(row["name_json"], locale),
            "description": _localized_snapshot(row["description_json"], locale),
            "price_minor": int(row["price_minor"]),
            "currency": str(row["currency"]),
            "purchase_limit": row.get("purchase_limit"),
            "quantity_mode": row["quantity_mode"],
            "stock_enabled": get_stock_record(row["id"])["enabled"],
            "pre_payment_form_revision_id": row.get("pre_payment_form_revision_id"),
            "fulfillment_workflow_revision_id": row.get("fulfillment_workflow_revision_id"),
            "access_config": access_config,
        },
    }
    if row.get("fulfillment_workflow_revision_id") is None and get_setting("catalog_manual_fulfillment", "0") == "1":
        from bot.services.fulfillment_templates import shop_manual_workflow
        workflow = shop_manual_workflow()
        if not workflow or workflow["status"] != "active" or not workflow["active_revision_id"]:
            raise ValueError("shop manual fulfillment is unavailable")
        snapshot["offer"]["fulfillment_workflow_revision_id"] = workflow["active_revision_id"]
    encoded = json.dumps(
        snapshot,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    snapshot["fingerprint"] = hashlib.sha256(encoded).hexdigest()
    return snapshot


def list_catalog_admin(
    kind: str,
    *,
    execution: ExecutionContext,
    parent_id: int | None = None,
    include_archived: bool = True,
    search: str | None = None,
    locale: object | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    require_permission(execution.require_actor(), "core.catalog.view")
    normalized = str(kind or "").strip().casefold()
    if normalized == "groups":
        rows, total = list_product_group_records(include_archived=include_archived, search=search, offset=offset, limit=limit)
    elif normalized == "products":
        rows, total = list_product_records(group_id=parent_id, include_archived=include_archived, search=search, offset=offset, limit=limit)
    elif normalized == "offers":
        rows, total = list_offer_records(product_id=parent_id, include_archived=include_archived, search=search, offset=offset, limit=limit)
    else:
        raise ValueError("unsupported catalog kind")
    return [_hydrate_localized(row, locale) for row in rows], total


def catalog_summary() -> dict[str, Any]:
    summary: dict[str, Any] = dict(catalog_summary_record())
    summary["enabled"] = get_setting("catalog_enabled", "1") == "1"
    summary["first_run_completed"] = (
        get_setting("catalog_first_run_completed", "0") == "1"
    )
    summary["ready"] = bool(summary["offers_usable"])
    return summary


def set_catalog_first_run_completed(completed: bool, *, execution: ExecutionContext) -> dict[str, Any]:
    require_permission(execution.require_actor(), "core.catalog.manage")
    if completed and not catalog_summary()["ready"]:
        raise ValueError("catalog wizard requires at least one Product and Offer")
    set_setting("catalog_first_run_completed", "1" if completed else "0")
    return catalog_summary()


def set_catalog_enabled(enabled: bool, *, execution: ExecutionContext) -> bool:
    require_permission(execution.require_actor(), "core.catalog.manage")
    if not isinstance(enabled, bool):
        raise TypeError("catalog enabled state must be bool")
    set_setting("catalog_enabled", "1" if enabled else "0")
    return enabled


def get_catalog_group(group_id: int, *, locale: object | None = None) -> dict[str, Any] | None:
    row = get_product_group_record(int(group_id))
    return _hydrate_localized(row, locale) if row else None


def get_catalog_group_by_key(
    group_key: object, *, locale: object | None = None
) -> dict[str, Any] | None:
    row = get_product_group_by_key_record(
        normalize_catalog_key(group_key, field="group_key")
    )
    return _hydrate_localized(row, locale) if row else None


def get_catalog_product(product_id: int, *, locale: object | None = None) -> dict[str, Any] | None:
    row = get_product_record(int(product_id), storefront_prices=True)
    return _hydrate_localized(row, locale) if row else None


def get_catalog_product_by_key(
    product_key: object, *, locale: object | None = None
) -> dict[str, Any] | None:
    row = get_product_by_key_record(
        normalize_catalog_key(product_key, field="product_key")
    )
    return _hydrate_localized(row, locale) if row else None


def get_catalog_offer_admin(offer_id: int, *, execution: ExecutionContext, locale: object | None = None) -> dict[str, Any] | None:
    require_permission(execution.require_actor(), "core.catalog.view")
    row = get_offer_record(int(offer_id))
    return _hydrate_localized(row, locale) if row else None


def get_catalog_offer_admin_by_key(
    offer_key: object, *, execution: ExecutionContext, locale: object | None = None
) -> dict[str, Any] | None:
    require_permission(execution.require_actor(), "core.catalog.view")
    row = get_offer_by_key_record(normalize_catalog_key(offer_key, field="offer_key"))
    return _hydrate_localized(row, locale) if row else None


__all__ = [
    "CATALOG_MEDIA_TYPES",
    "CATALOG_SNAPSHOT_VERSION",
    "build_offer_snapshot",
    "catalog_summary",
    "create_offer",
    "create_product",
    "create_product_group",
    "create_product_with_default_offer",
    "format_price_minor",
    "generated_catalog_key",
    "get_catalog_group",
    "get_catalog_group_by_key",
    "get_catalog_offer",
    "get_catalog_offer_admin",
    "get_catalog_offer_admin_by_key",
    "get_catalog_product",
    "get_catalog_product_by_key",
    "list_catalog_admin",
    "list_catalog_groups",
    "list_catalog_offers",
    "list_catalog_products",
    "normalize_catalog_key",
    "normalize_currency",
    "parse_price_minor",
    "set_catalog_enabled",
    "set_catalog_first_run_completed",
    "set_offer_archived",
    "set_product_archived",
    "set_product_group_archived",
    "update_offer_definition",
    "update_product_definition",
    "update_product_group_definition",
]
