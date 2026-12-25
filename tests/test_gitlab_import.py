"""GitLab issue import (CFactory#724): every issue, every page, nothing hidden silently."""

from __future__ import annotations

import httpx
import pytest
from cfactory import git_providers
from cfactory.cards import CardStore
from cfactory.config import Settings
from cfactory.github_sync import (
    DescriptionNotSavedError,
    maybe_push_description,
    sync_card,
)
from cfactory.issue_import import import_issues
from runners.github.providers.gitlab_provider import GitLabProvider

_PROJECT = "acme/widgets"


def _issue(iid: int, **extra) -> dict:
    """One GitLab issue payload. ``merge_requests_count`` is on every real issue."""
    return {
        "iid": iid,
        "title": f"Issue {iid}",
        "description": "body",
        "state": "opened",
        "labels": [],
        "assignees": [],
        "author": {"username": "someone"},
        "milestone": None,
        "issue_type": "issue",
        "confidential": False,
        "merge_requests_count": 0,
        "updated_at": "2026-07-20T10:00:00Z",
        "web_url": f"https://gitlab.test/{_PROJECT}/-/issues/{iid}",
        **extra,
    }


class Host:
    """GitLab's list endpoint: ``per_page`` capped at 100, ``confidential`` filtered."""

    def __init__(self, issues: list[dict], notes: dict[int, list[dict]] | None = None) -> None:
        self.issues = issues
        self.notes = notes or {}
        self.note_reads: list[int] = []
        self.lists: list[httpx.URL] = []
        self.confidential_list_fails = False
        self.ignores_confidential = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")
        if parts[-1] == "notes":
            self.note_reads.append(int(parts[-2]))
            return httpx.Response(200, json=self.notes.get(int(parts[-2]), []))
        if parts[-1] != "issues":  # one issue, for a card sync
            return httpx.Response(200, json=self.issues[int(parts[-1]) - 1])
        params = request.url.params
        if self.confidential_list_fails and params.get("confidential") == "true":
            return httpx.Response(500)
        if params.get("confidential") != "true":
            self.lists.append(request.url)
        rows = self.issues
        if "confidential" in params and not self.ignores_confidential:
            wanted = params["confidential"] == "true"
            rows = [row for row in rows if row["confidential"] is wanted]
        size = min(int(params.get("per_page", 20)), 100)
        start = (int(params.get("page", 1)) - 1) * size
        return httpx.Response(200, json=rows[start : start + size])


@pytest.fixture
def cards(tmp_path):
    return CardStore(f"sqlite:///{tmp_path / 'cards.db'}")


@pytest.fixture
def settings():
    return Settings(
        git_provider="gitlab",
        git_provider_token="test-token-not-a-credential",  # noqa: S106 — a fake
        git_provider_url="https://gitlab.test",
        import_comments=False,
    )


def _run(cards, settings, monkeypatch, host, **kwargs) -> dict:
    monkeypatch.setattr(
        GitLabProvider,
        "_client",
        lambda _self: httpx.AsyncClient(
            base_url="https://gitlab.test", transport=httpx.MockTransport(host.handler)
        ),
    )
    return import_issues(cards, settings=settings, project=_PROJECT, **kwargs)


def test_every_issue_type_becomes_one_card_however_often_it_is_imported(
    cards, settings, monkeypatch
):
    host = Host([_issue(1), _issue(2, issue_type="incident"), _issue(3, issue_type="task")])

    first = _run(cards, settings, monkeypatch, host)
    again = _run(cards, settings, monkeypatch, host, full=True)

    assert (first["imported"], first["seen"], first["truncated"]) == (3, 3, False)
    assert (again["imported"], again["seen"]) == (0, 3)
    assert len(cards.list()) == 3


def test_all_pages_are_read_and_the_next_pass_asks_for_changes_only(cards, settings, monkeypatch):
    host = Host([_issue(n) for n in range(1, 251)])

    result = _run(cards, settings, monkeypatch, host)

    assert (result["imported"], result["truncated"]) == (250, False)
    assert host.lists[0].params["state"] == "opened"
    assert [url.params.get("page") for url in host.lists] == ["1", "2", "3"]
    host.lists.clear()
    _run(cards, settings, monkeypatch, host)
    assert host.lists[0].params["updated_after"] == "2026-07-20T09:59:00Z"
    assert "state" not in host.lists[0].params  # closures must come back too


