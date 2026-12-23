"""Card <-> GitHub issue sync (RFC-0019 Phase 6, §3.5, #302).

Every test here runs against a MOCKED GitHub — an ``httpx.MockTransport``
injected through the same ``action_transport_dep`` seam the intake dispatch
uses. Nothing in this file touches the network.

RFC-0020 phase 1 moved the board onto the fleet's ``GitProvider`` protocol, and
this module is **unchanged** by that — which is the strongest statement available
that Phase 6's contract survived the rewiring intact: the same assertions, over
the same GitHub REST calls, now travel through the protocol. The proof that the
contract is not GitHub-specific is next door in ``test_git_providers.py``.

Contract points covered:

* a card opens an issue and records the reference (card -> issue);
* a card carrying an ``issue_ref`` ADOPTS that issue — no POST, no duplicate
  (this is the guard the first mutation check weakens);
* an issue closed/renamed/relabelled on GitHub mirrors onto the card
  (issue -> card), so the board stops lying about work that moved;
* a genuine conflict — both sides edited — resolves GITHUB WINS on the mirrored
  fields while the card's planning fields survive untouched (this is the guard
  the second mutation check weakens);
* a GitHub outage is surfaced (``github_sync_error`` on the card, ``ok=False``,
  an audit entry) rather than swallowed — and never a 500;
* syncing twice is idempotent: one issue, one POST.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from cfactory import auth, card_ops, config, github_sync, mcp
from cfactory.access import CardAccess
from cfactory.app import audit_dep, cards_store_dep, create_app
from cfactory.audit import AuditStore
from cfactory.card_ops import AuditContext
from cfactory.cards import Card, CardCreate, CardStore, CardUpdate, IssueCreateTarget
from cfactory.config import Settings
from cfactory.git_connections import GitConnectionCreate, GitRepositoryCreate
from cfactory.github_sync import (
    DescriptionNotSavedError,
    IssueRef,
    maybe_push_description,
    sync_card,
)
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cfactory.api_deps import action_transport_dep  # isort: skip

#: A client-safe failure reason: a correlation id, and nothing that names
#: an internal host, path or library (CWE-209).
_REFERENCE_RE = re.compile(r"reference ([0-9a-f]{12})")


# Not a credential: a fake token so `sync_enabled` is on inside these tests.
_TEST_TOKEN = "test-github-token-not-a-credential"  # noqa: S105 — a fake, not a secret
_TEST_HMAC = "github-sync-test-hmac"
_WRITER = "writer-key"
_REPO = "acme/widgets"


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def audit(tmp_path):
    return AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret=_TEST_HMAC)


@pytest.fixture
def ctx(audit):
    return AuditContext(audit, "tester")


class FakeGitHub:
    """A stand-in issues API: records every call and answers from its own state."""

    def __init__(self, *, status_code: int = 200) -> None:
        self.status_code = status_code
        #: Per-method override, so a PATCH can fail after a good GET.
        self.fail: dict[str, int] = {}
        self.issue = {"number": 42, "title": "Widget throughput", "state": "open", "labels": []}
        self.posts: list[httpx.Request] = []
        self.gets: list[httpx.Request] = []
        self.patches: list[httpx.Request] = []
        #: Every method in arrival order, for "nothing was read after the write".
        self.methods: list[str] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.methods.append(request.method)
            if request.method == "POST":
                self.posts.append(request)
            elif request.method == "PATCH":
                self.patches.append(request)
            else:
                self.gets.append(request)
            status = self.fail.get(request.method, self.status_code)
            if status != 200:
                return httpx.Response(status, json={"message": "boom on gh-internal.test"})
            if request.method == "PATCH":
                self.issue = {**self.issue, "body": json.loads(request.content)["body"]}
            # Only an issue-creation POST: the factory dispatch POSTs through the
            # same transport and must not be mistaken for an issue.
            if request.method == "POST" and request.url.path.endswith("/issues"):
                self.issue = {**self.issue, "body": json.loads(request.content).get("body")}
            if request.method == "GET" and request.url.path.endswith("/issues"):
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=self.issue)

        return httpx.MockTransport(handler)


@pytest.fixture
def github():
    return FakeGitHub()


@pytest.fixture
def settings():
    return Settings(github_token=_TEST_TOKEN, github_repo=_REPO, github_api_url="https://gh.test")


@pytest.fixture(autouse=True)
def _synced(monkeypatch, settings):
    """Every test in this module runs with GitHub sync CONFIGURED — the module is
    about what sync does, and the unconfigured posture has its own test that
    re-patches this. Autouse so no test has to remember to ask for it."""
    monkeypatch.setattr(github_sync, "get_settings", lambda: settings)
    return settings


@pytest.fixture
def client(cards, audit, github, _synced, monkeypatch):
    """One TestClient serving BOTH surfaces over one pair of stores and one fake
    GitHub, so REST and MCP can be compared directly (RFC-0019 §3.3). MCP
    resolves its own collaborators, so its seams are patched rather than
    overridden."""
    monkeypatch.setattr(mcp, "cards_store_dep", lambda _tenant=None: cards)
    monkeypatch.setattr(mcp, "get_audit_store", lambda: audit)
    monkeypatch.setattr(mcp, "action_transport_dep", github.transport)
    monkeypatch.delenv("CFACTORY_MCP_SECRET", raising=False)
    config.reset_settings()
    auth.set_keys({_WRITER: {"read", "write"}})

    app = create_app()
    app.dependency_overrides[cards_store_dep] = lambda: cards
    app.dependency_overrides[audit_dep] = lambda: audit
    app.dependency_overrides[action_transport_dep] = github.transport
    yield TestClient(app, headers={"Authorization": f"Bearer {_WRITER}"})
    auth.reset_keystore()


def _make(cards, ctx, github, **fields):
    """A card created with the GitHub hook wired to the fake."""
    data = {"title": "Widget throughput", "acceptance_criteria": ["p99 < 100ms"], **fields}
    return card_ops.create_card(cards, ctx, CardCreate(**data), transport=github.transport())


# ── issue_ref parsing (it lands in a URL path, so it is a trust boundary) ────


@pytest.mark.parametrize(
    "text",
    ["acme/widgets#42", " acme/widgets#42 ", "a.b-c/d_e#1"],
)
def test_issue_ref_round_trips(text):
    ref = IssueRef.parse(text)
    assert ref is not None
    assert str(ref) == text.strip()


@pytest.mark.parametrize(
    "text",
    [None, "", "acme/widgets", "42", "../../etc#1", "https://github.com/acme/widgets/issues/1"],
)
def test_malformed_issue_ref_is_rejected(text):
    assert IssueRef.parse(text) is None


# ── card -> issue ────────────────────────────────────────────────────────────


def test_ready_card_opens_an_issue_and_records_it(cards, ctx, github):
    card = _make(cards, ctx, github, status="ready")

    assert len(github.posts) == 1
    assert github.posts[0].url.path == f"/repos/{_REPO}/issues"
    assert card.issue_ref == f"{_REPO}#42"
    assert card.issue_state == "open"
    assert card.github_sync_error is None


def test_a_new_issue_body_carries_the_description(cards, ctx, github):
    """CFactory#585 D2: marker, then the description, then the criteria — and the
    card comes back holding exactly the body the host saved."""
    card = _make(cards, ctx, github, status="ready", description="## Why\n\nIt is slow.")

    body = json.loads(github.posts[0].content)["body"]
    marker, body = body.split("\n", 1)
    assert github_sync.issue_create_markers(marker)
    assert body.startswith(f"_Planned on the CFactory board as `{card.card_key}`._\n\n## Why")
    assert "It is slow." in body
    assert body.index("It is slow.") < body.index("- [ ] p99 < 100ms")
    assert card.description == body
    updated = _update(cards, ctx, github, card, description="edited brief")
    assert updated.description == "edited brief"
    assert github.issue["body"] == marker + "\nedited brief"


def test_a_new_issue_body_without_a_description_is_unchanged(cards, ctx, github):
    card = _make(cards, ctx, github, status="ready")

    marker, body = json.loads(github.posts[0].content)["body"].split("\n", 1)
    assert github_sync.issue_create_markers(marker)
    assert body == (
        f"_Planned on the CFactory board as `{card.card_key}`._\n"
        "\n## Acceptance Criteria\n\n- [ ] p99 < 100ms"
    )


def test_a_backlog_card_opens_nothing(cards, ctx, github):
    """Planning stays private until it is ready — GitHub is where work lives."""
    card = _make(cards, ctx, github, status="backlog")

    assert github.posts == []
    assert card.issue_ref is None


def test_sync_is_off_when_unconfigured(cards, ctx, github, monkeypatch):
    """No token = no network call, whatever the card does. The default posture."""
    monkeypatch.setattr(github_sync, "get_settings", Settings)

    card = _make(cards, ctx, github, status="ready")

    assert github.posts == [] and github.gets == []
    assert card.issue_ref is None


# ── adoption + idempotency ───────────────────────────────────────────────────


def test_adopting_an_existing_issue_creates_no_duplicate(cards, ctx, github):
    """The card names an issue somebody already filed: adopt it, never POST."""
    card = _make(cards, ctx, github, status="ready", issue_ref="acme/widgets#7")

    assert github.posts == []
    assert [r.url.path for r in github.gets] == ["/repos/acme/widgets/issues/7"]
    assert card.issue_ref == "acme/widgets#7"


def test_syncing_twice_opens_one_issue(cards, ctx, github):
    """Idempotency: issue_ref non-NULL means 'already has an issue', so the
    second sync adopts and mirrors instead of filing a duplicate."""
    card = _make(cards, ctx, github, status="ready")
    first = card.issue_ref

    card_ops.sync_card_github(cards, ctx, card.card_key, transport=github.transport())
    card_ops.sync_card_github(cards, ctx, card.card_key, transport=github.transport())

    assert len(github.posts) == 1, "a re-sync must not open a second issue"
    assert cards.get(card.card_key).issue_ref == first


# ── issue -> card mirroring ──────────────────────────────────────────────────


def test_closing_the_issue_on_github_moves_the_card_to_done(cards, ctx, github):
    card = _make(cards, ctx, github, status="ready")
    github.issue |= {"state": "closed"}

    result = card_ops.sync_card_github(cards, ctx, card.card_key, transport=github.transport())

    assert result["card"]["status"] == "done"
    assert result["card"]["issue_state"] == "closed"


def test_title_and_labels_mirror_down_from_the_issue(cards, ctx, github):
    card = _make(cards, ctx, github, status="ready")
    github.issue |= {"title": "Renamed on GitHub", "labels": [{"name": "bug"}, {"name": "p1"}]}

    result = card_ops.sync_card_github(cards, ctx, card.card_key, transport=github.transport())

    assert result["card"]["title"] == "Renamed on GitHub"
    assert result["card"]["labels"] == ["bug", "p1"]


# ── conflict resolution: GitHub wins (RFC-0019 §3.5) ─────────────────────────


def test_github_wins_when_both_sides_changed(cards, ctx, github):
    """The whole point of Phase 6.

    Both sides edited since the last sync: the planner renamed the card and
    called it done; GitHub says something else and the issue is still open.
    GitHub is the record of truth, so ITS values land — and the card's
    planning-only fields survive, because GitHub has no opinion on them.
    """
    card = _make(cards, ctx, github, status="ready", tier="medium", priority=3, milestone="v2")
    cards.update(
        card.card_key,
        {"title": "Local rename", "status": "done", "acceptance_criteria": ["local AC"]},
    )
    github.issue |= {"title": "GitHub rename", "state": "open", "labels": [{"name": "bug"}]}

    result = card_ops.sync_card_github(cards, ctx, card.card_key, transport=github.transport())
    after = result["card"]

    # Mirrored fields: GitHub's value, not the local one.
    assert after["title"] == "GitHub rename"
    assert after["labels"] == ["bug"]
    assert after["issue_state"] == "open"
    # Reopened upstream, so the board must stop claiming the work is finished.
    assert after["status"] == "in_progress"
    # Planning-only fields: the board's own, untouched by the sync.
    assert after["priority"] == 3
    assert after["tier"] == "medium"
    assert after["milestone"] == "v2"
    assert after["acceptance_criteria"] == ["local AC"]


def test_closed_issue_wins_over_a_card_still_in_progress(cards, ctx, github):
    card = _make(cards, ctx, github, status="ready")
    cards.update(card.card_key, {"status": "in_progress"})
    github.issue |= {"state": "closed"}

    result = card_ops.sync_card_github(cards, ctx, card.card_key, transport=github.transport())

    assert result["card"]["status"] == "done"


# ── failure is surfaced, never swallowed ─────────────────────────────────────


def test_github_failure_marks_the_card_and_reports_not_ok(cards, ctx):
    broken = FakeGitHub(status_code=500)
    card = _make(cards, ctx, broken, status="ready")

    assert card.issue_ref is None, "a failed sync must not claim an issue exists"
    assert _REFERENCE_RE.search(card.github_sync_error or "")


def test_github_outage_does_not_500_the_board(client, cards):
    """A transport-level outage on the explicit endpoint: 200 with ok=False."""

    def dead(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    card = cards.create(CardCreate(title="Widget throughput"))
    client.app.dependency_overrides[action_transport_dep] = lambda: httpx.MockTransport(dead)

    resp = client.post(f"/api/cards/{card.card_key}/sync-github")

    assert resp.status_code == 200
    assert resp.json()["sync"]["ok"] is False
    # CWE-209: the RESPONSE BODY carries the id, not what httpx wrote.
    assert _REFERENCE_RE.search(resp.json()["card"]["github_sync_error"])
    for leak in ("connection refused", "ConnectError", "Traceback"):
        assert leak not in resp.text


def test_a_failed_sync_is_audited_as_not_ok(cards, ctx, audit):
    """The audit chain records the failure — there is no gap where a sync was
    attempted and nothing was written."""
    broken = FakeGitHub(status_code=502)
    card = cards.create(CardCreate(title="Widget throughput"))

    card_ops.sync_card_github(cards, ctx, card.card_key, transport=broken.transport())

    assert [(e.kind, e.ok) for e in audit.list()] == [("sync_card_github", False)]


def test_sync_never_raises_even_on_a_nonsense_response(cards):
    """The never-raises contract, asserted at the module boundary."""
    garbage = httpx.MockTransport(lambda _r: httpx.Response(200, json={"no": "number"}))
    card = cards.create(CardCreate(title="Widget throughput"))

    result = sync_card(cards, card, transport=garbage)

    assert result["ok"] is False
    assert cards.get(card.card_key).github_sync_error


def test_a_recovered_sync_clears_the_error(cards, ctx):
    broken = FakeGitHub(status_code=500)
    card = _make(cards, ctx, broken, status="ready")
    assert card.github_sync_error
    cards.update(
        card.card_key, {"issue_create_started_at": datetime.now(UTC) - timedelta(seconds=121)}
    )

    healthy = FakeGitHub()
    result = card_ops.sync_card_github(cards, ctx, card.card_key, transport=healthy.transport())

    assert result["card"]["github_sync_error"] is None
    assert result["card"]["issue_ref"] == f"{_REPO}#42"
    assert len(healthy.posts) == 1
    assert [request.url.params["state"] for request in healthy.gets] == ["all"]
    assert broken.posts[0].content != healthy.posts[0].content


# ── both surfaces (RFC-0019 §3.3 — the parity law) ───────────────────────────


def test_rest_and_mcp_sync_the_same_way(client, cards, github):
    """The REST endpoint and the MCP tool are the same operation."""
    rest_card = cards.create(CardCreate(title="Widget throughput"))
    mcp_card = cards.create(CardCreate(title="Widget throughput"))

    rest = client.post(f"/api/cards/{rest_card.card_key}/sync-github").json()
    # A second card cannot adopt the SAME issue — RFC-0020 §3.6's unique
    # (tenant, issue_ref) index is what makes the import idempotent, and it
    # binds every writer, not only the importer. So the fake opens a fresh
    # issue for the second card, which is what a real host would do.
    github.issue = {**github.issue, "number": 43}
    mcp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "cfactory_sync_card_github",
                "arguments": {"card_key": mcp_card.card_key},
            },
        },
    ).json()

    assert rest["sync"]["ok"] is True and rest["sync"]["created"] is True
    assert '"ok": true' in mcp["result"]["content"][0]["text"]
    assert len(github.posts) == 2


def test_syncing_an_unknown_card_404s(client):
    assert client.post("/api/cards/FCT-999/sync-github").status_code == 404


def test_an_issue_ref_the_card_never_had_is_adopted_over_rest(client, cards, github):
    card = cards.create(CardCreate(title="Widget throughput"))

    client.patch(f"/api/cards/{card.card_key}", json={"issue_ref": "acme/widgets#9"})

    assert github.posts == []
    assert cards.get(card.card_key).issue_ref == "acme/widgets#9"


# ── card -> issue body, explicit and version-checked (CFactory#585) ──────────


def _linked(cards, ctx, github, body="old body", **fields):
    """A card that tracks issue 42 and has mirrored *body* as its description."""
    github.issue |= {"body": body}
    card = _make(cards, ctx, github, issue_ref=f"{_REPO}#42", **fields)
    assert card.description == (body or None)
    github.gets.clear()
    github.methods.clear()
    return card


def test_push_writes_the_body_and_returns_what_the_host_saved(cards, ctx, github):
    card = _linked(cards, ctx, github)

    result = maybe_push_description(cards, card, "new body", transport=github.transport())

    assert github.methods == ["GET", "PATCH"]
    assert [r.url.path for r in github.patches] == [f"/repos/{_REPO}/issues/42"]
    assert json.loads(github.patches[0].content) == {"body": "new body"}
    assert result == {"written": True, "description": "new body"}


def test_push_refuses_a_pull_request_from_the_same_snapshot(cards, ctx, github):
    card = _linked(cards, ctx, github)
    github.issue |= {"pull_request": {}}

    with pytest.raises(DescriptionNotSavedError) as refused:
        maybe_push_description(cards, card, "new body", transport=github.transport())

    assert refused.value.code == "description_not_saved"
    assert github.methods == ["GET"]


def test_push_of_the_body_the_host_already_has_writes_nothing(cards, ctx, github):
    card = _linked(cards, ctx, github)
    github.issue |= {"body": "edited on the host"}

    result = maybe_push_description(cards, card, "edited on the host", transport=github.transport())

    assert github.patches == []
    assert result == {"written": False, "description": "edited on the host"}


def test_push_treats_none_and_empty_as_the_same_body(cards, ctx, github):
    card = _linked(cards, ctx, github, body="")

    result = maybe_push_description(cards, card, None, transport=github.transport())

    assert github.patches == []
    assert result == {"written": False, "description": None}


def test_push_is_refused_when_the_host_body_changed(cards, ctx, github):
    card = _linked(cards, ctx, github)
    github.issue |= {"body": "edited on the host"}

    with pytest.raises(DescriptionNotSavedError) as refused:
        maybe_push_description(cards, card, "new body", transport=github.transport())

    assert refused.value.code == "description_conflict"
    assert github.patches == []


def test_a_failed_push_reports_a_reference_and_nothing_else(cards, ctx, github):
    card = _linked(cards, ctx, github)
    github.fail["PATCH"] = 500

    with pytest.raises(DescriptionNotSavedError) as failed:
        maybe_push_description(cards, card, "new body", transport=github.transport())

    assert failed.value.code == "description_not_saved"
    assert _REFERENCE_RE.search(failed.value.message)
    for leak in ("gh.test", "gh-internal.test", "500", "HTTPStatusError"):
        assert leak not in failed.value.message
    assert len(github.patches) == 1
    # A refusal leaves the card byte-identical: no github_sync_error either.
    assert cards.get(card.card_key).model_dump() == card.model_dump()


def test_push_is_not_an_event_without_an_issue_or_with_sync_off(cards, ctx, github, monkeypatch):
    unlinked = _make(cards, ctx, github, status="backlog")
    assert maybe_push_description(cards, unlinked, "x", transport=github.transport()) is None

    linked = _linked(cards, ctx, github)
    monkeypatch.setattr(github_sync, "get_settings", Settings)
    assert maybe_push_description(cards, linked, "x", transport=github.transport()) is None

    assert github.methods == []


# ── the same push, through the card write path (CFactory#585 step 5) ─────────


@pytest.fixture
def intake(monkeypatch):
    """The intake hook, observed directly: every card it was asked about."""
    seen: list[str] = []

    def recorder(_store, card, **_kw):
        seen.append(card.card_key)

    monkeypatch.setattr(card_ops, "maybe_dispatch", recorder)
    return seen


def _pushes(audit):
    return [e.ok for e in audit.list() if e.kind == "push_card_description"]


def _update(cards, ctx, github, card, **changes):
    return card_ops.update_card(
        cards, ctx, card.card_key, CardUpdate(**changes), transport=github.transport()
    )


def test_updating_a_linked_cards_description_writes_the_issue(cards, ctx, audit, github, intake):
    card = _linked(cards, ctx, github)
    intake.clear()

    updated = _update(cards, ctx, github, card, description="new body")

    assert len(github.patches) == 1
    assert json.loads(github.patches[0].content) == {"body": "new body"}
    assert updated.description == github.issue["body"] == "new body"
    assert _pushes(audit) == [True]
    assert intake == [card.card_key]


@pytest.mark.usefixtures("intake")
def test_a_description_the_issue_already_has_is_stored_without_a_write(cards, ctx, audit, github):
    card = _linked(cards, ctx, github)
    github.issue |= {"body": "edited on the host"}

    updated = _update(cards, ctx, github, card, description="edited on the host")

    assert github.patches == []
    assert updated.description == "edited on the host"
    assert _pushes(audit) == []


@pytest.mark.usefixtures("intake")
def test_a_null_description_clears_the_issue_body(cards, ctx, github):
    card = _linked(cards, ctx, github)

    updated = _update(cards, ctx, github, card, description=None)

    assert json.loads(github.patches[0].content) == {"body": ""}
    assert updated.description is None


def test_a_conflicting_description_refuses_the_whole_update(cards, ctx, audit, github, intake):
    card = _linked(cards, ctx, github, status="ready", tier="medium")
    intake.clear()
    github.issue |= {"body": "edited on the host"}
    before = cards.get(card.card_key).model_dump()

    with pytest.raises(DescriptionNotSavedError) as refused:
        _update(cards, ctx, github, card, description="new body", title="also new")

    assert refused.value.code == "description_conflict"
    assert github.patches == []
    # Nothing stored — not the description, not the title that rode along.
    assert cards.get(card.card_key).model_dump() == before
    assert intake == []
    assert _pushes(audit) == [False]
    assert "update_card" not in [e.kind for e in audit.list()]


def test_a_failed_issue_write_refuses_the_whole_update(cards, ctx, audit, github, intake):
    card = _linked(cards, ctx, github, status="ready", tier="medium")
    intake.clear()
    github.fail["PATCH"] = 502
    before = cards.get(card.card_key).model_dump()

    with pytest.raises(DescriptionNotSavedError) as failed:
        _update(cards, ctx, github, card, description="new body")

    assert failed.value.code == "description_not_saved"
    assert cards.get(card.card_key).model_dump() == before
    assert intake == []
    assert _pushes(audit) == [False]


@pytest.mark.usefixtures("intake")
@pytest.mark.parametrize(
    "link_change",
    [{"issue_ref": f"{_REPO}#43"}, {"issue_ref": None}, {"repository_id": 99}],
    ids=["re-point", "clear", "move"],
)
def test_a_description_cannot_travel_with_a_link_change(cards, ctx, audit, github, link_change):
    card = _linked(cards, ctx, github)
    before = cards.get(card.card_key).model_dump()
    entries = len(audit.list())

    with pytest.raises(DescriptionNotSavedError) as refused:
        _update(cards, ctx, github, card, description="new body", **link_change)

    assert refused.value.code == "description_conflict"
    assert github.methods == [], "neither the old nor the new issue may be called"
    assert cards.get(card.card_key).model_dump() == before
    assert len(audit.list()) == entries


@pytest.mark.usefixtures("intake")
def test_adopting_an_issue_with_a_description_is_refused(cards, ctx, github):
    card = _make(cards, ctx, github)  # unlinked
    before = cards.get(card.card_key).model_dump()

    with pytest.raises(DescriptionNotSavedError) as refused:
        _update(cards, ctx, github, card, description="new body", issue_ref=f"{_REPO}#42")

    assert refused.value.code == "description_conflict"
    assert github.methods == []
    assert cards.get(card.card_key).model_dump() == before


def test_a_store_failure_after_the_write_leaves_the_host_ahead_and_a_sync_heals_it(
    cards, ctx, github, intake, monkeypatch
):
    """D10: the host is never behind the card."""
    card = _linked(cards, ctx, github)
    intake.clear()

    def boom(*_a, **_kw):
        raise RuntimeError("database is gone")

    with monkeypatch.context() as broken:
        broken.setattr(cards, "update", boom)
        with pytest.raises(RuntimeError, match="database is gone"):
            _update(cards, ctx, github, card, description="new body")

    assert github.methods == ["GET", "PATCH"], "the mirror must not have run"
    assert intake == []
    assert cards.get(card.card_key).description == "old body"
    assert github.issue["body"] == "new body"

    card_ops.sync_card_github(cards, ctx, card.card_key, transport=github.transport())

    assert cards.get(card.card_key).description == "new body"


def test_creating_a_card_cannot_adopt_an_issue_and_bring_a_description(cards, ctx, audit, github):
    with pytest.raises(DescriptionNotSavedError) as refused:
        _make(cards, ctx, github, issue_ref=f"{_REPO}#42", description="mine")

    assert refused.value.code == "description_conflict"
    assert cards.list() == []
    assert github.methods == []
    assert audit.list() == []


def test_with_sync_off_an_adopting_card_keeps_its_local_description(
    cards, ctx, github, monkeypatch
):
    monkeypatch.setattr(github_sync, "get_settings", Settings)

    card = _make(cards, ctx, github, issue_ref=f"{_REPO}#42", description="mine")
    updated = _update(cards, ctx, github, card, description="mine too")

    assert card.description == "mine"
    assert updated.description == "mine too"
    assert github.methods == []


def test_rest_and_mcp_refuse_a_conflicting_description_the_same_way(client, cards, github):
    card = cards.create(
        CardCreate(title="Widget throughput", issue_ref=f"{_REPO}#42", description="old body")
    )
    github.issue |= {"body": "edited on the host"}

    rest = client.patch(f"/api/cards/{card.card_key}", json={"description": "new body"})
    mcp = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "cfactory_update_card",
                "arguments": {"card_key": card.card_key, "description": "new body"},
            },
        },
    ).json()
    created = client.post(
        "/api/cards",
        json={"title": "t", "issue_ref": f"{_REPO}#44", "description": "mine"},
    )

    assert rest.status_code == 409
    assert rest.json()["detail"]["reason"] == "description_conflict"
    assert rest.json()["detail"]["message"]
    tool = json.loads(mcp["result"]["content"][0]["text"])
    assert tool["reason"] == "description_conflict"
    assert tool["error"] == rest.json()["detail"]["message"]
    assert created.status_code == 409
    assert created.json()["detail"]["reason"] == "description_conflict"
    assert github.patches == []
    assert cards.get(card.card_key).description == "old body"


# ── a description edit while the issue create is unsettled (#644) ────────────


def _pin(cards: CardStore, card: Card, settings: Settings) -> dict[str, object]:
    """The fields a reservation writes: an unsettled create pinned to the card's target."""
    target = cards.git_target_for_card(card, settings)
    project = target.work_item_side.project
    assert project
    return {
        "issue_create_attempt": str(uuid4()),
        "issue_create_target": IssueCreateTarget.from_target(target, project).model_dump_json(),
        "issue_create_started_at": datetime.now(UTC),
    }


