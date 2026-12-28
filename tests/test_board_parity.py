"""Programmatic-equivalence parity check (RFC-0019 Phase 5, §3.3, #302).

Each board operation has a REST and an MCP entry point unless it requires a
human confirmation. This check catches drift between the two surfaces.

Parity is asserted at the level of board OPERATIONS, not of names: REST exposes
one ``PATCH /api/cards/{card_key}`` that covers update, move AND reprioritise,
while MCP splits those into three tools. That is deliberate — different
ergonomics for the same capability — so one REST route may back several MCP
tools, and a 1:1 name match would be the wrong test.

Both surfaces are ENUMERATED LIVE (the app's own OpenAPI document, the real
``MCP_TOOLS`` catalog) rather than hand-copied here, and compared against
:data:`BOARD_OPERATIONS` in both directions: an unclaimed route fails, an
unclaimed tool fails, and a stale map entry fails too.
"""

from __future__ import annotations

from dataclasses import dataclass

from cfactory import config
from cfactory.app import create_app
from cfactory.auth import READ, WRITE
from cfactory.mcp import INVESTIGATION_TOOLS, MCP_TOOLS, TOOL_SCOPES

# The prefixes every board REST route lives under, and the substrings that mark
# a tool as a board tool. Both are how a NEW surface gets noticed: add
# ``POST /api/cards/{card_key}/archive`` or ``cfactory_archive_card`` and the
# orphan checks below see it without anyone updating this file.
#
# ``/api/tenants`` + ``git_config`` joined the list with RFC-0020 §3.3: the
# tenant git configuration is a board resource — it decides which host and which
# project every card action talks to — so its mutations are under the same parity
# law, and a REST route added there without an MCP twin fails this build.
#
# ``git_`` rather than a list of the individual git nouns since RFC-0020 phase 8:
# the surface grew connections and repositories, and a marker per noun is a marker
# somebody forgets to add. Any future ``cfactory_*_git_*`` tool is caught.
BOARD_ROUTE_PREFIXES = ("/api/cards", "/api/tenants", "/api/investigations")
BOARD_TOOL_MARKERS = ("card", "git_", "investigation", "project", "issue_state", "revise_plan")

# Spec B16 reserves issue state confirmation for a human click.
HUMAN_CONFIRMATION_ROUTES = {("POST", "/api/cards/{card_key}/actions/issue-state")}


@dataclass(frozen=True)
class BoardOperation:
    """One board capability and the two ways to invoke it."""

    name: str
    method: str
    path: str
    tool: str

    @property
    def mutates(self) -> bool:
        return self.method != "GET"


