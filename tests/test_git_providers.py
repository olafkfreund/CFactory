"""The board is genuinely provider-agnostic (RFC-0020 phase 1).

``test_github_sync.py`` proves the Phase 6 contract still holds; it passes
unmodified through the protocol, which is itself the point. This module proves
the other half: that the contract is not GitHub's. The same board code is pointed
at **GitLab** and must behave identically while the host underneath differs in
every way that could leak:

* the identifier is an IID, not the issue's ``id`` — a card must record ``#7``
  (the IID) and never ``#901`` (the row id GitLab also sends);
* the state vocabulary is ``opened``/``closed``, not ``open``/``closed``;
* labels arrive as flat strings, not ``{"name": ...}`` objects;
* the API is ``/api/v4/projects/{urlencoded}/issues``, not ``/repos/...``.

None of that reaches card logic — the canonical provider normalises it — and
these tests fail if any of it starts to.

Everything runs against a MOCKED provider: the GitLab tests drive the REAL
vendored ``GitLabProvider`` (so its request-building and parsing are under test)
with only its HTTP client swapped for an ``httpx.MockTransport``. Nothing here
touches the network.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
from hashlib import sha256

import httpx
import pytest
from cfactory import card_ops, github_sync
from cfactory.card_ops import AuditContext
from cfactory.cards import CardCreate, CardStore, CardUpdate
from cfactory.config import Settings
from cfactory.git_config import target_from_settings
from cfactory.git_providers import (
    SUPPORTED_PROVIDERS,
    GitHubNotesConflictError,
    GitHubNotesError,
    HttpGitHubProvider,
    IssueProvider,
    add_issue_comment,
    build_provider,
    run_sync,
    update_issue_body,
)
from runners.github.providers.azure_devops_provider import AzureDevOpsProvider
from runners.github.providers.gitlab_provider import GitLabProvider
from runners.github.providers.protocol import ProviderType

from cfactory.audit import AuditStore  # isort: skip

# Not a credential: a fake token so `sync_enabled` is on inside these tests.
_TEST_TOKEN = "test-gitlab-token-not-a-credential"  # noqa: S105 — a fake, not a secret
_PROJECT = "acme/widgets"
# GitLab sends BOTH: `iid` is what a human and a URL name the issue by, `id` is a
# global row id. Picking the wrong one is the classic provider leak, so they are
# deliberately different here.
_IID = 7
_ROW_ID = 901


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def ctx(tmp_path):
    return AuditContext(
        AuditStore(f"sqlite:///{tmp_path / 'audit.db'}", hmac_secret="git-providers-test-hmac"),  # noqa: S106 — a test fixture, not a secret
        "tester",
    )


class FakeGitLab:
    """A stand-in GitLab issues API, speaking GitLab's own JSON."""

    def __init__(self, *, status_code: int = 200) -> None:
        self.status_code = status_code
        self.issue: dict[str, object] = {
            "id": _ROW_ID,
            "iid": _IID,
            "title": "Widget throughput",
            "description": "",
            "state": "opened",
            "labels": [],
            "web_url": f"https://gitlab.test/{_PROJECT}/-/issues/{_IID}",
        }
        self.posts: list[httpx.Request] = []
        self.gets: list[httpx.Request] = []
        self.puts: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            self.posts.append(request)
        elif request.method == "PUT":
            self.puts.append(request)
        else:
            self.gets.append(request)
        if self.status_code != 200:
            return httpx.Response(self.status_code, json={"message": "boom"})
        if request.method == "PUT":
            self.issue = {**self.issue, "description": json.loads(request.content)["description"]}
        return httpx.Response(200, json=self.issue)


@pytest.fixture
def gitlab(monkeypatch):
    """The real vendored GitLabProvider with only its socket faked.

    Patching ``_client`` rather than passing a transport is deliberate: the
    canonical provider constructs its own ``AsyncClient`` and we do not edit
    vendored code to add a seam. Everything above the socket — URL building,
    project-path encoding, response parsing — is the code under test.
    """
    fake = FakeGitLab()

    def _client(self: GitLabProvider) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url="https://gitlab.test",
            headers=self._headers,
            transport=httpx.MockTransport(fake.handler),
        )

    monkeypatch.setattr(GitLabProvider, "_client", _client)
    return fake


@pytest.fixture
def settings():
    return Settings(
        git_provider="gitlab",
        git_provider_token=_TEST_TOKEN,
        git_provider_url="https://gitlab.test",
        github_repo=_PROJECT,
    )


@pytest.fixture(autouse=True)
def _synced(monkeypatch, settings):
    monkeypatch.setattr(github_sync, "get_settings", lambda: settings)
    return settings


#: The client-safe shape a failure reason must have: a correlation id and
#: nothing else identifying. ``error_reference`` mints the 12 hex chars.
_REFERENCE_RE = re.compile(r"reference ([0-9a-f]{12})")


