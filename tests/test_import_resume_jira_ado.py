"""A cut Jira or Azure DevOps import is read on by the next one (CFactory#736)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.issue_import import import_issues
from runners.github.providers.azure_devops_provider import AzureDevOpsProvider
from runners.github.providers.jira_provider import JiraProvider

_START = datetime(2026, 7, 1, tzinfo=UTC)
_PROJECTS = {"jira": "PROJ", "azure_devops": "acme/shop/widgets"}
_PAGE = 100


class Host:
    """Jira's JQL search and Azure DevOps' WIQL, as far as the import uses them.

    Both filter and order only as the query says. ``on_list`` runs after each
    list answer, to change issues in the middle of a read.
    """

    def __init__(self, provider: str, count: int) -> None:
        self.provider = provider
        self.stamps = {n: _START + timedelta(hours=n) for n in range(1, count + 1)}
        self.lists = 0
        self.broken: set[int] = set()
        self.on_list = lambda: None

    def _ordered(self, query: str, since: datetime | None) -> list[int]:
        numbers = [n for n in self.stamps if since is None or self.stamps[n] >= since]
        if re.search(r"ORDER BY \[System\.ChangedDate\] ASC", query):
            return sorted(numbers, key=lambda n: (self.stamps[n], n))
        return sorted(numbers, reverse="DESC" in query)  # by creation

    def _listed(self, body: dict) -> httpx.Response:
        self.lists += 1
        assert self.lists < 100, "the read does not end"
        self.on_list()
        return httpx.Response(200, json=body)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/search/jql"):
            params = request.url.params
            millis = re.search(r"updated >= (\d+)", params["jql"])
            since = datetime.fromtimestamp(int(millis[1]) / 1000, UTC) if millis else None
            numbers = self._ordered(params["jql"], since)
            start = int(params.get("nextPageToken", 0))
            end = start + min(int(params["maxResults"]), _PAGE)
            body = {"issues": [self._jira(n) for n in numbers[start:end]]}
            if end < len(numbers):
                body["nextPageToken"] = str(end)
            return self._listed(body)
        if path.endswith("/wiql"):
            query = json.loads(request.content)["query"]
            found = re.search(r"ChangedDate\] >= '([^']+)'", query)
            assert not found or request.url.params["timePrecision"] == "true"
            since = datetime.fromisoformat(found[1]) if found else None
            refs = [{"id": n} for n in self._ordered(query, since)]
            # The server's clock: later than every change made before the query.
            as_of = max(self.stamps.values()).isoformat()
            top = request.url.params.get("$top")
            return self._listed({"asOf": as_of, "workItems": refs[: int(top)] if top else refs})
        if path.endswith("/_apis/wit/workitemtypes"):
            states = [
                {"name": "New", "category": "Proposed"},
                {"name": "Done", "category": "Completed"},
            ]
            return httpx.Response(200, json={"value": [{"name": "Issue", "states": states}]})
        number = int(path.rsplit("/", 1)[1])
        if number in self.broken:
            return httpx.Response(500)
        return httpx.Response(200, json=self._ado(number))

    def _jira(self, number: int) -> dict:
        return {
            "key": f"PROJ-{number}",
            "fields": {
                "summary": f"Issue {number}",
                "status": {"statusCategory": {"key": "new"}},
                "created": _START.isoformat(),
                "updated": self.stamps[number].isoformat(),
            },
        }

    def _ado(self, number: int) -> dict:
        return {
            "id": number,
            "fields": {
                "System.Title": f"Issue {number}",
                "System.State": "New",
                "System.WorkItemType": "Issue",
                "System.CreatedDate": _START.isoformat(),
                "System.ChangedDate": self.stamps[number].isoformat(),
            },
        }


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture(params=["jira", "azure_devops"])
def provider(request):
    return request.param


def _run(cards, monkeypatch, host, **settings) -> dict:
    config = Settings(
        git_provider=host.provider,
        git_provider_token="test-token-not-a-credential",  # noqa: S106 — a fake
        import_comments=False,
        **settings,
    )
    monkeypatch.setattr("cfactory.cards.get_settings", lambda: config, raising=False)
    mock = httpx.MockTransport(host.handler)
    if host.provider == "jira":
        built = JiraProvider(
            _repo="PROJ",
            _email="someone@example.invalid",
            _api_token="not-a-credential",  # noqa: S106 — a fake
            _base_url="https://jira.test",
            _transport=mock,
        )
    else:
        monkeypatch.setattr(
            AzureDevOpsProvider, "_client", lambda _self: httpx.AsyncClient(transport=mock)
        )
        built = AzureDevOpsProvider(
            _repo="widgets", _pat="not-a-credential", _organization="acme", _project="Ann's"
        )
    monkeypatch.setattr("cfactory.issue_import.build_provider", lambda *_a, **_kw: built)
    return import_issues(cards, settings=config, project=_PROJECTS[host.provider])


def _titles(cards) -> set[str]:
    return {card.title for card in cards.list()}


def _all(count: int) -> set[str]:
    return {f"Issue {n}" for n in range(1, count + 1)}


def test_a_cut_import_is_read_on_by_the_next_runs(cards, monkeypatch, provider):
    host = Host(provider, 250)

    first = _run(cards, monkeypatch, host, import_max=100)

    assert first["ok"], first
    assert first["truncated"] is True
    assert cards.get_watermark(_PROJECTS[provider]) == host.stamps[100]
    for _ in range(2):
        _run(cards, monkeypatch, host, import_max=100)
    assert _titles(cards) == _all(250)


def test_the_oldest_updates_are_read_first_whatever_the_creation_order(
    cards, monkeypatch, provider
):
    host = Host(provider, 250)
    host.stamps = {n: _START + timedelta(hours=251 - n) for n in host.stamps}

    for _ in range(3):
        _run(cards, monkeypatch, host, import_max=100)

    assert _titles(cards) == _all(250)


def test_an_issue_edited_during_the_read_does_not_move_the_mark_past_another(
    cards, monkeypatch, provider
):
    host = Host(provider, 250)

    def edit_an_early_one() -> None:
        if host.lists == 1:
            host.stamps[5] = _START + timedelta(days=30)

    host.on_list = edit_an_early_one

    for _ in range(4):
        _run(cards, monkeypatch, host, import_max=100)

    assert _titles(cards) == _all(250)


def test_an_edit_late_in_the_jira_listing_does_not_hide_an_earlier_one(cards, monkeypatch):
    host = Host("jira", 150)

    def edit_while_listing() -> None:
        if host.lists == 1:  # page 1 is built, page 2 is not
            host.stamps[5] = datetime.now(UTC)
            host.stamps[120] = host.stamps[5] + timedelta(minutes=5)

    host.on_list = edit_while_listing

    _run(cards, monkeypatch, host, import_max=150)

    # The next run asks from the mark, so it must not be past the unread edit.
    assert cards.get_watermark("PROJ") < host.stamps[5]


def test_more_than_five_thousand_jira_issues_are_still_imported(cards, monkeypatch):
    host = Host("jira", 5100)

    result = _run(cards, monkeypatch, host, import_max=10)

    assert (result["ok"], result["imported"], result["truncated"]) == (True, 10, True)


def test_a_work_item_that_cannot_be_read_fails_the_run_and_leaves_the_mark(
    cards, monkeypatch, caplog
):
    host = Host("azure_devops", 3)
    host.broken = {2}

    result = _run(cards, monkeypatch, host)

    assert result["ok"] is False
    assert cards.get_watermark(_PROJECTS["azure_devops"]) is None
    assert "_apis/wit/workitems/2?" in caplog.text  # the guide sends operators to the log


@pytest.mark.parametrize("state", ["open", "closed"])
def test_the_first_query_asks_for_the_configured_state(cards, monkeypatch, provider, state):
    host = Host(provider, 1)
    queries: list[str] = []
    inner = host.handler

    def record(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search/jql"):
            queries.append(request.url.params["jql"])
        if request.url.path.endswith("/wiql"):
            query = json.loads(request.content)["query"]
            queries.append(f"{query} $top={request.url.params.get('$top')}")
        return inner(request)

    host.handler = record

    _run(cards, monkeypatch, host, import_labels="ready", import_state=state)

    jira, ado = ("!=", "<> 'Issue' OR") if state == "open" else ("=", "= 'Issue' AND")
    wanted = {
        "jira": ['project = "PROJ"', f"statusCategory {jira} Done", 'labels = "ready"'],
        "azure_devops": [
            "[System.TeamProject] = 'Ann''s'",
            f"([System.WorkItemType] {ado} [System.State] {'NOT ' * (state == 'open')}IN ('Done'))",
            "$top=1000",
        ],
    }
    assert [clause for clause in wanted[provider] if clause not in queries[0]] == []