# The operation map. Adding a board capability means adding a line here WITH
# both surfaces filled in — which is the point: there is nowhere to declare an
# operation that only one transport can perform.
BOARD_OPERATIONS: tuple[BoardOperation, ...] = (
    BoardOperation("list", "GET", "/api/cards", "cfactory_list_cards"),
    BoardOperation("get", "GET", "/api/cards/{card_key}", "cfactory_get_card"),
    # The imported issue discussion (Factory#375). A READ, and under the parity law
    # like every other board capability: an agent planning from a card needs the
    # thread for the same reason a human does — the decision usually lives there.
    BoardOperation(
        "card_comments",
        "GET",
        "/api/cards/{card_key}/comments",
        "cfactory_card_comments",
    ),
    # Adding to that discussion (#722): one comment on the card's own issue.
    BoardOperation(
        "add_card_comment",
        "POST",
        "/api/cards/{card_key}/comments",
        "cfactory_add_card_comment",
    ),
    BoardOperation("create", "POST", "/api/cards", "cfactory_create_card"),
    BoardOperation("update", "PATCH", "/api/cards/{card_key}", "cfactory_update_card"),
    BoardOperation("move", "PATCH", "/api/cards/{card_key}", "cfactory_move_card"),
    BoardOperation("reprioritise", "PATCH", "/api/cards/{card_key}", "cfactory_reprioritise_card"),
    BoardOperation(
        "sync_github",
        "POST",
        "/api/cards/{card_key}/sync-github",
        "cfactory_sync_card_github",
    ),
    BoardOperation("import", "POST", "/api/cards/import", "cfactory_import_cards"),
    # How current the board is (#374). A READ, and under the parity law like every
    # other board capability: an agent deciding whether to trust the backlog needs
    # the same staleness signal the cockpit shows a human.
    BoardOperation("sync_state", "GET", "/api/cards/sync-state", "cfactory_card_sync_state"),
    BoardOperation(
        "pending_issue_states",
        "GET",
        "/api/tenants/{tenant}/cards/issue-state-pending",
        "cfactory_list_pending_issue_states",
    ),
    BoardOperation("delete", "DELETE", "/api/cards/{card_key}", "cfactory_delete_card"),
    # Explicit stage actions (RFC-0020 §3.7, #369). Unlike update/move/reprioritise
    # these are NOT one route behind several tools: each stage is its own route and
    # its own tool, because "plan this" and "test this" are different capabilities
    # with different preconditions, not two ergonomics for one call.
    BoardOperation("plan", "POST", "/api/cards/{card_key}/actions/plan", "cfactory_plan_card"),
    BoardOperation("code", "POST", "/api/cards/{card_key}/actions/code", "cfactory_code_card"),
    BoardOperation("test", "POST", "/api/cards/{card_key}/actions/test", "cfactory_test_card"),
    BoardOperation("run", "POST", "/api/cards/{card_key}/actions/run", "cfactory_run_card"),
    # #584: stop one exact stage attempt, and read one by its identity.
    BoardOperation(
        "stop", "POST", "/api/cards/{card_key}/actions/stop", "cfactory_stop_card_stage"
    ),
    BoardOperation(
        "stage_run",
        "GET",
        "/api/cards/{card_key}/stages/{stage}/runs/{run_id}",
        "cfactory_get_card_stage_run",
    ),
    # #723: read a plan that waits for approval, and change it.
    BoardOperation("read_plan", "GET", "/api/cards/{card_key}/plan", "cfactory_get_card_plan"),
    BoardOperation(
        "revise_plan",
        "POST",
        "/api/cards/{card_key}/actions/revise-plan",
        "cfactory_revise_plan",
    ),
    # Tenant git configuration (RFC-0020 §3.3, #363). One route per tool here:
    # reading a configuration, replacing it and proving it reaches its project
    # are three different capabilities, not three ergonomics for one call.
    BoardOperation(
        "get_git_config",
        "GET",
        "/api/tenants/{tenant}/git-config",
        "cfactory_get_git_config",
    ),
    BoardOperation(
        "set_git_config",
        "PUT",
        "/api/tenants/{tenant}/git-config",
        "cfactory_set_git_config",
    ),
    BoardOperation(
        "verify_git_config",
        "POST",
        "/api/tenants/{tenant}/git-config:verify",
        "cfactory_verify_git_config",
    ),
    # Tenant git credential (RFC-0020 §3.4, #364). Two operations, both writes,
    # and no read: the credential is write-only, so there is no GET to pair a
    # read tool with. Whether one exists rides on get_git_config's masked block.
    BoardOperation(
        "set_git_credential",
        "PUT",
        "/api/tenants/{tenant}/git-credential",
        "cfactory_set_git_credential",
    ),
    BoardOperation(
        "delete_git_credential",
        "DELETE",
        "/api/tenants/{tenant}/git-credential",
        "cfactory_delete_git_credential",
    ),
    # The published capability matrix (RFC-0020 §3.5, #366). A READ, and under the
    # parity law for the reason the law exists: an agent choosing a provider needs
    # the same "you will not get auto-merge on GitLab" warning the panel shows a
    # human, at the same moment — before it writes the choice, not after a run.
    BoardOperation(
        "git_capabilities",
        "GET",
        "/api/tenants/{tenant}/git-capabilities",
        "cfactory_git_capabilities",
    ),
    # Git connections and repositories (RFC-0020 §3.3 phase 8, #373). Two levels,
    # full CRUD on each, and every mutation twinned: a tenant with a GitHub
    # connection and a GitLab connection, each with several repositories, must be
    # as configurable by an agent as it is by a human in the panel.
    BoardOperation(
        "list_git_connections",
        "GET",
        "/api/tenants/{tenant}/git-connections",
        "cfactory_list_git_connections",
    ),
    BoardOperation(
        "create_git_connection",
        "POST",
        "/api/tenants/{tenant}/git-connections",
        "cfactory_create_git_connection",
    ),
    BoardOperation(
        "update_git_connection",
        "PATCH",
        "/api/tenants/{tenant}/git-connections/{connection_id}",
        "cfactory_update_git_connection",
    ),
    BoardOperation(
        "delete_git_connection",
        "DELETE",
        "/api/tenants/{tenant}/git-connections/{connection_id}",
        "cfactory_delete_git_connection",
    ),
    BoardOperation(
        "verify_git_connection",
        "POST",
        "/api/tenants/{tenant}/git-connections/{connection_id}:verify",
        "cfactory_verify_git_connection",
    ),
    BoardOperation(
        "set_git_connection_credential",
        "PUT",
        "/api/tenants/{tenant}/git-connections/{connection_id}/credential",
        "cfactory_set_git_connection_credential",
    ),
    BoardOperation(
        "delete_git_connection_credential",
        "DELETE",
        "/api/tenants/{tenant}/git-connections/{connection_id}/credential",
        "cfactory_delete_git_connection_credential",
    ),
    # The install flow (RFC-0020 §3.4 phase 4, #365). Two operations, both writes.
    # The CALLBACK is deliberately absent: it is not a board action a tenant takes
    # but the provider handing a browser back, it lives outside /api/ (so this
    # test's route sweep never sees it), and it has nothing for an agent to
    # invoke — a tool that completed an install from a state would publish the one
    # input the flow is defended by.
    BoardOperation(
        "start_git_install",
        "POST",
        "/api/tenants/{tenant}/git-connections/{connection_id}/install:start",
        "cfactory_start_git_install",
    ),
    BoardOperation(
        "delete_git_install",
        "DELETE",
        "/api/tenants/{tenant}/git-connections/{connection_id}/install",
        "cfactory_delete_git_install",
    ),
    BoardOperation(
        "list_git_repositories",
        "GET",
        "/api/tenants/{tenant}/git-repositories",
        "cfactory_list_git_repositories",
    ),
    BoardOperation(
        "list_projects",
        "GET",
        "/api/tenants/{tenant}/projects",
        "cfactory_list_projects",
    ),
    BoardOperation(
        "resolve_project",
        "GET",
        "/api/tenants/{tenant}/projects/resolve",
        "cfactory_resolve_project",
    ),
    BoardOperation(
        "create_git_repository",
        "POST",
        "/api/tenants/{tenant}/git-connections/{connection_id}/repositories",
        "cfactory_create_git_repository",
    ),
    BoardOperation(
        "update_git_repository",
        "PATCH",
        "/api/tenants/{tenant}/git-repositories/{repository_id}",
        "cfactory_update_git_repository",
    ),
    BoardOperation(
        "delete_git_repository",
        "DELETE",
        "/api/tenants/{tenant}/git-repositories/{repository_id}",
        "cfactory_delete_git_repository",
    ),
    BoardOperation(
        "set_default_git_repository",
        "POST",
        "/api/tenants/{tenant}/git-repositories/{repository_id}:default",
        "cfactory_set_default_git_repository",
    ),
)