def _make(cards, ctx, **fields):
    data = {"title": "Widget throughput", "acceptance_criteria": ["p99 < 100ms"], **fields}
    return card_ops.create_card(cards, ctx, CardCreate(**data))


def _target(settings: Settings):
    """The git target a deployment's ENVIRONMENT describes.

    Since RFC-0020 §3.3 ``build_provider`` takes the resolved TENANT git config,
    not ``Settings`` — which is the point of the phase. These selection tests are
    about the provider layer rather than about where the config came from, so
    they hand it the environment-derived target directly.
    """
    return target_from_settings(settings)


# ── provider selection (config, not code) ────────────────────────────────────


def test_github_is_the_default_so_existing_deploys_are_unchanged():
    """A deploy that only ever set CFACTORY_GITHUB_TOKEN keeps the Phase 6 path."""
    provider = build_provider(_target(Settings(github_token=_TEST_TOKEN)), _PROJECT)

    assert isinstance(provider, HttpGitHubProvider)
    assert provider.provider_type is ProviderType.GITHUB
    assert provider.repo == _PROJECT


@pytest.mark.parametrize(
    ("kind", "expected"),
    [("gitlab", GitLabProvider), ("GitLab", GitLabProvider), ("github", HttpGitHubProvider)],
)
def test_the_provider_type_is_selectable_by_config(kind, expected):
    provider = build_provider(
        _target(Settings(git_provider=kind, git_provider_token=_TEST_TOKEN)), _PROJECT
    )

    assert isinstance(provider, expected)


def test_azure_devops_gets_its_three_part_path():
    provider = build_provider(
        _target(Settings(git_provider="azure_devops", git_provider_token=_TEST_TOKEN)),
        "contoso/payments/widgets",
    )

    assert isinstance(provider, AzureDevOpsProvider)
    assert (provider._org, provider._proj, provider.repo) == ("contoso", "payments", "widgets")


def test_an_unaddressable_azure_path_is_a_config_error_not_a_bad_call():
    with pytest.raises(ValueError, match="organization/project/repo"):
        build_provider(
            _target(Settings(git_provider="azure_devops", git_provider_token=_TEST_TOKEN)),
            _PROJECT,
        )


def test_an_unknown_provider_is_rejected():
    with pytest.raises(ValueError, match="unknown git provider"):
        build_provider(
            _target(Settings(git_provider="bitbucket", git_provider_token=_TEST_TOKEN)), _PROJECT
        )
    assert "bitbucket" not in SUPPORTED_PROVIDERS


def test_gitlab_mounted_base_url_normalises_and_keeps_mount_in_requests_and_notes(monkeypatch):
    for raw in ("https://gitlab.test/mount/api/v4", "https://gitlab.test/mount/"):
        p = build_provider(
            _target(
                Settings(
                    git_provider="gitlab",
                    git_provider_token=_TEST_TOKEN,
                    git_provider_url=raw,
                )
            ),
            "g/r",
        )
        assert isinstance(p, GitLabProvider)
        assert p._base_url == "https://gitlab.test/mount"

    default_p = build_provider(
        _target(Settings(git_provider="gitlab", git_provider_token=_TEST_TOKEN)),
        "g/r",
    )
    assert isinstance(default_p, GitLabProvider)
    assert default_p._base_url == "https://gitlab.com"

    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "id": 42,
                    "body": "looks good",
                    "author": {"username": "alice"},
                    "created_at": "2026-12-01T00:00:00Z",
                    "updated_at": "2026-12-01T00:00:00Z",
                }
            ],
        )

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda self: httpx.AsyncClient(
            base_url=self._base_url, headers=self._headers, transport=transport
        ),
    )
    provider = build_provider(
        _target(
            Settings(
                git_provider="gitlab",
                git_provider_token=_TEST_TOKEN,
                git_provider_url="https://gitlab.test/mount/api/v4",
            )
        ),
        "g/r",
    )
    comments = run_sync(provider.fetch_comments(7))
    assert len(requests) == 1
    assert requests[0].url.raw_path.split(b"?")[0] == b"/mount/api/v4/projects/g%2Fr/issues/7/notes"
    assert len(comments) == 1
    assert comments[0].url == "https://gitlab.test/mount/g/r/-/issues/7#note_42"


