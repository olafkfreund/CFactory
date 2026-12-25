"""An import cut at its limit is read on by the next one (CFactory#731)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from cfactory import git_providers
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.issue_import import import_issues
from runners.github.providers.gitlab_provider import GitLabProvider
from runners.github.providers.protocol import IssueData

_PROJECT = "acme/widgets"
_START = datetime(2026, 7, 1, tzinfo=UTC)


class Host:
    """An issue list that sorts, filters by time and pages as GitHub and GitLab do.

    Without a sort it answers newest created first, the default of both.
    ``on_list`` runs after each page, to change issues in the middle of a read.
    """

    def __init__(self, provider: str, count: int, *, same_time: bool = False) -> None:
        self.provider = provider
        self.stamps = {
            n: _START + timedelta(hours=0 if same_time else n) for n in range(1, count + 1)
        }
        self.lists = 0
        self.confidential = False
        self.ignores_params = False
        self.on_list = lambda: None

    def row(self, number: int) -> dict:
        key = "number" if self.provider == "github" else "iid"
        return {
            key: number,
            "title": f"Issue {number}",
            "state": "open" if self.provider == "github" else "opened",
            "labels": [],
            "assignees": [],
            "confidential": self.confidential,
            "created_at": _START.isoformat(),
            "updated_at": self.stamps[number].isoformat(),
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if self.ignores_params:
            params = httpx.QueryParams({"per_page": params["per_page"]})
        if not self.confidential and params.get("confidential") == "true":
            return httpx.Response(200, json=[])
        since = params.get("since") or params.get("updated_after")
        assert not since or datetime.fromisoformat(since).microsecond == 0, since
        numbers = [
            n for n in self.stamps if not since or self.stamps[n] >= datetime.fromisoformat(since)
        ]
        if params.get("sort") == "updated" or params.get("order_by") == "updated_at":
            numbers.sort(key=lambda n: (self.stamps[n], n))
        else:
            numbers.sort(reverse=True)
        size = int(params["per_page"])
        start = (int(params.get("page", "1")) - 1) * size
        rows = [self.row(n) for n in numbers[start : start + size]]
        self.lists += 1
        assert self.lists < 50, "the read does not end"
        self.on_list()
        return httpx.Response(200, json=rows)


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture(params=["github", "gitlab"])
def provider(request):
    return request.param


def _run(cards, monkeypatch, host, **settings) -> dict:
    config = Settings(
        git_provider=host.provider,
        git_provider_token="test-token-not-a-credential",  # noqa: S106 — a fake
        git_provider_url="https://gitlab.test" if host.provider == "gitlab" else "",
        import_comments=False,
        **settings,
    )
    monkeypatch.setattr("cfactory.cards.get_settings", lambda: config, raising=False)
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://gitlab.test", transport=httpx.MockTransport(host.handler)
        ),
    )
    return import_issues(
        cards,
        settings=config,
        project=_PROJECT,
        transport=httpx.MockTransport(host.handler),
    )


def _titles(cards) -> set[str]:
    return {card.title for card in cards.list()}


def _all(count: int) -> set[str]:
    return {f"Issue {n}" for n in range(1, count + 1)}


def test_a_cut_import_is_read_on_by_the_next_runs(cards, monkeypatch, provider):
    host = Host(provider, 250)

    first = _run(cards, monkeypatch, host, import_max=100)

    assert first["truncated"] is True
    assert cards.get_watermark(_PROJECT) == host.stamps[100]  # the last one handled
    for _ in range(2):
        _run(cards, monkeypatch, host, import_max=100)
    assert _titles(cards) == _all(250)


def test_an_issue_edited_during_the_read_does_not_hide_another(cards, monkeypatch, provider):
    host = Host(provider, 250)

    def edit_an_early_one() -> None:
        if host.lists == 1:
            host.stamps[5] = _START + timedelta(days=30)

    host.on_list = edit_an_early_one

    result = _run(cards, monkeypatch, host)

    assert result["truncated"] is False
    assert _titles(cards) == _all(250)


def test_more_than_a_page_changed_in_one_second_is_still_read(cards, monkeypatch, provider):
    host = Host(provider, 250, same_time=True)

    result = _run(cards, monkeypatch, host)

    assert (result["imported"], result["truncated"]) == (250, False)


@pytest.mark.parametrize("change", ["edited", "closed"])
def test_a_cut_on_a_counted_page_does_not_pass_an_unread_issue(
    cards, monkeypatch, provider, change
):
    """Page 2 counts through a shared second; a change mid-read slides 101 off it."""
    host = Host(provider, 110)
    host.stamps.update(dict.fromkeys(range(1, 101), _START))

    def change_the_first() -> None:
        if host.lists != 1:
            return
        if change == "edited":
            host.stamps[1] = _START + timedelta(days=30)
        else:
            del host.stamps[1]  # it leaves the open list

    host.on_list = change_the_first

    for _ in range(3):
        _run(cards, monkeypatch, host, import_max=105)

    assert _titles(cards) >= _all(110) - {"Issue 1"}


def test_an_issue_read_twice_does_not_carry_the_mark_past_the_cut(cards, monkeypatch, provider):
    host = Host(provider, 250)

    def edit_an_early_one() -> None:
        if host.lists == 1:
            host.stamps[5] = _START + timedelta(days=30)

    host.on_list = edit_an_early_one

    for _ in range(4):
        _run(cards, monkeypatch, host, import_max=220)

    assert _titles(cards) == _all(250)


def test_the_confidential_list_is_not_reordered(monkeypatch):
    """A skipped one would have its comments copied, so #731 leaves this read alone."""
    host = Host("gitlab", 250, same_time=True)
    host.confidential = True
    for number in range(151, 251):
        host.stamps[number] = _START + timedelta(hours=number)

    def edit_one_of_the_shared_second() -> None:
        if host.lists == 1:
            host.stamps[1] = _START + timedelta(days=99)

    host.on_list = edit_one_of_the_shared_second
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://gitlab.test", transport=httpx.MockTransport(host.handler)
        ),
    )
    lister = GitLabProvider.__new__(GitLabProvider)
    lister._project_id = "1"
    monkeypatch.setattr(
        lister,
        "_parse_issue_data",
        lambda item: SimpleNamespace(number=item["iid"]),
        raising=False,
    )

    found = git_providers.run_sync(git_providers.confidential_issue_numbers(lister))

    assert found == {str(n) for n in range(1, 251)}