INVESTIGATION_OPERATIONS: tuple[BoardOperation, ...] = (
    BoardOperation(
        "investigation_context",
        "GET",
        "/api/investigations/context",
        "cfactory_investigation_context",
    ),
    BoardOperation(
        "create_investigation_card",
        "POST",
        "/api/investigations/cards",
        "cfactory_create_investigation_card",
    ),
    BoardOperation(
        "investigate_card",
        "POST",
        "/api/cards/{key}/actions/investigate",
        "cfactory_investigate_card",
    ),
    BoardOperation(
        "investigation_lease",
        "POST",
        "/api/cards/{key}/investigate/{run_id}/lease",
        "cfactory_investigation_lease",
    ),
    BoardOperation(
        "investigation_stop",
        "POST",
        "/api/cards/{key}/investigate/{run_id}/stop",
        "cfactory_investigation_stop",
    ),
    BoardOperation(
        "investigation_get",
        "GET",
        "/api/cards/{key}/investigate/{run_id}",
        "cfactory_investigation_get",
    ),
    BoardOperation(
        "investigation_logs",
        "GET",
        "/api/cards/{key}/investigate/{run_id}/logs",
        "cfactory_investigation_logs",
    ),
    BoardOperation(
        "investigation_recover",
        "GET",
        "/api/cards/{key}/investigate",
        "cfactory_investigation_recover",
    ),
)