def test_every_selectable_provider_satisfies_the_board_protocol():
    """The segregation is checked, not assumed: what the board asks of a provider
    is a subset of what the canonical protocol already promises."""
    for kind in SUPPORTED_PROVIDERS:
        project = "org/project/repo" if kind == "azure_devops" else _PROJECT
        settings = Settings(git_provider=kind, git_provider_token=_TEST_TOKEN)
        assert isinstance(build_provider(_target(settings), project), IssueProvider), kind


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (
            "github",
            [
                ("PATCH", b"/repos/acme/widgets/issues/7", {"state": "closed"}),
                ("PATCH", b"/repos/acme/widgets/issues/7", {"state": "open"}),
            ],
        ),
        (
            "gitlab",
            [
                ("PUT", b"/api/v4/projects/acme%2Fwidgets/issues/7", {"state_event": "close"}),
                ("PUT", b"/api/v4/projects/acme%2Fwidgets/issues/7", {"state_event": "reopen"}),
            ],
        ),
    ],
)
@pytest.mark.parametrize("status_code", [200, 403, None], ids=["ok", "rejected", "transport-error"])
def test_issue_state_requests(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    expected: list[tuple[str, bytes, dict[str, str]]],
    status_code: int | None,
) -> None:
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if status_code is None:
            raise httpx.ConnectError("connection failed", request=request)
        return httpx.Response(status_code)

    transport = httpx.MockTransport(record)
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda self: httpx.AsyncClient(
            base_url=self._base_url, headers=self._headers, transport=transport
        ),
    )
    provider = build_provider(
        _target(Settings(git_provider=kind, git_provider_token=_TEST_TOKEN)),
        _PROJECT,
        transport=transport,
    )
    for change_state in (provider.close_issue, provider.reopen_issue):
        with pytest.raises(ValueError):
            run_sync(change_state("not-an-issue-number"))
        if kind == "gitlab" and status_code is None:
            with pytest.raises(httpx.ConnectError, match="connection failed"):
                run_sync(change_state(str(_IID)))
        else:
            assert run_sync(change_state(str(_IID))) is (status_code == 200)

    assert [(r.method, r.url.raw_path, json.loads(r.content)) for r in requests] == expected


# ── the explicit opt-in survives the rewiring (RFC-0019 §3.5) ────────────────


@pytest.mark.parametrize("ambient", ["GITHUB_TOKEN", "GH_TOKEN"])
def test_an_ambient_gh_login_does_not_switch_issue_writing_on(monkeypatch, ambient):
    """The credential that opens issues in someone's repo must be *chosen*.

    ``gh auth login`` leaves these in the environment of every developer machine
    and CI runner; inheriting one would turn the board's issue-writing on by
    accident, which is exactly what happened the first time this was wired.
    """
    monkeypatch.setenv(ambient, "ambient-not-ours")
    monkeypatch.delenv("CFACTORY_GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("CFACTORY_GIT_PROVIDER_TOKEN", raising=False)

    assert github_sync.sync_enabled(_target(Settings())) is False


def test_either_token_setting_switches_it_on():
    """The deployment credential still switches sync on for a tenant that has
    stored none of its own — RFC-0020 §3.4 adds a per-tenant credential, it does
    not retire the environment one out from under an existing deploy."""
    assert github_sync.sync_enabled(_target(Settings(github_token=_TEST_TOKEN))) is True
    assert github_sync.sync_enabled(_target(Settings(git_provider_token=_TEST_TOKEN))) is True


# ── card -> GitLab issue ─────────────────────────────────────────────────────


def test_a_ready_card_opens_a_gitlab_issue(cards, ctx, gitlab):
    card = _make(cards, ctx, status="ready")

    assert len(gitlab.posts) == 1
    # GitLab addresses a project by URL-encoded path, not by GitHub's /repos/.
    assert gitlab.posts[0].url.raw_path == b"/api/v4/projects/acme%2Fwidgets/issues"
    assert card.github_sync_error is None


def test_the_card_records_the_iid_not_the_row_id(cards, ctx, gitlab):
    """The identifier leak this whole layer exists to prevent."""
    card = _make(cards, ctx, status="ready")

    assert len(gitlab.posts) == 1
    assert card.issue_ref == f"{_PROJECT}#{_IID}"
    assert str(_ROW_ID) not in (card.issue_ref or "")


def test_gitlabs_state_vocabulary_does_not_reach_the_card(cards, ctx, gitlab):
    """GitLab says "opened"; the board's vocabulary is open/closed, and the card
    stays in the planning column the planner put it in."""
    card = _make(cards, ctx, status="ready")

    assert gitlab.issue["state"] == "opened"  # what the host said ...
    assert card.issue_state == "open"  # ... and what the board records.
    assert card.status == "ready"


def test_the_issue_is_opened_without_labels(cards, ctx, gitlab):
    """RFC-0011's factory:<tier> intake triggers on a label, and the card is
    already being dispatched — a labelled issue would build it a second time.
    Provider-independent: the GitLab path must not sneak labels in either."""
    _make(cards, ctx, status="ready")

    assert "labels" not in json.loads(gitlab.posts[0].content)


# ── issue body update (CFactory#585) ─────────────────────────────────────────


def test_gitlab_body_update_puts_the_description_to_the_iid(gitlab, settings):
    provider = build_provider(_target(settings), _PROJECT)

    saved = run_sync(update_issue_body(provider, str(_IID), "new brief"))

    assert [r.url.raw_path for r in gitlab.puts] == [
        f"/api/v4/projects/acme%2Fwidgets/issues/{_IID}".encode()
    ]
    assert json.loads(gitlab.puts[0].content) == {"description": "new brief"}
    assert saved.body == "new brief"
    assert saved.number == str(_IID)
    assert gitlab.gets == [] and gitlab.posts == []


def test_github_body_update_patches_the_issue_body():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)["body"] if request.method == "PATCH" else "old"
        return httpx.Response(
            200, json={"number": 7, "title": "t", "state": "open", "labels": [], "body": body}
        )

    provider = HttpGitHubProvider(_PROJECT, _TEST_TOKEN, _transport=httpx.MockTransport(handler))

    saved = run_sync(update_issue_body(provider, "7", "new brief"))

    path = f"/repos/{_PROJECT}/issues/7"
    assert [(r.method, r.url.path) for r in seen] == [("GET", path), ("PATCH", path)]
    assert json.loads(seen[1].content) == {"body": "new brief"}
    assert saved.body == "new brief"


