"""A route that reads work items takes them through the visibility rule (#636, #623).

Known limits: a new read inside a module listed in BUILDS_STORE (including a route in
app.py that builds the store in its body), or through a helper there or in another
module, is not seen, nor is SQL written as text. Dependencies given to include_router() and
apps added with mount() are not walked either.
The behaviour tests in test_visibility*.py cover the reads that exist today.
"""

import ast
from pathlib import Path

import cfactory
from cfactory import config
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


STORE_NAMES = {"get_store", "WorkItemStore", "WorkItemRow"}


def _used_names(source: str) -> set[str]:
    """Names the code uses at run time; comments, imports and type annotations do not count."""
    tree = ast.parse(source)
    typed = {
        id(inner)
        for node in ast.walk(tree)
        for hint in (getattr(node, "annotation", None), getattr(node, "returns", None))
        if hint is not None
        for inner in ast.walk(hint)
    }
    return {
        name
        for node in ast.walk(tree)
        if id(node) not in typed
        for name in (getattr(node, "id", None), getattr(node, "attr", None))
        if isinstance(name, str)
    }


def test_only_listed_routes_read_the_unfiltered_store(monkeypatch) -> None:
    monkeypatch.setenv("CFACTORY_INVESTIGATIONS", "on")  # mounts its router too
    config.reset_settings()
    try:
        routes = list(_routes(create_app().routes))
    finally:
        monkeypatch.undo()
        config.reset_settings()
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
        if _used_names(p.read_text()) & STORE_NAMES
    }
    assert found == BUILDS_STORE
