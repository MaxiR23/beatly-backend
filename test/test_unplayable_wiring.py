# test/test_unplayable_wiring.py
#
# Guards the wiring of the unplayable tracks dependency across the whole app.
#
# Tested:
# - Exactly the four lists the backend picks (search, up next, related and
#   AI resolve) depend on get_unplayable_db; playlists, likes, library,
#   album, artist and public routes do not filter
#
# What is covered:
# - The APIRouter objects of routes/*.py
#
# Run with: pytest test/test_unplayable_wiring.py -v
#
# SEE: core/database.py, services/unplayable_track_service.py,
# docs/adr/031-unplayable-tracks-are-global-and-hidden-after-the-cache.md

import importlib
import pkgutil

from fastapi import APIRouter
from fastapi.routing import APIRoute

import routes
from core.database import get_unplayable_db

_FILTERED = {
    ("GET", "/search"),
    ("GET", "/tracks/{track_id}/upnext"),
    ("GET", "/tracks/{track_id}/related"),
    ("POST", "/ai/resolve-tracks"),
}


def _depends_on_unplayable_db(route: APIRoute) -> bool:
    def walk(dependant):
        for sub in dependant.dependencies:
            if sub.call is get_unplayable_db or walk(sub):
                return True
        return False

    return walk(route.dependant)


def _routes():
    # The routers are read from the modules of routes/, not from app.routes:
    # the app wraps each included router in a private class.
    found = []
    for module_info in pkgutil.iter_modules(routes.__path__):
        module = importlib.import_module(f"routes.{module_info.name}")
        for value in vars(module).values():
            if isinstance(value, APIRouter):
                found.extend(r for r in value.routes if isinstance(r, APIRoute))
    return found


def test_only_the_four_generated_lists_depend_on_get_unplayable_db():
    found = {
        (method, route.path)
        for route in _routes()
        if _depends_on_unplayable_db(route)
        for method in route.methods
    }

    assert found == _FILTERED