def test_github_body_update_refuses_a_pull_request():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        return httpx.Response(
            200,
            json={"number": 7, "title": "t", "state": "open", "labels": [], "pull_request": {}},
        )

    provider = HttpGitHubProvider(_PROJECT, _TEST_TOKEN, _transport=httpx.MockTransport(handler))

    with pytest.raises(ValueError, match="pull request"):
        run_sync(update_issue_body(provider, "7", "x"))
    assert seen == ["GET"]


def test_a_host_without_a_body_update_says_so():
    ado = build_provider(
        _target(Settings(git_provider="azure_devops", git_provider_token=_TEST_TOKEN)),
        "org/proj/repo",
    )

    with pytest.raises(NotImplementedError, match="azure_devops"):
        run_sync(update_issue_body(ado, "7", "x"))


def test_a_gitlab_cards_description_is_put_to_its_issue(cards, ctx, gitlab):
    card = _make(cards, ctx, status="ready")

    updated = card_ops.update_card(
        cards, ctx, card.card_key, CardUpdate(description="new brief")
    )

    assert len(gitlab.puts) == 1
    assert json.loads(gitlab.puts[0].content) == {"description": "new brief"}
    assert updated.description == "new brief"


def test_a_stale_gitlab_body_is_a_conflict_and_nothing_is_put(cards, ctx, gitlab):
    card = _make(cards, ctx, status="ready")
    gitlab.issue["description"] = "edited in GitLab"

    with pytest.raises(github_sync.DescriptionNotSavedError) as refused:
        card_ops.update_card(cards, ctx, card.card_key, CardUpdate(description="new brief"))

    assert refused.value.code == "description_conflict"
    assert gitlab.puts == []


def test_a_backlog_card_opens_nothing(cards, ctx, gitlab):
    card = _make(cards, ctx, status="backlog")

    assert gitlab.posts == []
    assert card.issue_ref is None


# ── GitLab issue -> card ─────────────────────────────────────────────────────


def test_closing_the_issue_in_gitlab_moves_the_card_to_done(cards, ctx, gitlab):
    card = _make(cards, ctx, status="ready")
    gitlab.issue |= {"state": "closed"}

    result = card_ops.sync_card_github(cards, ctx, card.card_key)

    assert result["card"]["status"] == "done"
    assert result["card"]["issue_state"] == "closed"


def test_gitlab_flat_labels_mirror_down(cards, ctx, gitlab):
    """GitLab sends ["bug"], GitHub sends [{"name": "bug"}] — the card gets the
    same thing from both."""
    card = _make(cards, ctx, status="ready")
    gitlab.issue |= {"title": "Renamed in GitLab", "labels": ["bug", "p1"]}

    result = card_ops.sync_card_github(cards, ctx, card.card_key)

    assert result["card"]["title"] == "Renamed in GitLab"
    assert result["card"]["labels"] == ["bug", "p1"]


def test_the_provider_wins_on_gitlab_too(cards, ctx, gitlab):
    """Phase 6's conflict rule, unchanged, on a host that is not GitHub."""
    card = _make(cards, ctx, status="ready", tier="medium", priority=3, milestone="v2")
    cards.update(
        card.card_key,
        {"title": "Local rename", "status": "done", "acceptance_criteria": ["local AC"]},
    )
    gitlab.issue |= {"title": "GitLab rename", "state": "opened", "labels": ["bug"]}

    after = card_ops.sync_card_github(cards, ctx, card.card_key)["card"]

    # Mirrored fields: the provider's value, not the local one.
    assert after["title"] == "GitLab rename"
    assert after["labels"] == ["bug"]
    assert after["issue_state"] == "open"
    # Reopened upstream, so the board must stop claiming the work is finished.
    assert after["status"] == "in_progress"
    # Planning-only fields: the board's own, untouched by the sync.
    assert after["priority"] == 3
    assert after["tier"] == "medium"
    assert after["milestone"] == "v2"
    assert after["acceptance_criteria"] == ["local AC"]


