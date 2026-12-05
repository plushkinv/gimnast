"""Bounded public projections captured before entering an opaque preview."""
from __future__ import annotations

import json

from bot.application.context import ExecutionContext
from .modules import module_catalog
from bot.application.api import BusinessAPI


def public_snapshot():
    context = ExecutionContext(None, 'web', 'preview:public', 'preview:public')
    snapshot = {'modules': module_catalog(), 'reads': {}}
    if not next(item for item in snapshot['modules'] if item['id'] == 'catalog')['enabled']:
        return snapshot
    remaining = 100
    api = BusinessAPI(context)
    def read(path, operation, *arguments, **parameters):
        nonlocal remaining
        if remaining <= 0:
            return None
        value = operation(*arguments, **parameters).model_dump(mode="json")
        key = "/api/v1/" + path
        snapshot['reads'][key] = value
        if len(json.dumps(snapshot).encode()) > 256 * 1024:
            del snapshot['reads'][key]
            remaining = 0
            return None
        remaining -= 1
        return value
    groups = read('catalog/groups', api.catalog_groups)
    for group in (groups or {}).get('items', []):
        products = read(f"catalog/groups/{group['id']}/products", api.products, group['id'])
        for product in (products or {}).get('items', []):
            read(f"catalog/products/{product['id']}", api.product, product['id'])
            offers = read(f"catalog/products/{product['id']}/offers", api.offers, product['id'])
            for offer in (offers or {}).get('items', []):
                read(f"catalog/offers/{offer['id']}", api.offer, offer_id=offer['id'])
                read(f"catalog/offers/by-key/{offer['key']}", api.offer, offer_key=offer['key'])
    return snapshot


def preview_html(content, snapshot):
    data = json.dumps(snapshot, ensure_ascii=True, separators=(',', ':')).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    script = ('<script type="application/json" id="gimnast-preview-data">' + data + '</script>').encode()
    return content.replace(b'<head>', b'<head>' + script, 1)