def test_a_host_that_ignores_the_page_fails_the_run_instead_of_looping(
    cards, monkeypatch, provider
):
    host = Host(provider, 250)
    host.ignores_params = True

    result = _run(cards, monkeypatch, host)

    assert (result["ok"], host.lists) == (False, 2)


@pytest.mark.parametrize("count", [101, 250])
def test_an_edit_in_a_shared_second_does_not_hide_the_next_issue(
    cards, monkeypatch, provider, count
):
    host = Host(provider, count)
    for number in range(1, 101):
        host.stamps[number] = _START

    def edit_one_of_the_shared_second() -> None:
        if host.lists == 1:
            host.stamps[5] = _START + timedelta(days=30)

    host.on_list = edit_one_of_the_shared_second

    _run(cards, monkeypatch, host)

    assert _titles(cards) == _all(count)


@pytest.mark.parametrize(
    ("name", "project"), [("azure_devops", "acme/shop/widgets"), ("jira", "PROJ")]
)
def test_a_cut_run_keeps_the_overlap_where_the_host_is_not_read_oldest_first(
    cards, monkeypatch, name, project
):
    newest = _START + timedelta(hours=2)
    issues = [
        IssueData(
            number=n,
            title=f"Issue {n}",
            body="",
            author="someone",
            state="open",
            labels=[],
            created_at=_START,
            updated_at=_START + timedelta(hours=n),
            url="",
        )
        for n in (1, 2)
    ]

    async def fetch(_filters):
        return issues

    monkeypatch.setattr(
        "cfactory.issue_import.build_provider",
        lambda *_args, **_kwargs: SimpleNamespace(fetch_issues=fetch),
    )
    config = Settings(
        git_provider=name,
        git_provider_token="test-token-not-a-credential",  # noqa: S106 — a fake
        import_comments=False,
        import_max=2,
        jira_enabled=True,
    )

    result = import_issues(cards, settings=config, project=project)

    assert (result["ok"], result["truncated"]) == (True, True), result
    assert cards.get_watermark(project) == newest - timedelta(seconds=60)


def test_a_host_that_ignores_the_time_filter_is_refused():
    full_page = [{"updated_at": _START.isoformat()}] * 100
    params = {"since": "2027-01-01T00:00:00Z"}

    with pytest.raises(RuntimeError, match="ignores the time filter"):
        git_providers._next_page(params, "since", full_page, 1, 100)


@pytest.mark.parametrize("later", [1, 50, 150])
def test_a_shared_second_of_exactly_full_pages_is_not_a_repeated_page(
    cards, monkeypatch, provider, later
):
    host = Host(provider, 100 + later)
    for number in range(1, 101):
        host.stamps[number] = _START

    result = _run(cards, monkeypatch, host)

    assert result["ok"] is True, result
    assert _titles(cards) == _all(100 + later)


@pytest.mark.parametrize("step", [timedelta(milliseconds=3), timedelta(milliseconds=600)])
def test_times_with_milliseconds_are_compared_by_the_second(cards, monkeypatch, provider, step):
    """GitLab sends ``.123Z`` and takes whole seconds as ``updated_after``."""
    host = Host(provider, 250)
    host.stamps = {n: _START + n * step for n in host.stamps}

    for _ in range(3):
        result = _run(cards, monkeypatch, host)
        assert result["ok"] is True, result

    assert _titles(cards) == _all(250)


def test_reading_some_issues_twice_does_not_reach_the_page_cap(cards, monkeypatch):
    """Seconds of 100 and 1 issues in turn: the worst case, three requests a page."""
    monkeypatch.setattr(git_providers, "_ISSUE_RECOVERY_MAX_PAGES", 1)
    host = Host("gitlab", 1010)
    host.stamps = {
        n: _START + timedelta(seconds=2 * ((n - 1) // 101) + ((n - 1) % 101 == 100))
        for n in host.stamps
    }

    result = _run(cards, monkeypatch, host, import_max=1000)

    assert result["ok"] is True, result
    assert len(_titles(cards)) == 1000