def test_syncing_twice_opens_one_gitlab_issue(cards, ctx, gitlab):
    """Idempotency is a property of the board, not of the host: issue_ref
    non-NULL means 'already has an issue' whoever hosts it."""
    card = _make(cards, ctx, status="ready")

    card_ops.sync_card_github(cards, ctx, card.card_key)
    card_ops.sync_card_github(cards, ctx, card.card_key)

    assert len(gitlab.posts) == 1, "a re-sync must not open a second issue"
    assert cards.get(card.card_key).issue_ref == f"{_PROJECT}#{_IID}"


# ── failure stays fail-safe behind the protocol ──────────────────────────────


def test_a_gitlab_outage_is_surfaced_not_swallowed(cards, ctx, monkeypatch):
    outage = FakeGitLab(status_code=500)
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://gitlab.test", transport=httpx.MockTransport(outage.handler)
        ),
    )

    card = _make(cards, ctx, status="ready")

    assert card.issue_ref is None, "a failed sync must not claim an issue exists"
    # Surfaced, but as a correlation id — not as the provider's own error text.
    # That text reaches an API response and names internal hosts, paths and
    # library versions (CWE-209 / py/stack-trace-exposure). The detail is in the
    # log under this same id; see test_the_sync_error_carries_no_provider_detail.
    assert _REFERENCE_RE.search(card.github_sync_error or "")


def test_a_malformed_provider_payload_never_raises(cards, ctx, monkeypatch):
    """The provider layer is third-party code: a response the canonical parser
    chokes on (no `iid` -> KeyError) must still be a marked card, not a 500."""
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://gitlab.test",
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"no": "iid"})),
        ),
    )

    card = _make(cards, ctx, status="ready")

    assert card.issue_ref is None
    assert _REFERENCE_RE.search(card.github_sync_error or "")


def test_the_sync_error_carries_no_provider_detail(cards, ctx, monkeypatch, caplog):
    """CWE-209: the failure is reported, its internals are not.

    The reason lands on the card and in the ``:sync`` RESPONSE BODY, so it may
    not carry what the provider or the stdlib wrote - a DNS failure names an
    internal host, an OSError names a path on disk. It carries a correlation id,
    and the full detail is in the server log under that id.
    """
    secret_host = "gitlab.internal.corp.example"

    def _explode(_request):
        raise httpx.ConnectError(f"[Errno -2] Name or service not known: {secret_host}")

    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://gitlab.test", transport=httpx.MockTransport(_explode)
        ),
    )

    with caplog.at_level(logging.WARNING, logger="cfactory.github_sync"):
        card = _make(cards, ctx, status="ready")

    reason = card.github_sync_error or ""
    match = _REFERENCE_RE.search(reason)
    assert match, reason
    # The response-visible reason names nothing internal.
    for leak in (secret_host, "ConnectError", "Errno", "Traceback", "/"):
        assert leak not in reason
    # ...and the detail is recoverable from the log by the id it handed out.
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert match.group(1) in logged
    assert secret_host in logged


_NOTES_BRANCH = "cfactory/standup-notes/2026-11-30"
_NOTES_PATH = "standups/2026-11-30.md"
_NOTES_BASE = "a" * 40
_NOTES_HEAD = "b" * 40
_NOTES_TOKEN = "test-notes-token-not-a-credential"  # noqa: S105 — fake test credential
_NOTES_MARKDOWN = "# Standup\r\nUn café au lait.\n"
_NOTES_DIGEST = sha256(_NOTES_MARKDOWN.encode()).hexdigest()
_NOTES_REPO_ID = 4294967297
_NOTES_PR = 7


