"""A route that reads work items takes them through the visibility rule (#636, #623).

Known limits: a new read inside a module listed in BUILDS_STORE (including a route in
app.py that builds the store in its body), or through a helper there or in another
module, is not seen. Dependencies given to include_router() are not walked either.
The behaviour tests in test_visibility*.py cover the reads that exist today.
"""

import ast
from pathlib import Path

import cfactory
from cfactory.api_deps import copilot_dep, store_dep
from cfactory.app import create_app
from cfactory.copilot import get_copilot
from cfactory.store import get_store
from cfactory.visibility import visible_store_dep
from fastapi.routing import APIRoute, APIWebSocketRoute

# Every way to a dependency that holds the whole store.
UNFILTERED = (store_dep, get_store, copilot_dep, get_copilot)
# Routes that depend on one of them, and why that is right. Anything else must use
# visible_store_dep.
RAW_STORE = {
    ("POST", "/api/events"): "write: factory keys only under grants",
    ("POST", "/api/events/completion"): "write: factory keys only under grants",
    ("POST", "/api/refresh"): "write: answers no counts to a restricted caller",
    ("POST", "/api/actions/execute"): "also takes the visible store and judges the item by it",
    ("POST", "/api/copilot/ask"): "passes the visible store to ask()",
    ("WS", "/api/ws"): "filters per connection",
    ("WS", "/api/live-agents/{correlation_key:path}/ws"): "judges the item while relaying",
}
# Modules that may build the store themselves: the server's own loops, MCP (key-only
# callers) and the copilot provider, whose route is listed above.
BUILDS_STORE = {
    "store.py",
    "api_deps.py",
    "app.py",
    "progress.py",
    "mcp.py",
    "copilot/service.py",
}


def _raw(dependant) -> bool:
    if dependant.call is visible_store_dep:
        return False
    return dependant.call in UNFILTERED or any(map(_raw, dependant.dependencies))


def _routes(routes):
    for route in routes:
        if isinstance(route, APIRoute | APIWebSocketRoute):
            yield route
        elif router := getattr(route, "original_router", None):
            yield from _routes(router.routes)


def _builds_store(source: str) -> bool:
    """Uses get_store or calls WorkItemStore(); comments and imports do not count."""
    for node in ast.walk(ast.parse(source)):
        if "get_store" in (getattr(node, "id", None), getattr(node, "attr", None)):
            return True
        if isinstance(node, ast.Call):
            func = node.func
            if "WorkItemStore" in (getattr(func, "id", None), getattr(func, "attr", None)):
                return True
    return False


def test_only_listed_routes_read_the_unfiltered_store() -> None:
    routes = list(_routes(create_app().routes))
    assert "/api/workitems" in {r.path for r in routes}  # the walk sees the routers
    raw = {
        (method, r.path)
        for r in routes
        if _raw(r.dependant)
        for method in getattr(r, "methods", ("WS",))
    }
    assert raw == set(RAW_STORE)


def test_no_other_module_builds_the_store() -> None:
    package = Path(cfactory.__file__).parent
    found = {
        p.relative_to(package).as_posix()
        for p in package.rglob("*.py")
        if _builds_store(p.read_text())
    }
    assert found <= BUILDS_STORE