def test_a_cut_import_says_so(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_max", 150)
    host = Host([_issue(n) for n in range(1, 251)])

    result = _run(cards, settings, monkeypatch, host)

    assert (result["seen"], result["truncated"], result["import_max"]) == (150, True, 150)


def test_labels_are_filtered_by_gitlab_not_after_the_page(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_labels", "bug,ui")
    host = Host([])

    _run(cards, settings, monkeypatch, host)

    assert host.lists[0].params["labels"] == "bug,ui"


def test_a_confidential_issue_never_becomes_a_card(cards, settings, monkeypatch):
    host = Host([_issue(1), _issue(2, confidential=True)])

    _run(cards, settings, monkeypatch, host)

    assert [card.title for card in cards.list()] == ["Issue 1"]


def test_a_host_that_ignores_the_confidential_parameter_leaks_nothing(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_comments", True)
    host = Host([_issue(1), _issue(2, confidential=True)], {1: [_note(1, "public")]})
    host.ignores_confidential = True

    _run(cards, settings, monkeypatch, host)

    assert [card.title for card in cards.list()] == ["Issue 1"]
    assert host.note_reads == [1]  # the public thread is not taken for confidential


def _note(note_id: int, body: str, **extra) -> dict:
    return {
        "id": note_id,
        "body": body,
        "author": {"username": "someone"},
        "system": False,
        "created_at": "2026-07-20T10:00:00Z",
        "updated_at": "2099-01-01T00:00:00Z",
        **extra,
    }


def _bodies(cards) -> list[str]:
    [card] = cards.list()
    return [comment.body for comment in cards.comments(card.card_key)]


def test_an_internal_note_is_never_copied(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_comments", True)
    notes = [
        _note(1, "public"),
        _note(2, "staff only", internal=True),
        _note(3, "staff only, old field", confidential=True),
    ]

    _run(cards, settings, monkeypatch, Host([_issue(1)], {1: notes}))

    assert _bodies(cards) == ["public"]


def test_an_issue_made_confidential_sends_nothing_more_to_its_card(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_comments", True)
    host = Host([_issue(1)], {1: [_note(1, "before")]})
    _run(cards, settings, monkeypatch, host)
    host.issues[0].update(
        confidential=True,
        title="SECRET",
        description="SECRET",
        labels=["SECRET"],
        state="closed",
    )
    host.notes[1].append(_note(2, "SECRET"))
    host.note_reads.clear()

    result = _run(cards, settings, monkeypatch, host)
    [polled] = cards.list()
    sync_card(cards, polled, settings=settings)
    [synced] = cards.list()

    assert result["comments"]["ok"] is True
    assert host.note_reads == []
    assert _bodies(cards) == ["before"]
    assert (polled.issue_state, synced.issue_state) == ("open", "closed")
    assert (synced.title, synced.description, synced.labels) == ("Issue 1", "body", [])
    with pytest.raises(DescriptionNotSavedError) as refused:
        maybe_push_description(cards, synced, "edited", settings=settings)
    assert refused.value.code == "description_conflict"


def test_no_thread_is_read_when_the_confidential_list_fails(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_comments", True)
    host = Host([_issue(1)], {1: [_note(1, "before")]})
    _run(cards, settings, monkeypatch, host)
    host.issues[0]["confidential"] = True
    host.notes[1].append(_note(2, "SECRET"))
    host.note_reads.clear()
    host.confidential_list_fails = True

    result = _run(cards, settings, monkeypatch, host)

    assert result["comments"]["ok"] is False
    assert set(result["comments"]) == {
        "ok",
        "cards",
        "comments",
        "backfilled",
        "refreshed",
        "pending",
        "reason",
    }
    assert host.note_reads == []
    assert _bodies(cards) == ["before"]


def test_no_thread_is_read_when_the_confidential_list_is_too_long(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_comments", True)
    monkeypatch.setattr(git_providers, "_ISSUE_RECOVERY_MAX_PAGES", 1)
    host = Host([_issue(1)] + [_issue(n, confidential=True) for n in range(2, 102)])

    result = _run(cards, settings, monkeypatch, host)

    assert (result["comments"]["ok"], result["comments"]["pending"]) == (False, 1)
    assert host.note_reads == []


def test_the_confidential_list_stops_when_the_host_does_not_filter_it(cards, settings, monkeypatch):
    monkeypatch.setattr(settings, "import_comments", True)
    monkeypatch.setattr(git_providers, "_ISSUE_RECOVERY_MAX_PAGES", 1)
    host = Host([_issue(n) for n in range(1, 302)])
    host.ignores_confidential = True
    pages: list[str] = []
    answer = host.handler

    def counted(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("confidential") == "true":
            pages.append(request.url.params["page"])
        return answer(request)

    monkeypatch.setattr(host, "handler", counted)

    result = _run(cards, settings, monkeypatch, host)

    assert pages == ["1"]
    assert result["comments"]["ok"] is False
    assert host.note_reads == []