class FakeNotesGitHub:
    """Stateful GitHub fake. Refuses all unrecognized requests."""

    def __init__(self):
        self.requests = []
        self.mutations = []
        self.metadata = {
            "id": _NOTES_REPO_ID,
            "full_name": _PROJECT,
            "html_url": f"https://github.com/{_PROJECT}",
            "visibility": "private",
            "private": True,
            "default_branch": "main",
        }
        self.overrides = {}
        self.branch_sha = None
        self.content = None
        self.path_on_base = False
        self.pr = None
        self.lose_reply = None
        self.after_mutation = lambda _: None
        self.before_request = lambda _: None

    def ref(self, sha):
        return {"ref": f"refs/heads/{_NOTES_BRANCH}", "object": {"type": "commit", "sha": sha}}

    def side(self, branch, sha):
        return {"ref": branch, "sha": sha, "repo": {"id": _NOTES_REPO_ID}}

    def pull(self, *, state="open", number=_NOTES_PR, changed_files=1):
        return {
            "state": state,
            "number": number,
            "changed_files": changed_files,
            "html_url": f"{self.metadata['html_url']}/pull/{number}",
            "base": self.side("main", _NOTES_BASE),
            "head": self.side(_NOTES_BRANCH, _NOTES_HEAD),
        }

    def mutation(self, name, request, response):
        self.mutations.append(name)
        self.after_mutation(name)
        if self.lose_reply == name:
            raise httpx.ReadTimeout("fake lost reply", request=request)
        return httpx.Response(201, json=response)

    @staticmethod
    def tree(sha, entries):
        return httpx.Response(200, json={"sha": sha, "tree": entries, "truncated": False})

    def handler(self, request):  # noqa: PLR0911, PLR0912 — one response per fake endpoint
        assert request.url.host == "api.github.com"
        assert request.headers["authorization"] == f"Bearer {_NOTES_TOKEN}"
        self.requests.append(request)
        self.before_request(request)
        prefix = f"/repos/{_PROJECT}"
        assert request.url.path.lower().startswith(prefix.lower())
        route = request.url.path[len(prefix) :]
        if route in self.overrides:
            return self.overrides[route](request)
        if route == "" and request.method == "GET":
            return httpx.Response(200, json=self.metadata)
        if route == "/commits/main":
            return httpx.Response(200, json={"sha": _NOTES_BASE})
        if route in (f"/commits/{_NOTES_BASE}", f"/commits/{_NOTES_HEAD}"):
            at_head = route.endswith(_NOTES_HEAD)
            return httpx.Response(
                200,
                json={
                    "sha": _NOTES_HEAD if at_head else _NOTES_BASE,
                    "commit": {"tree": {"sha": ("d" if at_head else "c") * 40}},
                    "parents": [{"sha": _NOTES_BASE}] if at_head else [],
                    "files": [{"filename": _NOTES_PATH, "status": "added"}] if at_head else [],
                },
            )
        if route in (f"/git/trees/{'c' * 40}", f"/git/trees/{'d' * 40}"):
            at_head = route.endswith("d" * 40)
            return self.tree(
                route.rsplit("/", 1)[-1],
                [{"path": "standups", "mode": "040000", "type": "tree", "sha": "e" * 40}]
                if at_head or self.path_on_base
                else [],
            )
        if route == f"/git/trees/{'e' * 40}":
            return self.tree(
                "e" * 40,
                [
                    {
                        "path": _NOTES_PATH.split("/")[1],
                        "mode": "100644",
                        "type": "blob",
                        "sha": "f" * 40,
                    }
                ],
            )
        if route == f"/git/ref/heads/{_NOTES_BRANCH}" and request.method == "GET":
            return (
                httpx.Response(200, json=self.ref(self.branch_sha))
                if self.branch_sha
                else httpx.Response(404)
            )
        if route == "/git/refs" and request.method == "POST":
            assert self.branch_sha is None
            assert json.loads(request.content) == {
                "ref": f"refs/heads/{_NOTES_BRANCH}",
                "sha": _NOTES_BASE,
            }
            self.branch_sha = _NOTES_BASE
            return self.mutation("branch", request, self.ref(_NOTES_BASE))
        if route == f"/contents/{_NOTES_PATH}" and request.method == "PUT":
            assert self.branch_sha == _NOTES_BASE and self.content is None
            body = json.loads(request.content)
            self.content = base64.b64decode(body["content"], validate=True)
            assert body == {
                "branch": _NOTES_BRANCH,
                "message": "Publish approved standup notes",
                "content": base64.b64encode(self.content).decode(),
            }
            self.branch_sha = _NOTES_HEAD
            return self.mutation("file", request, {"commit": {"sha": _NOTES_HEAD}})
        if route == f"/git/blobs/{'f' * 40}":
            assert self.content is not None
            return httpx.Response(
                200,
                json={
                    "sha": "f" * 40,
                    "size": len(self.content),
                    "encoding": "base64",
                    "content": base64.encodebytes(self.content).decode(),
                },
            )
        if route == "/pulls" and request.method == "GET":
            params = request.url.params
            if params["state"] == "all":
                assert params["head"] == f"acme:{_NOTES_BRANCH}"
            else:
                assert params["state"] == "open" and params["base"] == "main"
            return httpx.Response(200, json=[self.pr] if self.pr else [])
        if route == "/pulls" and request.method == "POST":
            assert self.pr is None and self.branch_sha == _NOTES_HEAD
            assert json.loads(request.content) == {
                "head": _NOTES_BRANCH,
                "base": "main",
                "title": "Publish approved standup notes",
                "body": "Publishes the approved standup notes for this date.",
            }
            self.pr = self.pull()
            return self.mutation("pr", request, self.pr)
        if route == f"/pulls/{_NOTES_PR}":
            return httpx.Response(200, json=self.pr)
        if route == f"/pulls/{_NOTES_PR}/files":
            return httpx.Response(200, json=[{"filename": _NOTES_PATH, "status": "added"}])
        raise AssertionError(f"Unexpected fake GitHub request {request.method} {request.url}")