def _pending(cards: CardStore, settings: Settings) -> Card:
    card = cards.create(CardCreate(title="Widget throughput", description="old brief"))
    pending = cards.update(card.card_key, _pin(cards, card, settings))
    assert pending is not None
    return pending


def _age_create(cards: CardStore, card: Card) -> None:
    started_at = datetime.now(UTC) - timedelta(seconds=121)
    assert cards.update(card.card_key, {"issue_create_started_at": started_at}) is not None


def _stored(cards: CardStore, card: Card) -> Card:
    stored = cards.get(card.card_key)
    assert stored is not None
    return stored


def test_a_description_edit_during_an_unsettled_issue_create_is_refused(
    cards: CardStore, ctx: AuditContext
) -> None:
    """The issue exists with the old text and a sync will mirror it, so the edit is refused."""
    card = cards.create(CardCreate(title="Widget throughput", description="old brief"))
    body = ""
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal body
        methods.append(request.method)
        if request.method == "POST":
            body = json.loads(request.content)["body"]
            raise httpx.ReadError("response lost", request=request)  # the issue WAS created
        if request.method == "GET" and request.url.path.endswith("/issues"):
            found = [{"number": 17, "title": "Widget throughput", "body": body, "state": "open"}]
            return httpx.Response(200, json=found if body else [])
        return httpx.Response(500)

    transport = httpx.MockTransport(handler)
    assert not github_sync.sync_card(cards, card, transport=transport)["ok"]
    pending = _stored(cards, card)
    assert pending.issue_create_attempt and pending.issue_ref is None
    methods.clear()

    with pytest.raises(DescriptionNotSavedError) as refused:
        card_ops.update_card(
            cards, ctx, card.card_key, CardUpdate(description="new brief"), transport=transport
        )

    assert refused.value.code == "description_conflict"
    assert "being created" in refused.value.message
    assert methods == []
    assert _stored(cards, card).description == "old brief"

    _age_create(cards, card)
    assert github_sync.sync_card(cards, _stored(cards, card), transport=transport)["ok"]
    recovered = _stored(cards, card)
    assert recovered.issue_ref == f"{_REPO}#17"
    assert "old brief" in (recovered.description or "")


