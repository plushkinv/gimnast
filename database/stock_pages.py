"""One fresh-install/reset source for the supported stored page catalog."""

from functools import lru_cache
from html import escape
from .stock_pages_business import build_pages as business_pages
from .stock_pages_platform import build_pages as platform_pages
from .stock_pages_system import build_pages as system_pages
from .stock_pages_user import build_pages as user_pages
from localization import catalog, text


@lru_cache(maxsize=32)
def get_stock_pages(locale: str):
    """Materialize one language's defaults without installing another locale."""
    phrases = tuple({'page_key': key.replace('.', '_'), 'text': escape(text(key, locale), quote=False), 'buttons': [], 'access_policy': {}}
                    for key in catalog('ru') if key.startswith('runtime.'))
    return user_pages(locale) + business_pages(locale) + system_pages(locale) + platform_pages(locale) + phrases


STOCK_PAGES = get_stock_pages("ru")
STOCK_PAGE_KEYS = frozenset(page["page_key"] for page in STOCK_PAGES)
if len(STOCK_PAGE_KEYS) != len(STOCK_PAGES):
    raise ValueError("stock page identities must be unique across page families")