@pytest.fixture
def notes_provider():
    gh = FakeNotesGitHub()
    return gh, HttpGitHubProvider(
        _PROJECT, _NOTES_TOKEN, _transport=httpx.MockTransport(gh.handler)
    )


@pytest.mark.parametrize("state,merged", [("open", False), ("closed", False), ("closed", True)])
def test_notes_provider_round_trip(notes_provider, state, merged):
    gh, provider = notes_provider
    repo = run_sync(provider.notes_repository())
    assert (repo.id, repo.url, repo.visibility) == (
        _NOTES_REPO_ID,
        gh.metadata["html_url"],
        "private",
    )
    assert run_sync(provider.notes_base_head(repo.default_branch)) == _NOTES_BASE
    run_sync(provider.notes_preflight(repo.id, "main", _NOTES_BASE, _NOTES_BRANCH, _NOTES_PATH))
    run_sync(provider.notes_create_branch(_NOTES_BRANCH, _NOTES_BASE))
    assert (
        run_sync(provider.notes_create_file(_NOTES_BRANCH, _NOTES_PATH, _NOTES_MARKDOWN.encode()))
        == _NOTES_HEAD
    )
    run_sync(provider.notes_verify_commit(_NOTES_HEAD, _NOTES_BASE, _NOTES_PATH, _NOTES_DIGEST))
    assert run_sync(provider.notes_create_pr(_NOTES_BRANCH, "main")) == _NOTES_PR
    gh.pr.update(state=state, merged=merged)
    result = run_sync(
        provider.notes_verify_pr(
            repo, _NOTES_BRANCH, "main", _NOTES_BASE, _NOTES_HEAD, _NOTES_PATH, _NOTES_DIGEST
        )
    )
    assert result.number == _NOTES_PR
    assert result.url == f"{repo.url}/pull/{_NOTES_PR}"
    assert result.content_sha256 == _NOTES_DIGEST
    assert gh.content == _NOTES_MARKDOWN.encode()
    assert gh.mutations == ["branch", "file", "pr"]


@pytest.mark.parametrize(
    "field,bad",
    [
        ("id", True),
        ("html_url", "https://github.com.evil.test/acme/widgets"),
        ("full_name", "other/widgets"),
        ("visibility", "internal"),
        ("private", False),
    ],
)
def test_notes_provider_refuses_unknown_identity(notes_provider, field, bad):
    gh, provider = notes_provider
    gh.metadata[field] = bad
    with pytest.raises(GitHubNotesError):
        run_sync(provider.notes_repository())


@pytest.mark.parametrize("conflict", ["file", "branch", "rename"])
def test_notes_preflight_uses_exact_presence_and_previous_filename(notes_provider, conflict):
    gh, provider = notes_provider
    gh.path_on_base = conflict == "file"
    gh.branch_sha = _NOTES_BASE if conflict == "branch" else None
    if conflict == "rename":
        gh.pr = gh.pull()
        gh.overrides[f"/pulls/{_NOTES_PR}/files"] = lambda _req: httpx.Response(
            200,
            json=[
                {"filename": "elsewhere.md", "previous_filename": _NOTES_PATH, "status": "renamed"}
            ],
        )
    with pytest.raises(GitHubNotesConflictError):
        run_sync(
            provider.notes_preflight(
                _NOTES_REPO_ID, "main", _NOTES_BASE, _NOTES_BRANCH, _NOTES_PATH
            )
        )
    assert not gh.mutations


@pytest.mark.parametrize(
    "malformed", ["pr-cap", "partial", "next", "missing-next", "duplicate", "ref"]
)
def test_notes_preflight_stops_on_incomplete_results(notes_provider, malformed):
    gh, provider = notes_provider
    gh.pr = gh.pull(changed_files={"pr-cap": 3000, "partial": 2}.get(malformed, 1))
    if malformed in ("next", "missing-next"):
        rel = "next" if malformed == "next" else "last"
        gh.overrides["/pulls"] = lambda _req: httpx.Response(
            200, json=[gh.pr], headers={"Link": f'<https://evil.test/?page=2>; rel="{rel}"'}
        )
    if malformed == "duplicate":
        gh.overrides["/pulls"] = lambda _req: httpx.Response(200, json=[gh.pr, gh.pr])
        gh.overrides[f"/pulls/{_NOTES_PR}/files"] = lambda _req: httpx.Response(
            200, json=[{"filename": "unrelated.md", "status": "added"}]
        )
    if malformed == "ref":
        gh.overrides[f"/git/ref/heads/{_NOTES_BRANCH}"] = lambda _req: httpx.Response(
            200, json={"ref": "refs/heads/not-the-notes-branch", "object": {"sha": _NOTES_BASE}}
        )
    with pytest.raises(GitHubNotesError):
        run_sync(
            provider.notes_preflight(
                _NOTES_REPO_ID, "main", _NOTES_BASE, _NOTES_BRANCH, _NOTES_PATH
            )
        )
    assert not gh.mutations