def test_rest_and_mcp_refuse_a_description_edit_during_an_issue_create(
    client: TestClient, cards: CardStore, github: FakeGitHub, settings: Settings
) -> None:
    card = _pending(cards, settings)

    rest = client.patch(
        f"/api/cards/{card.card_key}", json={"description": "new brief", "priority": 3}
    )
    mcp_answer = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "cfactory_update_card",
                "arguments": {"card_key": card.card_key, "description": "new brief"},
            },
        },
    ).json()

    assert rest.status_code == 409
    detail = rest.json()["detail"]
    assert detail["reason"] == "description_conflict"
    assert detail["message"]
    assert json.loads(mcp_answer["result"]["content"][0]["text"]) == {
        "error": detail["message"],
        "reason": "description_conflict",
    }
    assert github.methods == []
    stored = _stored(cards, card)
    assert (stored.description, stored.priority) == ("old brief", card.priority)


def test_an_issue_create_that_starts_mid_update_refuses_the_description(
    cards: CardStore,
    ctx: AuditContext,
    github: FakeGitHub,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    card = cards.create(CardCreate(title="Widget throughput", description="old brief"))
    update = cards.update

    def raced(key: str, fields: dict[str, object], **kwargs: object) -> Card | None:
        if "expected" in kwargs:
            update(key, _pin(cards, card, settings))
        return update(key, fields, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cards, "update", raced)
    with pytest.raises(DescriptionNotSavedError) as refused:
        _update(cards, ctx, github, card, description="new brief")

    assert refused.value.code == "description_conflict"
    assert "being created" in refused.value.message
    assert _stored(cards, card).description == "old brief"


def test_other_edits_pass_during_an_unsettled_issue_create(
    cards: CardStore, ctx: AuditContext, github: FakeGitHub, settings: Settings
) -> None:
    card = _pending(cards, settings)

    updated = _update(cards, ctx, github, card, description="old brief", priority=3)

    assert (updated.description, updated.priority) == ("old brief", 3)
    assert github.posts == []


@pytest.mark.parametrize("case", ["gitlab", "sync-off", "target-changed"])
def test_a_description_edit_is_kept_where_the_create_cannot_be_recovered(  # noqa: PLR0913 — fixtures
    cards: CardStore,
    ctx: AuditContext,
    github: FakeGitHub,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """Nothing recovers such a create, so nothing overwrites the edit and none is refused."""
    if case == "gitlab":
        now = Settings(
            git_provider="gitlab",
            github_repo=_REPO,
            git_provider_token=_TEST_TOKEN,
        )
        card = _pending(cards, now)
    elif case == "sync-off":
        card = _pending(cards, settings)
        now = Settings(github_repo=_REPO, github_api_url="https://gh.test")
    else:  # the pinned host no longer matches: the lookup raises GitConfigError
        card = _pending(cards, settings)
        now = Settings(
            github_token=_TEST_TOKEN, github_repo=_REPO, github_api_url="https://moved.test"
        )
    monkeypatch.setattr(github_sync, "get_settings", lambda: now)

    updated = _update(cards, ctx, github, card, description="new brief")
    assert updated.description == "new brief"

    _age_create(cards, card)
    result = github_sync.sync_card(cards, _stored(cards, card), transport=github.transport())

    assert not result["ok"]
    assert github.methods == []
    kept = _stored(cards, card)
    assert kept.issue_create_attempt == card.issue_create_attempt
    assert (kept.issue_ref, kept.description) == (None, "new brief")


@pytest.mark.parametrize("written", [True, False], ids=["issue-written", "issue-read"])
def test_concurrent_card_change_does_not_repeat_description_push(
    cards, ctx, github, monkeypatch, written
):
    card = _linked(cards, ctx, github)
    update = cards.update

    if not written:
        github.issue["body"] = "new body"

    def raced(key, fields, **kwargs):
        if "expected" in kwargs:
            update(key, {"priority": 7})
        return update(key, fields, **kwargs)

    monkeypatch.setattr(cards, "update", raced)
    with pytest.raises(DescriptionNotSavedError) as refused:
        _update(cards, ctx, github, card, description="new body")
    assert refused.value.code == "description_conflict"
    assert ("already written" in refused.value.message) == written
    assert "retry" in refused.value.message
    assert github.methods == (["GET", "PATCH"] if written else ["GET"])
    assert cards.get(card.card_key).description == "old body"


@pytest.mark.parametrize("linked", [True, False], ids=["sync-off", "unlinked"])
def test_concurrent_local_description_update(cards, ctx, github, monkeypatch, linked):
    if linked:
        monkeypatch.setattr(github_sync, "get_settings", Settings)
    card = _make(cards, ctx, github, issue_ref=f"{_REPO}#42" if linked else None)
    update = cards.update

    def raced(key, fields, **kwargs):
        if "expected" in kwargs:
            update(key, {"priority": 7})
        return update(key, fields, **kwargs)

    monkeypatch.setattr(cards, "update", raced)
    updated = _update(cards, ctx, github, card, description="new brief")
    assert updated.description == "new brief"
    assert updated.priority == 7
    assert github.methods == []


def test_card_deleted_after_issue_write(cards, ctx, github, monkeypatch):
    card = _linked(cards, ctx, github)
    update = cards.update

    def raced(key, fields, **kwargs):
        if "expected" in kwargs:
            deleted = cards.delete(key)
            assert deleted
        return update(key, fields, **kwargs)

    monkeypatch.setattr(cards, "update", raced)
    with pytest.raises(card_ops.CardNotFoundError):
        _update(cards, ctx, github, card, description="new body")
    assert github.methods == ["GET", "PATCH"]


@pytest.mark.parametrize(
    ("access", "repository_project", "changes", "allowed"),
    [
        (CardAccess(mode="grants", roles={"A": "member"}), "B", {}, False),
        (CardAccess(mode="grants", roles={"A": "member"}), "B", {"status": "done"}, False),
        (CardAccess(mode="grants", roles={"A": "member"}), "B", {"issue_ref": None}, False),
        (CardAccess(mode="grants", roles={"A": "member"}), "A", {}, True),
        (CardAccess(mode="tenant"), "B", {}, True),
    ],
    ids=["denied", "denied-done", "denied-before-link-conflict", "member", "legacy-tenant"],
)
def test_description_repository_authorization(  # noqa: PLR0913 — fixtures and authorization cases
    cards, ctx, github, access, repository_project, changes, allowed
):
    connection = cards.create_connection(
        GitConnectionCreate(provider="github", base_url="https://gh.test")
    )
    repository = cards.create_repository(
        connection.id, GitRepositoryCreate(project=_REPO, aifactory_project_id=repository_project)
    )
    card = cards.create(
        CardCreate(title="work", repository_id=repository.id, issue_ref=f"{_REPO}#42"),
        project_id="A",
    )

    before = cards.get(card.card_key)

    def write():
        return card_ops.update_card(
            cards,
            ctx,
            card.card_key,
            CardUpdate(description="new brief", **changes),
            access=access,
            transport=github.transport(),
        )

    if allowed:
        written = write()
        assert written.description == "new brief"
        assert [r.url.path for r in github.patches] == [f"/repos/{_REPO}/issues/42"]
    else:
        with pytest.raises(HTTPException) as denied:
            write()
        assert denied.value.status_code in (403, 404)
        assert github.methods == []
        assert cards.get(card.card_key) == before
