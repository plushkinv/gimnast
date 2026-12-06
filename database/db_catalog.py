"""Persistence primitives for the stock catalog domain."""

from __future__ import annotations

from typing import Any

from .connection import get_db


_GROUP_UPDATE_FIELDS = frozenset(
    {
        "name_json",
        "description_json",
        "media_file_id",
        "media_type",
        "sort_order",
        "is_visible",
        "is_active",
    }
)
_PRODUCT_UPDATE_FIELDS = frozenset(
    {
        "group_id",
        "name_json",
        "short_description_json",
        "full_description_json",
        "media_file_id",
        "media_type",
        "sort_order",
        "is_visible",
        "is_active",
        "metadata_json",
    }
)
_OFFER_UPDATE_FIELDS = frozenset(
    {
        "product_id",
        "name_json",
        "description_json",
        "price_minor",
        "currency",
        "purchase_limit",
        "quantity_mode",
        "pre_payment_form_revision_id",
        "fulfillment_workflow_revision_id",
        "access_config_json",
        "sort_order",
        "is_visible",
        "is_active",
    }
)


def _bounded_page(offset: int, limit: int) -> tuple[int, int]:
    return max(int(offset), 0), min(max(int(limit), 1), 100)


def _catalog_filter(
    *,
    alias: str,
    include_archived: bool,
    search: str | None,
    key_column: str,
    name_column: str = "name_json",
) -> tuple[list[str], list[Any]]:
    conditions: list[str] = []
    params: list[Any] = []
    if not include_archived:
        conditions.append(f"{alias}.is_archived = 0")
    normalized_search = str(search or "").strip()
    if normalized_search:
        conditions.append(
            f"({alias}.{key_column} LIKE ? ESCAPE '\\' OR "
            f"{alias}.{name_column} LIKE ? ESCAPE '\\')"
        )
        escaped = (
            normalized_search.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        params.extend((f"%{escaped}%", f"%{escaped}%"))
    return conditions, params


def get_product_group_record(group_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT catalog_group.*,
                   (SELECT COUNT(*) FROM products
                    WHERE group_id = catalog_group.id) AS product_count,
                   (SELECT COUNT(*) FROM products
                    WHERE group_id = catalog_group.id AND is_archived = 0)
                       AS active_product_count
            FROM product_groups AS catalog_group
            WHERE catalog_group.id = ?
            """,
            (int(group_id),),
        ).fetchone()
    return dict(row) if row else None


def get_product_group_by_key_record(group_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM product_groups WHERE group_key = ?",
            (str(group_key),),
        ).fetchone()
    return dict(row) if row else None


def list_product_group_records(
    *,
    include_archived: bool = False,
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    conditions, params = _catalog_filter(
        alias="catalog_group",
        include_archived=include_archived,
        search=search,
        key_column="group_key",
    )
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS count FROM product_groups AS catalog_group WHERE {where}",
            params,
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT catalog_group.*,
                   (SELECT COUNT(*) FROM products
                    WHERE group_id = catalog_group.id) AS product_count,
                   (SELECT COUNT(*) FROM products
                    WHERE group_id = catalog_group.id AND is_archived = 0)
                       AS active_product_count
            FROM product_groups AS catalog_group
            WHERE {where}
            ORDER BY catalog_group.is_archived, catalog_group.sort_order,
                     catalog_group.id
            LIMIT ? OFFSET ?
            """,
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def create_product_group_record(record: dict[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO product_groups(
                group_key, name_json, description_json,
                media_file_id, media_type, sort_order,
                is_visible, is_active, is_archived, is_system
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                record["group_key"],
                record["name_json"],
                record["description_json"],
                record.get("media_file_id"),
                record.get("media_type"),
                int(record["sort_order"]),
                int(record["is_visible"]),
                int(record["is_active"]),
                int(bool(record.get("is_system"))),
            ),
        )
        row = conn.execute(
            "SELECT * FROM product_groups WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
    return dict(row)


def _update_versioned_record(
    *,
    table: str,
    item_id: int,
    updates: dict[str, Any],
    allowed_fields: frozenset[str],
    expected_version: int | None,
) -> dict[str, Any] | None:
    unknown = sorted(set(updates) - allowed_fields)
    if unknown:
        raise ValueError(f"unsupported {table} fields: {unknown}")
    if not updates:
        with get_db() as conn:
            row = conn.execute(
                f"SELECT * FROM {table} WHERE id = ?", (int(item_id),)
            ).fetchone()
        return dict(row) if row else None
    assignments = [f"{field} = ?" for field in updates]
    params: list[Any] = [updates[field] for field in updates]
    where = "id = ?"
    params.append(int(item_id))
    if expected_version is not None:
        where += " AND version = ?"
        params.append(int(expected_version))
    with get_db() as conn:
        cursor = conn.execute(
            f"UPDATE {table} SET {', '.join(assignments)}, "
            "version = version + 1, updated_at = CURRENT_TIMESTAMP "
            f"WHERE {where}",
            params,
        )
        if cursor.rowcount == 0:
            return None
        row = conn.execute(
            f"SELECT * FROM {table} WHERE id = ?", (int(item_id),)
        ).fetchone()
    return dict(row) if row else None


def update_product_group_record(
    group_id: int,
    updates: dict[str, Any],
    *,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    return _update_versioned_record(
        table="product_groups",
        item_id=group_id,
        updates=updates,
        allowed_fields=_GROUP_UPDATE_FIELDS,
        expected_version=expected_version,
    )


def set_product_group_archived_record(
    group_id: int,
    archived: bool,
    *,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    values = (
        {"is_archived": 1, "is_active": 0, "is_visible": 0}
        if archived
        else {"is_archived": 0, "is_active": 1, "is_visible": 1}
    )
    return _update_versioned_record(
        table="product_groups",
        item_id=group_id,
        updates=values,
        allowed_fields=_GROUP_UPDATE_FIELDS | {"is_archived"},
        expected_version=expected_version,
    )


def _product_select(where: str) -> str:
    return f"""
        SELECT product.*, catalog_group.group_key,
               catalog_group.name_json AS group_name_json,
               catalog_group.is_active AS group_is_active,
               catalog_group.is_visible AS group_is_visible,
               catalog_group.is_archived AS group_is_archived,
               (SELECT COUNT(*) FROM offers
                WHERE product_id = product.id) AS offer_count,
               (SELECT COUNT(*) FROM offers
                WHERE product_id = product.id AND is_archived = 0)
                   AS active_offer_count
        FROM products AS product
        JOIN product_groups AS catalog_group ON catalog_group.id = product.group_id
        WHERE {where}
    """


def _storefront_prices(conn, rows):
    """Add comparable prices from visible offers with units available for a new purchase."""
    products = [dict(row) for row in rows]
    if not products:
        return products
    ids = [row["id"] for row in products]
    placeholders = ",".join("?" for _ in ids)
    prices = {row["product_id"]: row for row in conn.execute(
        f"""SELECT offer.product_id, MIN(offer.currency) AS currency, COUNT(DISTINCT offer.currency) AS currencies,
                   MIN(offer.price_minor) AS lowest, MAX(offer.price_minor) AS highest
              FROM offers AS offer LEFT JOIN offer_stock AS stock ON stock.offer_id = offer.id
             WHERE offer.product_id IN ({placeholders})
               AND offer.is_visible = 1 AND offer.is_active = 1 AND offer.is_archived = 0
               AND (COALESCE(stock.enabled, 0) = 0 OR stock.on_hand > stock.reserved)
             GROUP BY offer.product_id""", ids)}
    for product in products:
        price = prices.get(product["id"])
        product["sold_out"] = price is None
        if price and price["currencies"] == 1:
            product.update(min_price_minor=price["lowest"], price_currency=price["currency"],
                           price_varies=price["lowest"] != price["highest"])
    return products


def get_product_record(product_id: int, *, storefront_prices: bool = False) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _product_select("product.id = ?"), (int(product_id),)
        ).fetchone()
        if row and storefront_prices:
            return _storefront_prices(conn, [row])[0]
    return dict(row) if row else None


def get_product_by_key_record(product_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _product_select("product.product_key = ?"), (str(product_key),)
        ).fetchone()
    return dict(row) if row else None


def list_product_records(
    *,
    group_id: int | None = None,
    include_archived: bool = False,
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    conditions, params = _catalog_filter(
        alias="product",
        include_archived=include_archived,
        search=search,
        key_column="product_key",
    )
    if group_id is not None:
        conditions.append("product.group_id = ?")
        params.append(int(group_id))
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS count FROM products AS product WHERE {where}",
            params,
        ).fetchone()
        rows = conn.execute(
            _product_select(where)
            + " ORDER BY product.is_archived, product.sort_order, product.id LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def create_product_record(record: dict[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO products(
                group_id, product_key, name_json,
                short_description_json, full_description_json,
                media_file_id, media_type, sort_order,
                is_visible, is_active, is_archived, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                int(record["group_id"]),
                record["product_key"],
                record["name_json"],
                record["short_description_json"],
                record["full_description_json"],
                record.get("media_file_id"),
                record.get("media_type"),
                int(record["sort_order"]),
                int(record["is_visible"]),
                int(record["is_active"]),
                record["metadata_json"],
            ),
        )
        row = conn.execute(
            "SELECT * FROM products WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
    return dict(row)


def update_product_record(
    product_id: int,
    updates: dict[str, Any],
    *,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    return _update_versioned_record(
        table="products",
        item_id=product_id,
        updates=updates,
        allowed_fields=_PRODUCT_UPDATE_FIELDS,
        expected_version=expected_version,
    )


def set_product_archived_record(
    product_id: int,
    archived: bool,
    *,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    values = (
        {"is_archived": 1, "is_active": 0, "is_visible": 0}
        if archived
        else {"is_archived": 0, "is_active": 1, "is_visible": 1}
    )
    return _update_versioned_record(
        table="products",
        item_id=product_id,
        updates=values,
        allowed_fields=_PRODUCT_UPDATE_FIELDS | {"is_archived"},
        expected_version=expected_version,
    )


def _offer_select(where: str) -> str:
    return f"""
        SELECT offer.*, product.product_key, product.name_json AS product_name_json,
               product.group_id, product.is_active AS product_is_active,
               product.is_visible AS product_is_visible,
               product.is_archived AS product_is_archived,
               catalog_group.group_key,
               catalog_group.name_json AS group_name_json,
               catalog_group.description_json AS group_description_json,
               catalog_group.media_file_id AS group_media_file_id,
               catalog_group.media_type AS group_media_type,
               catalog_group.is_active AS group_is_active,
               catalog_group.is_visible AS group_is_visible,
               catalog_group.is_archived AS group_is_archived,
               product.short_description_json,
               product.full_description_json,
               product.media_file_id AS product_media_file_id,
               product.media_type AS product_media_type,
               product.metadata_json
        FROM offers AS offer
        JOIN products AS product ON product.id = offer.product_id
        JOIN product_groups AS catalog_group ON catalog_group.id = product.group_id
        WHERE {where}
    """


def get_offer_record(offer_id: int) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(_offer_select("offer.id = ?"), (int(offer_id),)).fetchone()
    return dict(row) if row else None


def get_offer_by_key_record(offer_key: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute(
            _offer_select("offer.offer_key = ?"), (str(offer_key),)
        ).fetchone()
    return dict(row) if row else None


def list_offer_records(
    *,
    product_id: int | None = None,
    include_archived: bool = False,
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    conditions, params = _catalog_filter(
        alias="offer",
        include_archived=include_archived,
        search=search,
        key_column="offer_key",
    )
    if product_id is not None:
        conditions.append("offer.product_id = ?")
        params.append(int(product_id))
    where = " AND ".join(conditions) or "1 = 1"
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS count FROM offers AS offer WHERE {where}",
            params,
        ).fetchone()
        rows = conn.execute(
            _offer_select(where)
            + " ORDER BY offer.is_archived, offer.sort_order, offer.id LIMIT ? OFFSET ?",
            (*params, safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def create_offer_record(record: dict[str, Any]) -> dict[str, Any]:
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO offers(
                product_id, offer_key, name_json, description_json,
                price_minor, currency, purchase_limit, quantity_mode,
                pre_payment_form_revision_id, fulfillment_workflow_revision_id,
                access_config_json, sort_order, is_visible, is_active, is_archived
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                int(record["product_id"]),
                record["offer_key"],
                record["name_json"],
                record["description_json"],
                int(record["price_minor"]),
                record["currency"],
                record.get("purchase_limit"),
                record["quantity_mode"],
                record.get("pre_payment_form_revision_id"),
                record.get("fulfillment_workflow_revision_id"),
                record["access_config_json"],
                int(record["sort_order"]),
                int(record["is_visible"]),
                int(record["is_active"]),
            ),
        )
        row = conn.execute(
            "SELECT * FROM offers WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
    return dict(row)


def create_product_with_offer_records(
    product: dict[str, Any],
    offer: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create the simple-admin Product and its one Offer atomically."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        product_cursor = conn.execute(
            """
            INSERT INTO products(
                group_id, product_key, name_json,
                short_description_json, full_description_json,
                media_file_id, media_type, sort_order,
                is_visible, is_active, is_archived, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                int(product["group_id"]),
                product["product_key"],
                product["name_json"],
                product["short_description_json"],
                product["full_description_json"],
                product.get("media_file_id"),
                product.get("media_type"),
                int(product["sort_order"]),
                int(product["is_visible"]),
                int(product["is_active"]),
                product["metadata_json"],
            ),
        )
        product_id = int(product_cursor.lastrowid)
        offer_cursor = conn.execute(
            """
            INSERT INTO offers(
                product_id, offer_key, name_json, description_json,
                price_minor, currency, purchase_limit, quantity_mode,
                pre_payment_form_revision_id, fulfillment_workflow_revision_id,
                access_config_json, sort_order, is_visible, is_active, is_archived
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                product_id,
                offer["offer_key"],
                offer["name_json"],
                offer["description_json"],
                int(offer["price_minor"]),
                offer["currency"],
                offer.get("purchase_limit"),
                offer["quantity_mode"],
                offer.get("pre_payment_form_revision_id"),
                offer.get("fulfillment_workflow_revision_id"),
                offer["access_config_json"],
                int(offer["sort_order"]),
                int(offer["is_visible"]),
                int(offer["is_active"]),
            ),
        )
        product_row = conn.execute(
            "SELECT * FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        offer_row = conn.execute(
            "SELECT * FROM offers WHERE id = ?", (int(offer_cursor.lastrowid),)
        ).fetchone()
    return dict(product_row), dict(offer_row)


def update_offer_record(
    offer_id: int,
    updates: dict[str, Any],
    *,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    return _update_versioned_record(
        table="offers",
        item_id=offer_id,
        updates=updates,
        allowed_fields=_OFFER_UPDATE_FIELDS,
        expected_version=expected_version,
    )


def set_offer_archived_record(
    offer_id: int,
    archived: bool,
    *,
    expected_version: int | None = None,
) -> dict[str, Any] | None:
    values = (
        {"is_archived": 1, "is_active": 0, "is_visible": 0}
        if archived
        else {"is_archived": 0, "is_active": 1, "is_visible": 1}
    )
    return _update_versioned_record(
        table="offers",
        item_id=offer_id,
        updates=values,
        allowed_fields=_OFFER_UPDATE_FIELDS | {"is_archived"},
        expected_version=expected_version,
    )


def list_available_product_group_records(
    *, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    where = """
        catalog_group.is_archived = 0
        AND catalog_group.is_active = 1
        AND catalog_group.is_visible = 1
        AND EXISTS (
            SELECT 1 FROM products AS product
            JOIN offers AS offer ON offer.product_id = product.id
            WHERE product.group_id = catalog_group.id
              AND product.is_archived = 0 AND product.is_active = 1
              AND product.is_visible = 1
              AND offer.is_archived = 0 AND offer.is_active = 1
              AND offer.is_visible = 1
        )
    """
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS count FROM product_groups AS catalog_group WHERE {where}"
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT catalog_group.* FROM product_groups AS catalog_group
            WHERE {where}
            ORDER BY catalog_group.sort_order, catalog_group.id
            LIMIT ? OFFSET ?
            """,
            (safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def list_available_product_records(
    group_id: int, *, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    where = """
        product.group_id = ?
        AND product.is_archived = 0 AND product.is_active = 1
        AND product.is_visible = 1
        AND catalog_group.is_archived = 0 AND catalog_group.is_active = 1
        AND catalog_group.is_visible = 1
        AND EXISTS (
            SELECT 1 FROM offers AS offer
            WHERE offer.product_id = product.id
              AND offer.is_archived = 0 AND offer.is_active = 1
              AND offer.is_visible = 1
        )
    """
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"""SELECT COUNT(*) AS count FROM products AS product
                JOIN product_groups AS catalog_group
                  ON catalog_group.id = product.group_id
                WHERE {where}""",
            (int(group_id),),
        ).fetchone()
        rows = conn.execute(
            _product_select(where)
            + " ORDER BY product.sort_order, product.id LIMIT ? OFFSET ?",
            (int(group_id), safe_limit, safe_offset),
        ).fetchall()
        products = _storefront_prices(conn, rows)
    return products, int(total["count"])


def list_available_offer_records(
    product_id: int, *, offset: int = 0, limit: int = 50
) -> tuple[list[dict[str, Any]], int]:
    where = """
        offer.product_id = ?
        AND offer.is_archived = 0 AND offer.is_active = 1
        AND offer.is_visible = 1
        AND product.is_archived = 0 AND product.is_active = 1
        AND product.is_visible = 1
        AND catalog_group.is_archived = 0 AND catalog_group.is_active = 1
        AND catalog_group.is_visible = 1
    """
    safe_offset, safe_limit = _bounded_page(offset, limit)
    with get_db() as conn:
        total = conn.execute(
            f"""SELECT COUNT(*) AS count FROM offers AS offer
                JOIN products AS product ON product.id = offer.product_id
                JOIN product_groups AS catalog_group
                  ON catalog_group.id = product.group_id
                WHERE {where}""",
            (int(product_id),),
        ).fetchone()
        rows = conn.execute(
            _offer_select(where)
            + " ORDER BY offer.sort_order, offer.id LIMIT ? OFFSET ?",
            (int(product_id), safe_limit, safe_offset),
        ).fetchall()
    return [dict(row) for row in rows], int(total["count"])


def get_available_offer_record(
    *, offer_id: int | None = None, offer_key: str | None = None, allow_hidden: bool = False
) -> dict[str, Any] | None:
    if (offer_id is None) == (offer_key is None):
        raise ValueError("exactly one offer identity is required")
    identity = "offer.id = ?" if offer_id is not None else "offer.offer_key = ?"
    value: Any = int(offer_id) if offer_id is not None else str(offer_key)
    visibility = (
        ""
        if allow_hidden
        else " AND offer.is_visible = 1 AND product.is_visible = 1 "
        "AND catalog_group.is_visible = 1"
    )
    where = f"""
        {identity}
        AND offer.is_archived = 0 AND offer.is_active = 1
        AND product.is_archived = 0 AND product.is_active = 1
        AND catalog_group.is_archived = 0 AND catalog_group.is_active = 1
        {visibility}
    """
    with get_db() as conn:
        row = conn.execute(_offer_select(where), (value,)).fetchone()
    return dict(row) if row else None


def catalog_summary_record() -> dict[str, int]:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM product_groups) AS groups_total,
                (SELECT COUNT(*) FROM product_groups WHERE is_archived = 0)
                    AS groups_current,
                (SELECT COUNT(*) FROM products) AS products_total,
                (SELECT COUNT(*) FROM products WHERE is_archived = 0)
                    AS products_current,
                (SELECT COUNT(*) FROM offers) AS offers_total,
                (SELECT COUNT(*) FROM offers WHERE is_archived = 0)
                    AS offers_current,
                (SELECT COUNT(*)
                   FROM offers AS available_offer
                   JOIN products AS available_product
                     ON available_product.id = available_offer.product_id
                   JOIN product_groups AS available_group
                     ON available_group.id = available_product.group_id
                  WHERE available_offer.is_archived = 0
                    AND available_offer.is_active = 1
                    AND available_product.is_archived = 0
                    AND available_product.is_active = 1
                    AND available_group.is_archived = 0
                    AND available_group.is_active = 1)
                    AS offers_usable
            """
        ).fetchone()
    return {key: int(row[key]) for key in row.keys()}


def archive_custom_catalog_records() -> dict[str, int]:
    """Archive non-stock catalog data while retaining future commerce references."""
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        offers = conn.execute(
            """
            UPDATE offers SET is_archived = 1, is_active = 0, is_visible = 0,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE is_archived = 0
            """
        ).rowcount
        products = conn.execute(
            """
            UPDATE products SET is_archived = 1, is_active = 0, is_visible = 0,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE is_archived = 0
            """
        ).rowcount
        groups = conn.execute(
            """
            UPDATE product_groups
            SET is_archived = 1, is_active = 0, is_visible = 0,
                version = version + 1, updated_at = CURRENT_TIMESTAMP
            WHERE is_system = 0 AND is_archived = 0
            """
        ).rowcount
    return {
        "groups": int(groups),
        "products": int(products),
        "offers": int(offers),
    }


def set_catalog_media_record(kind, item_id, file_id, *, actor_id, expected_version):
    table = {'groups': 'product_groups', 'products': 'products'}[kind]
    with get_db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        media = None
        if file_id is not None:
            media = conn.execute('SELECT * FROM application_files WHERE file_id=? AND user_id=?',
                                 (file_id, actor_id)).fetchone()
            if media is None or media['media_type'] not in {'photo', 'video', 'document'}:
                raise ValueError('media is unavailable')
        changed = conn.execute(f'UPDATE {table} SET media_file_id=?, media_type=?, version=version+1, '
                               'updated_at=CURRENT_TIMESTAMP WHERE id=? AND version=?',
                               ('app-file:' + file_id if file_id else None, media['media_type'] if media else None,
                                item_id, expected_version))
        if not changed.rowcount:
            return None
        return dict(conn.execute(f'SELECT * FROM {table} WHERE id=?', (item_id,)).fetchone())


__all__ = [
    "set_catalog_media_record",
    "archive_custom_catalog_records",
    "catalog_summary_record",
    "create_offer_record",
    "create_product_group_record",
    "create_product_record",
    "create_product_with_offer_records",
    "get_available_offer_record",
    "get_offer_by_key_record",
    "get_offer_record",
    "get_product_by_key_record",
    "get_product_group_by_key_record",
    "get_product_group_record",
    "get_product_record",
    "list_available_offer_records",
    "list_available_product_group_records",
    "list_available_product_records",
    "list_offer_records",
    "list_product_group_records",
    "list_product_records",
    "set_offer_archived_record",
    "set_product_archived_record",
    "set_product_group_archived_record",
    "update_offer_record",
    "update_product_group_record",
    "update_product_record",
]