@pytest.mark.parametrize("malformed", ["diff", "blob", "parent", "pr-head", "pr-diff", "mode"])
def test_notes_provider_refuses_unverified_publication(notes_provider, malformed):
    gh, provider = notes_provider
    gh.content = _NOTES_MARKDOWN.encode()
    gh.pr = gh.pull()
    if malformed in ("diff", "parent"):
        gh.overrides[f"/commits/{_NOTES_HEAD}"] = lambda _req: httpx.Response(
            200,
            json={
                "sha": _NOTES_HEAD,
                "parents": [{"sha": "d" * 40 if malformed == "parent" else _NOTES_BASE}],
                "files": [
                    {
                        "filename": _NOTES_PATH,
                        "status": "modified" if malformed == "diff" else "added",
                    }
                ],
            },
        )
    elif malformed == "blob":
        gh.overrides[f"/git/blobs/{'f' * 40}"] = lambda _req: httpx.Response(
            200, json={"sha": "f" * 40, "size": 4, "encoding": "base64", "content": "%%%"}
        )
    elif malformed == "mode":
        gh.overrides[f"/git/trees/{'e' * 40}"] = lambda _req: gh.tree(
            "e" * 40, [{"path": _NOTES_PATH.split("/")[1], "type": "blob", "mode": "120000"}]
        )
    elif malformed == "pr-head":
        gh.pr["head"] = gh.side(_NOTES_BRANCH, _NOTES_BASE)
    else:
        gh.overrides[f"/pulls/{_NOTES_PR}/files"] = lambda _req: httpx.Response(
            200, json=[{"filename": _NOTES_PATH, "status": "modified"}]
        )
    with pytest.raises((GitHubNotesError, binascii.Error)):
        run_sync(
            provider.notes_verify_pr(
                run_sync(provider.notes_repository()),
                _NOTES_BRANCH,
                "main",
                _NOTES_BASE,
                _NOTES_HEAD,
                _NOTES_PATH,
                _NOTES_DIGEST,
            )
        )


# ── posting one issue comment (#722) ─────────────────────────────────────────

_COMMENT = "first line\nsecond <x> @someone"


def _commenter(kind, monkeypatch, response):
    """A real provider of *kind* whose socket records every request."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response

    mock = httpx.MockTransport(handler)
    provider = build_provider(
        _target(Settings(git_provider=kind, git_provider_token=_TEST_TOKEN)),
        _PROJECT,
        transport=mock,
    )
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda _self: httpx.AsyncClient(base_url="https://gitlab.test", transport=mock),
    )
    return provider, seen


_COMMENT_PATHS = [
    ("github", "/repos/acme/widgets/issues/7/comments"),
    ("gitlab", "/api/v4/projects/acme%2Fwidgets/issues/7/notes"),
]


@pytest.mark.parametrize(("kind", "path"), _COMMENT_PATHS)
def test_an_issue_comment_is_one_post_of_the_exact_body(kind, path, monkeypatch):
    provider, seen = _commenter(kind, monkeypatch, httpx.Response(201, json={"id": 55}))

    assert run_sync(add_issue_comment(provider, "7", _COMMENT)) == 55

    assert [(r.method, r.url.raw_path.decode()) for r in seen] == [("POST", path)]
    assert json.loads(seen[0].content) == {"body": _COMMENT}


@pytest.mark.parametrize("kind", ["github", "gitlab"])
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"message": "boom"}),
        httpx.Response(201, json={}),
        httpx.Response(201, json=[]),
        httpx.Response(201, text="not json"),
    ],
)
def test_a_comment_without_a_clear_id_raises_after_one_post(kind, response, monkeypatch):
    provider, seen = _commenter(kind, monkeypatch, response)

    with pytest.raises((httpx.HTTPStatusError, ValueError)):
        run_sync(add_issue_comment(provider, "7", _COMMENT))

    assert len(seen) == 1


def test_azure_devops_cannot_be_sent_a_comment():
    provider = build_provider(
        _target(Settings(git_provider="azure_devops", git_provider_token=_TEST_TOKEN)),
        "contoso/payments/widgets",
    )

    with pytest.raises(NotImplementedError):
        run_sync(add_issue_comment(provider, "7", _COMMENT))
