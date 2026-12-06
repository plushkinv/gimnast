"""Release-owned language for satellite statuses and failures."""
from localization import text
from database.db_locale import get_installation_locale


def agent_text(key, *, locale=None, **values):
    return text(key, locale or get_installation_locale(), namespace="yadreno_admin").format(**values)