def _live_rest_routes() -> set[tuple[str, str]]:
    """Every (method, path) the app actually serves under the board.

    Read off the generated OpenAPI document rather than the router objects: it
    is the same published contract an agent discovers over ``/openapi.json``
    (RFC-0019 §3.3), so a route that is served but undocumented is not parity
    either.
    """
    return {
        (method.upper(), path)
        for path, ops in create_app().openapi()["paths"].items()
        if path.startswith(BOARD_ROUTE_PREFIXES)
        for method in ops
    }


def _live_mcp_tools() -> set[str]:
    """Every board tool the MCP catalog actually advertises."""
    return {
        t["name"]
        for t in MCP_TOOLS
        if any(m in t["name"] for m in BOARD_TOOL_MARKERS)
        and (config.get_settings().investigations == "on" or t not in INVESTIGATION_TOOLS)
    }


def test_every_rest_route_has_an_mcp_twin() -> None:
    claimed = {(op.method, op.path) for op in BOARD_OPERATIONS}
    live = _live_rest_routes() - HUMAN_CONFIRMATION_ROUTES
    assert live == claimed, (
        "board REST/MCP parity broken (RFC-0019 §3.3).\n"
        f"  routes with no operation (add an MCP tool + a map line): {live - claimed}\n"
        f"  operations whose route no longer exists: {claimed - live}"
    )


def test_every_mcp_tool_has_a_rest_twin() -> None:
    claimed = {op.tool for op in BOARD_OPERATIONS}
    live = _live_mcp_tools()
    assert live == claimed, (
        "board REST/MCP parity broken (RFC-0019 §3.3).\n"
        f"  tools with no operation (add a REST route + a map line): {live - claimed}\n"
        f"  operations whose tool no longer exists: {claimed - live}"
    )


def test_issue_state_confirmation_has_no_mcp_twin() -> None:
    expected = {("POST", "/api/cards/{card_key}/actions/issue-state")}
    assert expected == HUMAN_CONFIRMATION_ROUTES
    assert _live_rest_routes() >= HUMAN_CONFIRMATION_ROUTES
    tools = {tool["name"] for tool in MCP_TOOLS}
    mapped_routes = {
        (op.method, op.path)
        for op in BOARD_OPERATIONS + INVESTIGATION_OPERATIONS
        if op.tool in tools
    }
    assert HUMAN_CONFIRMATION_ROUTES.isdisjoint(mapped_routes)


def test_scopes_match_the_operation() -> None:
    """A mutating operation declares WRITE; a read declares READ.

    The HTTP method is the source of truth, so the two can never be declared
    inconsistently — a read-scoped key must be able to enumerate the backlog and
    unable to change it, over either transport.
    """
    expected = {op.tool: WRITE if op.mutates else READ for op in BOARD_OPERATIONS}
    actual = {tool: TOOL_SCOPES.get(tool) for tool in expected}
    assert actual == expected


def test_investigation_parity_when_on(monkeypatch) -> None:
    monkeypatch.setenv("CFACTORY_INVESTIGATIONS", "on")
    config.reset_settings()
    try:
        operations = BOARD_OPERATIONS + INVESTIGATION_OPERATIONS
        assert _live_rest_routes() - HUMAN_CONFIRMATION_ROUTES == {
            (op.method, op.path) for op in operations
        }
        assert _live_mcp_tools() == {op.tool for op in operations}
        assert {op.tool: TOOL_SCOPES[op.tool] for op in INVESTIGATION_OPERATIONS} == {
            op.tool: WRITE if op.mutates else READ for op in INVESTIGATION_OPERATIONS
        }
    finally:
        config.reset_settings()
