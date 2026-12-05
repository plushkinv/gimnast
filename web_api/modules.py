"""Business module availability derived from the installed typed routes."""
from .routes import Module, routes


def module_catalog():
    from bot.services.catalog import catalog_is_available
    names = sorted({route.kwargs["name"].split(".")[0] for route in routes
                    if route.kwargs["name"].split(".")[0] != "system"})
    return [Module(id=name, enabled=name != "catalog" or catalog_is_available()).model_dump()
            for name in names]
