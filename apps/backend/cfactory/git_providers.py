"""Which git host the board writes to (RFC-0020 phases 1 and 2).

**Which host is a tenant's choice, not the process's.** :func:`build_provider`
takes a :class:`~cfactory.git_config.GitTarget` — the resolved tenant git
configuration (RFC-0020 §3.3) — rather than reading ``Settings``. Phase 1 read
``CFACTORY_GIT_PROVIDER`` here; phase 2 moved that decision into a stored,
portal-editable resource, and this module stopped having an opinion about where
the answer comes from.

Everything provider-SPECIFIC lives here; :mod:`cfactory.github_sync` above it
knows only :class:`IssueProvider` and ``IssueData`` and therefore knows nothing
about GitHub. That split is the whole point of the phase: the board's sync logic
stopped being a GitHub client and became a consumer of the fleet's abstraction.

The abstraction is not ours — it is the fleet's, vendored byte-for-byte from the
Factory hub at ``apps/backend/runners/github/`` (see that package's docstring)
and drift-gated in CI. GitLab and Azure DevOps issue support therefore arrives as
*canonical* code, not as a second hand-rolled client.

**Where the canonical does not (yet) fit, and why there is a GitHub class here.**
The hub's ``GitHubProvider`` drives the ``gh`` CLI through ``GHClient``. That is
right for the agent runners — they work inside a checkout on a machine where a
developer or a runner token has already logged ``gh`` in — but it is wrong twice
over for a hosted board:

1. the backend image has no ``gh`` binary (and adding one buys a subprocess per
   sync for an API call httpx already makes);
2. ``gh`` uses whatever credential is ambient, which is exactly the failure
   ``CFACTORY_GITHUB_TOKEN`` was introduced to prevent — issue-writing must be
   switched on by explicit config, never inherited from a login.

So GitHub is served here by :class:`HttpGitHubProvider`, an httpx implementation
of the same protocol carrying Phase 6's REST behaviour unchanged. The canonical
copy is NOT edited to fix this — the gap belongs in the hub (a token-authenticated
HTTP GitHub provider, or a ``GHClient`` that takes an explicit credential), and is
raised there rather than patched locally.
"""

from __future__ import annotations

import asyncio
import base64
import re
from collections.abc import AsyncIterator, Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http import HTTPStatus
from typing import Any, Protocol, TypeVar, runtime_checkable
from urllib.parse import quote

import httpx
from runners.github.providers.azure_devops_provider import AzureDevOpsProvider, _wiql_literal
from runners.github.providers.factory import get_provider
from runners.github.providers.gitlab_provider import GitLabProvider
from runners.github.providers.protocol import (
    IssueComment,
    IssueData,
    IssueFilters,
    IssueRef,
    ProviderCommentError,
    ProviderType,
    as_issue_int,
    oldest_first,
    to_iso_utc,
)

from .config import get_settings
from .credentials import decode_jira_credential
from .git_base_url import safe_git_base_url
from .git_config import (
    ADO_PATH_PARTS as _ADO_PATH_PARTS,
    JIRA,
    PROVIDER_DEFAULT_BASE_URL,
    SUPPORTED_PROVIDERS,
    GitTarget,
    gitlab_web_root,
    provider_token,
)

__all__ = [
    "SUPPORTED_PROVIDERS",
    "EmptyRepository",
    "HttpGitHubProvider",
    "IssueProvider",
    "add_issue_comment",
    "build_provider",
    "confidential_issue_numbers",
    "fetch_issues",
    "provider_token",
    "run_sync",
    "update_issue_body",
]

_TIMEOUT_SECONDS = 10.0
_HTTP_NOT_FOUND = 404
_HTTP_CONFLICT = 409
_HTTP_UNPROCESSABLE = 422


class EmptyRepository(Exception):  # noqa: N818 — a state, not a failure of the caller
    """The repository has no commits, so there is nothing to investigate."""


# GitHub's maximum page size for a list endpoint.
_GITHUB_PAGE_SIZE = 100
_GITLAB_PAGE_SIZE = 100
# shortcut: decline recovery beyond 50 pages until the provider offers an exact marker lookup.
_ISSUE_RECOVERY_MAX_PAGES = 50
# Pages a comment read will walk before giving up (Factory#375). The cap bounds a
# repository-wide fetch (50 x 100 = 5000 comments) rather than paging forever
# against an unknown history size; hitting it is an ERROR, never a truncation —
# the same rule, and the same numbers, as the canonical GitHub provider.
_COMMENT_MAX_PAGES = 50

_T = TypeVar("_T")


_JIRA_MAX_PAGES = 1000  # runaway guard: 100,000 issues


def _stamp(when: datetime) -> str:
    """A time as the issue list filters take it."""
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_new_page(batch: list[Any], previous: list[Any] | None) -> None:
    """A host that ignores ``page`` would be read for ever, as repeats add nothing."""
    if batch == previous:
        raise RuntimeError("the issue list repeats a page")


def _past_the_count(item: dict[str, Any], since: str | None, page: int) -> bool:
    """Later than the second being counted: not kept, the next read gets it in order.

    An issue before it may have slid back unread, and a run cut here would pass it.
    """
    when = item.get("updated_at")
    return bool(page > 1 and since and when and _stamp(datetime.fromisoformat(when)) > since)


def _next_page(
    params: dict[str, Any], key: str, batch: list[dict[str, Any]], page: int, size: int
) -> int | None:
    """The next page of an oldest-update-first list, ``None`` when it is read (#731).

    Counting pages is not safe: an issue edited during the read moves to the end,
    and one issue slides back past the page boundary unread. So move ``params[key]``
    up to the last time seen, and count pages only through a full page of one
    second. When that second ends, read from the next one, so that a later issue
    which slid back is not missed.

    shortcut: within one second pages are still counted, so an edit mid-read can
    skip one issue of that second (100 or more of them; a ``full`` run gets it),
    and CFACTORY_IMPORT_MAX or more in one second are read again and again.
    Cursor paging by (time, number) would be needed, and neither host offers it.
    """
    full = len(batch) >= size
    first = batch[0].get("updated_at") if batch else None
    last = batch[-1].get("updated_at") if batch else None
    if not (first and last):
        return page + 1 if full else None
    second, stamp = (_stamp(datetime.fromisoformat(when)) for when in (first, last))
    since = params.get(key, "")
    if page > 1 and since and second >= since and stamp > since:
        params[key] = _stamp(datetime.fromisoformat(since) + timedelta(seconds=1))
        return 1
    if not full:
        return None
    if page == 1:
        if second < since:  # or the step past a shared second could repeat for ever
            raise RuntimeError("the issue list ignores the time filter")
        if stamp > max(since, second):
            params[key] = stamp
            return 1
    params[key] = max(since, second)
    return page + 1


@runtime_checkable
class IssueProvider(Protocol):
    """The slice of the canonical ``GitProvider`` the board actually uses.

    Deliberately narrow. The full protocol covers pull requests, reviews, merges
    and labels; a planning board creates, reads and changes the state of issues,
    lists the project's issues to import them (RFC-0020 §3.6), and reads the repository
    once to verify a tenant's configuration (§3.3) — and nothing else.
    Naming that subset means :class:`HttpGitHubProvider` does
    not have to carry fifteen ``NotImplementedError`` stubs to satisfy a type,
    while every canonical provider satisfies this structurally — which is checked,
    not assumed: ``build_provider`` returns canonical instances through it and the
    tests assert conformance.
    """

    @property
    def provider_type(self) -> ProviderType:
        raise NotImplementedError  # Protocol member

    @property
    def repo(self) -> str:
        raise NotImplementedError  # Protocol member

    async def create_issue(
        self,
        title: str,
        body: str,
        labels: list[str] | None = None,
        assignees: list[str] | None = None,
    ) -> IssueData:
        raise NotImplementedError  # Protocol member

    async def fetch_issue(self, number: IssueRef) -> IssueData:
        raise NotImplementedError  # Protocol member

    async def close_issue(self, number: IssueRef) -> bool:
        raise NotImplementedError  # Protocol member

    async def reopen_issue(self, number: IssueRef) -> bool:
        raise NotImplementedError  # Protocol member

    async def fetch_issues(self, filters: IssueFilters | None = None) -> list[IssueData]:
        raise NotImplementedError  # Protocol member

    # The comment READ half of the protocol (Factory#375). Both are in the slice
    # because the board uses both and for different reasons: the bulk one is what
    # the incremental poll calls (one request covers the whole board where the
    # provider has a repository-wide endpoint), the single one is what a cold
    # backfill fans out over. Neither returns a partial thread — see
    # ``ProviderCommentError``.
    async def fetch_comments(
        self, issue_number: IssueRef, since: datetime | None = None
    ) -> list[IssueComment]:
        raise NotImplementedError  # Protocol member

    async def fetch_comments_bulk(
        self, issue_numbers: list[IssueRef], since: datetime | None = None
    ) -> dict[IssueRef, list[IssueComment]]:
        raise NotImplementedError  # Protocol member

    async def get_repository_info(self) -> dict[str, Any]:
        raise NotImplementedError  # Protocol member


def run_sync(coro: Coroutine[Any, Any, _T]) -> _T:
    """Run one provider call from the board's synchronous card path.

    The providers are async; the card write path is not. The REST endpoints are
    sync ``def`` (FastAPI hands those a worker thread, so ``asyncio.run`` would be
    legal), but the MCP endpoint is ``async def`` and dispatches its tools inline
    on the event loop, where ``asyncio.run`` raises. One short-lived thread is
    correct on both paths, so there is no branch to get wrong.

    ponytail: a thread per sync call. Board writes are rare and network-bound, so
    the thread is noise next to the HTTP round trip; revisit only if the card path
    ever becomes async end to end.
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _async_transport(
    transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None,
) -> httpx.AsyncBaseTransport | None:
    """Narrow the shared action-transport seam to the async client's type.

    Tests inject one ``httpx.MockTransport``, which implements both the sync and
    the async side; a sync-only transport is not usable here and is dropped rather
    than smuggled past the type.
    """
    return transport if isinstance(transport, httpx.AsyncBaseTransport) else None


GITHUB_NOTES_API = "https://api.github.com"
GITHUB_NOTES_HOST = "github.com"
NOTES_MAX_BYTES = 64 * 1024
_NOTES_MAX_PAGES = 3
_NOTES_PAGE_SIZE = 100
_PR_FILES_LIMIT = 3000
_NOTES_HTTP_BUDGET = 30
_NOTES_BRANCH_LIMIT = 255
_GITHUB_FILE_STATUSES = (
    "added",
    "removed",
    "modified",
    "renamed",
    "copied",
    "changed",
    "unchanged",
)


class GitHubNotesError(ValueError):
    """The repository could not establish a publication invariant."""


class GitHubNotesConflictError(GitHubNotesError):
    """The destination already has work at the publication path."""


def github_notes_slug(value: str) -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", value)
        and value.split("/")[1] not in (".", "..")
    )


def _notes_sha(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise GitHubNotesError("invalid GitHub object ID")
    return value


def _notes_number(value: Any, *, zero: bool = False) -> int:
    minimum = 0 if zero else 1
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value < 2**63:
        raise GitHubNotesError("invalid GitHub identifier or count")
    return value


def _notes_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GitHubNotesError("invalid GitHub object")
    return value


def _notes_objects(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise GitHubNotesError("invalid GitHub list")
    return [_notes_object(item) for item in value]


@dataclass(frozen=True)
class GitHubNotesRepository:
    id: int
    url: str
    visibility: str
    default_branch: str


@dataclass(frozen=True)
class GitHubNotesPullRequest:
    number: int
    url: str
    content_sha256: str


@dataclass
class HttpGitHubProvider:
    """GitHub over its REST API, authenticated by an explicitly configured token.

    Phase 6's behaviour, moved behind the protocol and otherwise unchanged: same
    endpoints, same headers, same 10s timeout, same "no issue number in the
    response is an error" rule. See the module docstring for why this is not the
    canonical ``GitHubProvider``.
    """

    _repo: str
    # repr=False so the credential cannot ride out in a traceback, a log line or
    # a debugger dump of this object. A dataclass renders every field by default,
    # which for a token-carrying object is a leak waiting for the first
    # ``logger.debug("provider=%s", provider)``.
    _token: str | None = field(default=None, repr=False)
    _base_url: str = "https://api.github.com"
    _transport: httpx.AsyncBaseTransport | None = None

    @property
    def provider_type(self) -> ProviderType:
        return ProviderType.GITHUB

    @property
    def repo(self) -> str:
        return self._repo

    def _client(self, *, trust_env: bool = True) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=_TIMEOUT_SECONDS,
            transport=self._transport,
            trust_env=trust_env,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Authorization": f"Bearer {self._token}",
            },
        )

    async def default_branch_head(self, repo: str) -> tuple[str, str]:
        """``(default branch, its head sha)``. Raises :class:`EmptyRepository`."""
        async with self._client() as client:
            resp = await client.get(f"/repos/{repo}")
            resp.raise_for_status()
            try:
                data = resp.json()
            except ValueError as exc:
                raise httpx.HTTPError("invalid repository response") from exc
            if not isinstance(data, dict):
                raise httpx.HTTPError("invalid repository response")
            branch = data.get("default_branch")
            if not isinstance(branch, str) or not branch:
                raise EmptyRepository(repo)
            return branch, await self._branch_head(client, repo, branch)

    @staticmethod
    async def _branch_head(client: httpx.AsyncClient, repo: str, branch: str) -> str:
        resp = await client.get(f"/repos/{repo}/commits/{quote(branch, safe='')}")
        if resp.status_code == _HTTP_CONFLICT:
            raise EmptyRepository(repo)
        resp.raise_for_status()
        try:
            data = resp.json()
        except ValueError as exc:
            raise httpx.HTTPError("invalid commit response") from exc
        if not isinstance(data, dict):
            raise httpx.HTTPError("invalid commit response")
        sha = data.get("sha")
        if not isinstance(sha, str) or not sha:
            raise EmptyRepository(repo)
        return sha

    async def is_reachable_from_default(self, repo: str, branch: str, sha: str) -> bool:
        """Whether ``sha`` is the default branch head or one of its ancestors."""
        async with self._client() as client:
            resp = await client.get(
                f"/repos/{repo}/compare/{quote(branch, safe='')}...{quote(sha, safe='')}"
            )
            if resp.status_code in (_HTTP_NOT_FOUND, _HTTP_UNPROCESSABLE):
                return False
            resp.raise_for_status()
            try:
                data = resp.json()
            except ValueError as exc:
                raise httpx.HTTPError("invalid compare response") from exc
            if not isinstance(data, dict):
                raise httpx.HTTPError("invalid compare response")
            return data.get("status") in ("identical", "behind")

    async def create_issue(
        self,
        title: str,
        body: str,
        labels: list[str] | None = None,
        assignees: list[str] | None = None,
    ) -> IssueData:
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        if assignees:
            payload["assignees"] = assignees
        async with self._client() as client:
            resp = await client.post(f"/repos/{self._repo}/issues", json=payload)
            resp.raise_for_status()
            return self._parse_issue(resp.json())

    async def fetch_issue(self, number: IssueRef) -> IssueData:
        async with self._client() as client:
            resp = await client.get(f"/repos/{self._repo}/issues/{as_issue_int(number, 'GitHub')}")
            resp.raise_for_status()
            return self._parse_issue(resp.json())

    async def update_issue_body(
        self, number: IssueRef, body: str, *, snapshot: IssueData | None = None
    ) -> IssueData:
        """Replace an issue body, reusing the caller's snapshot when provided."""
        if snapshot is None:
            snapshot = await self.fetch_issue(number)
        if "pull_request" in snapshot.raw_data:  # the issues endpoint would edit the PR
            raise ValueError("refusing to rewrite a pull request body")
        path = f"/repos/{self._repo}/issues/{as_issue_int(number, 'GitHub')}"
        async with self._client() as client:
            resp = await client.patch(path, json={"body": body})
            resp.raise_for_status()
            return self._parse_issue(resp.json())

    async def close_issue(self, number: IssueRef) -> bool:
        return await self._set_issue_state(number, "closed")

    async def reopen_issue(self, number: IssueRef) -> bool:
        return await self._set_issue_state(number, "open")

    async def _set_issue_state(self, number: IssueRef, state: str) -> bool:
        issue = as_issue_int(number, "GitHub")
        try:
            async with self._client() as client:
                resp = await client.patch(
                    f"/repos/{self._repo}/issues/{issue}", json={"state": state}
                )
                resp.raise_for_status()
        except httpx.HTTPError:
            return False
        return True

    async def fetch_issues(self, filters: IssueFilters | None = None) -> list[IssueData]:
        """List the repo's issues, **paging to completion** up to ``limit``.

        GitHub's list endpoint caps a page at 100, so a repo with 300 open
        issues needs three calls, and taking only the first page would silently
        import a third of a backlog — the exact "where are my issues?" failure
        RFC-0020 §3.6 calls the worst outcome this feature has. GitLab is paged
        by :func:`fetch_issues` below.

        ``/issues`` returns pull requests too — they carry a ``pull_request``
        key — so they are dropped unless explicitly asked for. A PR is not a
        plan.
        """
        filters = filters or IssueFilters()
        # Oldest update first, so a run cut at ``limit`` can be read on from (#731).
        params: dict[str, Any] = {
            "state": filters.state,
            "sort": "updated",
            "direction": "asc",
            "per_page": _GITHUB_PAGE_SIZE,
        }
        if filters.labels:
            params["labels"] = ",".join(filters.labels)
        if filters.assignee:
            params["assignee"] = filters.assignee
        if filters.author:
            params["creator"] = filters.author
        if filters.since is not None:
            # GitHub's `since` is "updated at or after", which is precisely the
            # watermark semantics the incremental pass wants.
            params["since"] = _stamp(filters.since)

        issues: dict[Any, IssueData] = {}  # by number: a re-read one moves to the end
        async with self._client() as client:
            page: int | None = 1
            previous = None
            while page and len(issues) < filters.limit:
                resp = await client.get(
                    f"/repos/{self._repo}/issues", params={**params, "page": page}
                )
                resp.raise_for_status()
                batch = resp.json()
                if not isinstance(batch, list) or not batch:
                    break
                # Only a counted page can repeat: a new time may answer the same issues.
                _check_new_page(batch, previous if page > 1 else None)
                previous = batch
                for item in batch:
                    if (
                        not filters.include_prs
                        and isinstance(item, dict)
                        and "pull_request" in item
                    ):
                        continue
                    if _past_the_count(item, params.get("since"), page):
                        continue
                    issue = self._parse_issue(item)
                    issues.pop(issue.number, None)
                    issues[issue.number] = issue
                page = _next_page(params, "since", batch, page, _GITHUB_PAGE_SIZE)
        return list(issues.values())[: filters.limit]

    async def iter_issues_for_recovery(self) -> AsyncIterator[IssueData]:
        """Yield all states without an import watermark or a silent result cap."""
        async with self._client() as client:
            for page in range(1, _ISSUE_RECOVERY_MAX_PAGES + 1):
                resp = await client.get(
                    f"/repos/{self._repo}/issues",
                    params={
                        "state": "all",
                        "per_page": _GITHUB_PAGE_SIZE,
                        "page": page,
                        "sort": "created",
                        "direction": "asc",
                    },
                )
                resp.raise_for_status()
                batch = resp.json()
                if not isinstance(batch, list):
                    raise httpx.HTTPError("Invalid issue listing")
                for item in batch:
                    if not isinstance(item, dict) or "pull_request" not in item:
                        yield self._parse_issue(item)
                if len(batch) < _GITHUB_PAGE_SIZE and "next" not in resp.links:
                    return
        raise httpx.HTTPError("Issue listing exceeded the recovery page limit")

    async def fetch_comments(
        self, issue_number: IssueRef, since: datetime | None = None
    ) -> list[IssueComment]:
        """Read ONE issue's comment thread (Factory#375).

        GitHub takes ``since`` server-side on the per-issue endpoint, so an
        incremental read transfers only what changed. This is the path a cold
        backfill fans out over — one call per card, bounded by the caller's list.
        """
        params: dict[str, Any] = {}
        if since is not None:
            params["since"] = to_iso_utc(since)
        number = as_issue_int(issue_number, "GitHub")
        path = f"/repos/{self._repo}/issues/{number}/comments"
        raw = await self._comment_pages(path, params)
        return oldest_first([self._parse_comment(item, str(number)) for item in raw])

    async def fetch_comments_bulk(
        self, issue_numbers: list[IssueRef], since: datetime | None = None
    ) -> dict[IssueRef, list[IssueComment]]:
        """Read MANY issues' threads — the call the poll actually makes.

        ``GET /repos/{repo}/issues/comments`` streams every issue comment in the
        repository and honours ``since`` server-side, so one request answers the
        whole board: a 55-card refresh costs ONE call, not 55. That is what makes
        storing comments affordable at all, and it is the reason this method
        exists rather than a loop at the call site.

        Without ``since`` there is no window to narrow, so the repository-wide
        stream would page over the project's entire comment history to answer a
        question about a handful of issues. A cold backfill therefore fans out per
        issue instead — ``len(issue_numbers)`` calls, bounded by the caller's own
        list and independent of how big the repository is. Same reasoning, same
        shape, as the canonical ``GitHubProvider``; only the transport differs.
        """
        wanted = [str(n) for n in sorted({as_issue_int(n, "GitHub") for n in issue_numbers})]
        if not wanted:
            return {}
        if since is None:
            # The hub's ``fanout_comments`` is the same loop, but its signature
            # names the full canonical ``GitProvider`` and this class implements
            # the narrower :class:`IssueProvider` slice on purpose (see the module
            # docstring). Deduping and ordering are already done above, so the
            # helper would only add a cast.
            return {number: await self.fetch_comments(number, since=None) for number in wanted}

        raw = await self._comment_pages(
            f"/repos/{self._repo}/issues/comments",
            {"since": to_iso_utc(since), "sort": "updated", "direction": "asc"},
        )
        grouped: dict[IssueRef, list[IssueComment]] = {number: [] for number in wanted}
        for item in raw:
            number = _issue_number_from_url(item.get("issue_url", ""))
            # A repository-wide read answers for issues this board does not track
            # (and for pull-request comments, which share the endpoint); those are
            # dropped rather than stored against nothing.
            if number in grouped:
                grouped[number].append(self._parse_comment(item, number))
        return {number: oldest_first(comments) for number, comments in grouped.items()}

    async def _comment_pages(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        """Page through a comments endpoint, or FAIL — never truncate.

        A truncated thread stored as a whole one is indistinguishable from a short
        one, so every failure mode here raises :class:`ProviderCommentError` and
        the caller keeps whatever complete copy it already had.
        """
        collected: list[dict[str, Any]] = []
        async with self._client() as client:
            for page in range(1, _COMMENT_MAX_PAGES + 1):
                try:
                    resp = await client.get(
                        path, params={**params, "per_page": _GITHUB_PAGE_SIZE, "page": page}
                    )
                    resp.raise_for_status()
                    batch = resp.json()
                except Exception as exc:
                    raise ProviderCommentError(
                        f"GitHub comment read failed for {path} (page {page}): {exc}"
                    ) from exc
                if not isinstance(batch, list):
                    raise ProviderCommentError(
                        f"GitHub returned a non-list comment page for {path}: "
                        f"{type(batch).__name__}"
                    )
                collected.extend(item for item in batch if isinstance(item, dict))
                if len(batch) < _GITHUB_PAGE_SIZE:
                    return collected
        raise ProviderCommentError(
            f"GitHub comment read for {path} exceeded {_COMMENT_MAX_PAGES} pages; "
            "narrow the `since` window rather than accept a truncated thread"
        )

    def _parse_comment(self, data: dict[str, Any], issue_number: IssueRef) -> IssueComment:
        """GitHub's comment JSON as the provider-neutral :class:`IssueComment`."""
        user = data.get("user")
        author = user.get("login", "") if isinstance(user, dict) else str(user or "")
        created = data.get("created_at")
        return IssueComment(
            id=str(data.get("id", "")),
            issue_number=issue_number,
            author=author,
            body=data.get("body") or "",
            created_at=_parse_datetime(created),
            updated_at=_parse_datetime(data.get("updated_at") or created),
            url=data.get("html_url") or "",
            provider=ProviderType.GITHUB,
            raw_data=data,
        )

    async def get_repository_info(self) -> dict[str, Any]:
        """One cheap authenticated read of the repository (RFC-0020 §3.3 verify).

        The canonical providers all expose this, so the tenant git-config verify
        is the same single call on every host — and it is the *right* call: it
        proves in one round trip that the base URL resolves, the credential is
        accepted, and the project exists and is visible to it.
        """
        async with self._client() as client:
            return await self._repository_info(client)

    async def _repository_info(self, client: httpx.AsyncClient) -> dict[str, Any]:
        resp = await client.get(f"/repos/{self._repo}")
        resp.raise_for_status()
        info = resp.json()
        return dict(info) if isinstance(info, dict) else {}

    def _notes_route(self, suffix: str = "") -> str:
        if (
            self._base_url != GITHUB_NOTES_API
            or not github_notes_slug(self._repo)
            or not self._token
        ):
            raise GitHubNotesError("unsupported GitHub notes destination")
        return f"/repos/{self._repo}{suffix}"

    async def notes_repository(self) -> GitHubNotesRepository:
        self._notes_route()
        async with self._client(trust_env=False) as client:
            info = await self._repository_info(client)
        slug, url, visibility, branch = (
            info.get(key) for key in ("full_name", "html_url", "visibility", "default_branch")
        )
        if (
            not isinstance(slug, str)
            or not github_notes_slug(slug)
            or slug.lower() != self._repo.lower()
            or url != f"https://{GITHUB_NOTES_HOST}/{slug}"
            or visibility not in ("private", "public")
            or info.get("private") is not (visibility == "private")
            or not isinstance(branch, str)
            or not 1 <= len(branch) <= _NOTES_BRANCH_LIMIT
            or any(part in ("", ".", "..") for part in branch.split("/"))
        ):
            raise GitHubNotesError("unconfirmed GitHub identity or visibility")
        return GitHubNotesRepository(_notes_number(info.get("id")), url, visibility, branch)

    async def notes_base_head(self, branch: str) -> str:
        self._notes_route()
        async with self._client(trust_env=False) as client:
            return _notes_sha(await self._branch_head(client, self._repo, branch))

    async def _notes_ref(self, client: httpx.AsyncClient, branch: str) -> str | None:
        suffix = f"/git/ref/heads/{quote(branch, safe='')}"
        resp = await client.get(self._notes_route(suffix))
        if resp.status_code == _HTTP_NOT_FOUND:
            return None
        resp.raise_for_status()
        return self._notes_ref_sha(resp.json(), branch)

    async def notes_require_branch(self, branch: str, sha: str) -> None:
        async with self._client(trust_env=False) as client:
            if await self._notes_ref(client, branch) != sha:
                raise GitHubNotesConflictError("the notes branch changed")

    @staticmethod
    def _notes_ref_sha(data: Any, branch: str) -> str:
        ref = _notes_object(data)
        target = _notes_object(ref.get("object"))
        if ref.get("ref") != f"refs/heads/{branch}" or target.get("type") != "commit":
            raise GitHubNotesError("invalid GitHub branch ref")
        return _notes_sha(target.get("sha"))

    async def _notes_pages(
        self, client: httpx.AsyncClient, suffix: str, **filters: str
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for page in range(1, _NOTES_MAX_PAGES + 1):
            resp = await client.get(
                self._notes_route(suffix),
                params={**filters, "per_page": _NOTES_PAGE_SIZE, "page": page},
            )
            resp.raise_for_status()
            batch = _notes_objects(resp.json())
            links = resp.links
            has_next = "next" in links
            if (
                len(batch) > _NOTES_PAGE_SIZE
                or (resp.headers.get("link") and not links)
                or links.keys() - {"first", "prev", "next", "last"}
            ):
                raise GitHubNotesError("invalid GitHub pagination")
            try:
                if has_next and int(httpx.URL(links["next"]["url"]).params["page"]) != page + 1:
                    raise GitHubNotesError("unexpected GitHub next page")
                if "last" in links:
                    last = int(httpx.URL(links["last"]["url"]).params["page"])
                    if last < page or (last > page) != has_next:
                        raise GitHubNotesError("incomplete GitHub pagination")
            except (KeyError, ValueError, httpx.InvalidURL) as exc:
                raise GitHubNotesError("invalid GitHub pagination") from exc
            collected.extend(batch)
            if not has_next:
                if len(batch) < _NOTES_PAGE_SIZE:
                    return collected
                # A full page without a next link needs an explicit end check.
            elif len(batch) != _NOTES_PAGE_SIZE:
                raise GitHubNotesError("incomplete GitHub page")
        raise GitHubNotesError("GitHub listing exceeded the publication bound")

    async def _notes_pr(self, client: httpx.AsyncClient, number: int) -> dict[str, Any]:
        resp = await client.get(self._notes_route(f"/pulls/{number}"))
        resp.raise_for_status()
        pr = _notes_object(resp.json())
        if _notes_number(pr.get("number")) != number:
            raise GitHubNotesError("invalid GitHub pull request number")
        return pr

    async def _notes_pr_files(
        self, client: httpx.AsyncClient, number: int, count: int
    ) -> list[dict[str, Any]]:
        if count >= _PR_FILES_LIMIT or count > _NOTES_PAGE_SIZE * _NOTES_MAX_PAGES:
            raise GitHubNotesError("GitHub pull request file list may be incomplete")
        files = await self._notes_pages(client, f"/pulls/{number}/files")
        paths = set()
        for entry in files:
            name, status, previous = (
                entry.get(key) for key in ("filename", "status", "previous_filename")
            )
            if (
                not isinstance(name, str)
                or not name
                or name in paths
                or status not in _GITHUB_FILE_STATUSES
                or (status == "renamed" and previous is None)
                or (previous is not None and (not isinstance(previous, str) or not previous))
            ):
                raise GitHubNotesError("invalid GitHub pull request file")
            paths.add(name)
        if len(files) != count:
            raise GitHubNotesError("incomplete GitHub pull request file list")
        return files

    @staticmethod
    def _notes_pr_side(pr: dict[str, Any], side: str, repo_id: int, branch: str) -> dict[str, Any]:
        ref = _notes_object(pr.get(side))
        if (
            ref.get("ref") != branch
            or _notes_number(_notes_object(ref.get("repo")).get("id")) != repo_id
        ):
            raise GitHubNotesError("unconfirmed GitHub pull request ref")
        _notes_sha(ref.get("sha"))
        return ref

    async def _notes_check_pr_conflicts(
        self, client: httpx.AsyncClient, repo_id: int, base: str, path: str
    ) -> None:
        seen = set()
        for summary in await self._notes_pages(client, "/pulls", state="open", base=base):
            number = _notes_number(summary.get("number"))
            if number in seen:
                raise GitHubNotesError("duplicate GitHub pull request")
            seen.add(number)
            listed_base = self._notes_pr_side(summary, "base", repo_id, base)["sha"]
            listed_head = _notes_sha(_notes_object(summary.get("head")).get("sha"))
            pr = await self._notes_pr(client, number)
            current_base = self._notes_pr_side(pr, "base", repo_id, base)["sha"]
            if (
                summary.get("state") != "open"
                or pr.get("state") != "open"
                or current_base != listed_base
                or _notes_sha(_notes_object(pr.get("head")).get("sha")) != listed_head
            ):
                raise GitHubNotesError("GitHub pull request changed during listing")
            files = await self._notes_pr_files(
                client, number, _notes_number(pr.get("changed_files"), zero=True)
            )
            if any(path in (entry["filename"], entry.get("previous_filename")) for entry in files):
                raise GitHubNotesConflictError("an open pull request uses the notes path")

    async def _notes_commit(self, client: httpx.AsyncClient, sha: str) -> dict[str, Any]:
        resp = await client.get(self._notes_route(f"/commits/{_notes_sha(sha)}"))
        resp.raise_for_status()
        commit = _notes_object(resp.json())
        if (
            commit.get("sha") != sha
            or "next" in resp.links
            or (resp.headers.get("link") and not resp.links)
        ):
            raise GitHubNotesError("invalid or incomplete GitHub commit")
        return commit

    async def _notes_tree_entry(
        self, client: httpx.AsyncClient, tree: str, name: str
    ) -> dict[str, Any] | None:
        resp = await client.get(self._notes_route(f"/git/trees/{_notes_sha(tree)}"))
        resp.raise_for_status()
        data = _notes_object(resp.json())
        if data.get("sha") != tree or data.get("truncated") is not False:
            raise GitHubNotesError("invalid or incomplete GitHub tree")
        entries = _notes_objects(data.get("tree"))
        names = [entry.get("path") for entry in entries]
        if any(not isinstance(path, str) or not path or "/" in path for path in names) or len(
            set(names)
        ) != len(names):
            raise GitHubNotesError("invalid GitHub tree entries")
        return next((entry for entry in entries if entry["path"] == name), None)

    async def _notes_path_entry(
        self, client: httpx.AsyncClient, commit: dict[str, Any], path: str
    ) -> dict[str, Any] | None:
        tree = _notes_object(_notes_object(commit.get("commit")).get("tree"))
        directory, name = path.split("/")
        parent = await self._notes_tree_entry(client, _notes_sha(tree.get("sha")), directory)
        if parent is None:
            return None
        if parent.get("type") != "tree" or parent.get("mode") != "040000":
            raise GitHubNotesConflictError("the notes directory path is occupied")
        return await self._notes_tree_entry(client, _notes_sha(parent.get("sha")), name)

    async def notes_preflight(  # noqa: PLR0913 — expected repository, ref and path metadata
        self,
        repo_id: int,
        base: str,
        base_sha: str,
        branch: str,
        path: str,
        *,
        expected_branch_sha: str | None = None,
    ) -> None:
        async with asyncio.timeout(_NOTES_HTTP_BUDGET), self._client(trust_env=False) as client:
            commit = await self._notes_commit(client, base_sha)
            if await self._notes_path_entry(client, commit, path) is not None:
                raise GitHubNotesConflictError("the default branch already has the notes path")
            actual = await self._notes_ref(client, branch)
            if actual != expected_branch_sha:
                raise GitHubNotesConflictError("the notes branch is already present or changed")
            await self._notes_check_pr_conflicts(client, repo_id, base, path)

    async def notes_create_branch(self, branch: str, base_sha: str) -> None:
        async with self._client(trust_env=False) as client:
            resp = await client.post(
                self._notes_route("/git/refs"),
                json={"ref": f"refs/heads/{branch}", "sha": base_sha},
            )
            resp.raise_for_status()
            if (
                resp.status_code != HTTPStatus.CREATED
                or self._notes_ref_sha(resp.json(), branch) != base_sha
            ):
                raise GitHubNotesError("unconfirmed GitHub branch creation")

    async def notes_create_file(self, branch: str, path: str, content: bytes) -> str:
        async with self._client(trust_env=False) as client:
            resp = await client.put(
                self._notes_route(f"/contents/{path}"),
                json={
                    "branch": branch,
                    "message": "Publish approved standup notes",
                    "content": base64.b64encode(content).decode("ascii"),
                },
            )
            resp.raise_for_status()
            if resp.status_code != HTTPStatus.CREATED:
                raise GitHubNotesError("unconfirmed GitHub file creation")
            return _notes_sha(_notes_object(_notes_object(resp.json()).get("commit")).get("sha"))

    async def _notes_verify_commit(
        self, client: httpx.AsyncClient, head: str, base_sha: str, path: str, digest: str
    ) -> str:
        commit = await self._notes_commit(client, head)
        parents, files = (_notes_objects(commit.get(key)) for key in ("parents", "files"))
        if (
            len(parents) != 1
            or parents[0].get("sha") != base_sha
            or len(files) != 1
            or not self._notes_file_added(files[0], path)
        ):
            raise GitHubNotesError("unexpected GitHub publication commit")
        entry = await self._notes_path_entry(client, commit, path)
        if entry is None or entry.get("type") != "blob" or entry.get("mode") != "100644":
            raise GitHubNotesError("publication is not a regular file")
        blob_sha = _notes_sha(entry.get("sha"))
        resp = await client.get(self._notes_route(f"/git/blobs/{blob_sha}"))
        resp.raise_for_status()
        blob = _notes_object(resp.json())
        size = _notes_number(blob.get("size"), zero=True)
        encoded = blob.get("content")
        if (
            blob.get("sha") != blob_sha
            or blob.get("encoding") != "base64"
            or size > NOTES_MAX_BYTES
            or not isinstance(encoded, str)
            or len(encoded) > 2 * NOTES_MAX_BYTES
        ):
            raise GitHubNotesError("invalid GitHub publication blob")
        decoded = base64.b64decode(encoded.replace("\n", ""), validate=True)
        actual = sha256(decoded).hexdigest()
        if len(decoded) != size or actual != digest:
            raise GitHubNotesError("GitHub publication bytes differ")
        return actual

    @staticmethod
    def _notes_file_added(entry: dict[str, Any], path: str) -> bool:
        return (
            entry.get("filename") == path
            and entry.get("status") == "added"
            and entry.get("previous_filename") is None
        )

    async def notes_verify_commit(self, head: str, base_sha: str, path: str, digest: str) -> None:
        async with asyncio.timeout(_NOTES_HTTP_BUDGET), self._client(trust_env=False) as client:
            await self._notes_verify_commit(client, head, base_sha, path, digest)

    async def notes_create_pr(self, branch: str, base: str) -> int:
        async with self._client(trust_env=False) as client:
            resp = await client.post(
                self._notes_route("/pulls"),
                json={
                    "head": branch,
                    "base": base,
                    "title": "Publish approved standup notes",
                    "body": "Publishes the approved standup notes for this date.",
                },
            )
            resp.raise_for_status()
            if resp.status_code != HTTPStatus.CREATED:
                raise GitHubNotesError("unconfirmed GitHub pull request creation")
            return _notes_number(_notes_object(resp.json()).get("number"))

    async def notes_verify_pr(  # noqa: PLR0913 — persisted publication identity
        self,
        repo: GitHubNotesRepository,
        branch: str,
        base: str,
        base_sha: str,
        head: str,
        path: str,
        digest: str,
        *,
        number: int | None = None,
    ) -> GitHubNotesPullRequest:
        async with asyncio.timeout(_NOTES_HTTP_BUDGET), self._client(trust_env=False) as client:
            if number is None:
                owner = repo.url.rsplit("/", 2)[1]
                prs = await self._notes_pages(
                    client, "/pulls", state="all", head=f"{owner}:{branch}"
                )
                if len(prs) != 1:
                    raise GitHubNotesError("unconfirmed GitHub publication pull request")
                number = _notes_number(prs[0].get("number"))
            pr = await self._notes_pr(client, number)
            self._notes_pr_side(pr, "base", repo.id, base)
            url = f"{repo.url}/pull/{number}"
            if (
                pr.get("state") not in ("open", "closed")
                or pr.get("html_url") != url
                or self._notes_pr_side(pr, "head", repo.id, branch).get("sha") != head
                or _notes_number(pr.get("changed_files"), zero=True) != 1
            ):
                raise GitHubNotesError("unexpected GitHub publication pull request")
            files = await self._notes_pr_files(client, number, 1)
            if not self._notes_file_added(files[0], path):
                raise GitHubNotesError("unexpected GitHub publication pull request diff")
            actual = await self._notes_verify_commit(client, head, base_sha, path, digest)
            return GitHubNotesPullRequest(number, url, actual)

    def _parse_issue(self, issue: Any) -> IssueData:
        """GitHub's issue JSON as provider-neutral :class:`IssueData`.

        The number is the one field with no safe default: without it the caller
        cannot name the issue it just created, so a response missing it is an
        error rather than a card pointing at nothing.
        """
        issue = dict(issue) if isinstance(issue, dict) else {}
        number = issue.get("number")
        if not isinstance(number, int):
            raise ValueError(f"{self._repo}: response carried no issue number")
        return IssueData(
            number=str(number),
            title=str(issue.get("title") or ""),
            body=str(issue.get("body") or ""),
            author=str((issue.get("user") or {}).get("login") or ""),
            state=str(issue.get("state") or ""),
            labels=[
                name
                for label in issue.get("labels") or []
                if isinstance(
                    name := (label.get("name") if isinstance(label, dict) else label), str
                )
            ],
            created_at=_parse_datetime(issue.get("created_at")),
            updated_at=_parse_datetime(issue.get("updated_at")),
            url=str(issue.get("html_url") or ""),
            assignees=[
                login
                for user in issue.get("assignees") or []
                if isinstance(login := (user.get("login") if isinstance(user, dict) else user), str)
            ],
            milestone=_milestone_title(issue.get("milestone")),
            provider=ProviderType.GITHUB,
            raw_data=issue,
        )


def _issue_number_from_url(url: str) -> IssueRef | None:
    """Recover the issue number from a comment's ``issue_url``.

    The repository-wide comments endpoint does not carry the issue number as a
    field; the only link back is the URL it was made against.
    """
    tail = (url or "").rstrip("/").rsplit("/", 1)[-1]
    return str(int(tail)) if tail.isdigit() else None


def _milestone_title(milestone: Any) -> str | None:
    """GitHub's milestone object as the title the card stores (RFC-0020 §3.6)."""
    if isinstance(milestone, dict):
        title = milestone.get("title")
        return title if isinstance(title, str) else None
    return milestone if isinstance(milestone, str) else None


def _parse_datetime(value: Any) -> datetime:
    """Mirrors the canonical providers' tolerant parse: a missing/odd timestamp is
    not worth failing a sync over, since the board mirrors none of them."""
    if not isinstance(value, str):
        return datetime.now(UTC)
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)


async def update_issue_body(
    provider: IssueProvider, number: IssueRef, body: str, *, snapshot: IssueData | None = None
) -> IssueData:
    """Replace an issue's whole body on the hosts that can (CFactory#585).

    A module function rather than a protocol method: the vendored providers must
    keep satisfying :class:`IssueProvider` unedited, so the GitLab write is made
    here through the provider's own client.
    """
    if isinstance(provider, HttpGitHubProvider):
        return await provider.update_issue_body(number, body, snapshot=snapshot)
    if isinstance(provider, GitLabProvider):
        async with provider._client() as client:
            resp = await client.put(
                f"/api/v4/projects/{provider._project_id}/issues/{as_issue_int(number, 'GitLab')}",
                json={"description": body},
            )
            resp.raise_for_status()
            return provider._parse_issue_data(resp.json())
    raise NotImplementedError(f"{provider.provider_type.value}: issue body update is not supported")


async def fetch_issues(provider: IssueProvider, filters: IssueFilters) -> list[IssueData]:
    """``provider.fetch_issues``, except that GitLab, Jira and Azure DevOps are read here.

    shortcut: the vendored GitLabProvider reads one page, ignores ``since`` and
    filters labels after that page (Factory#4062). Drop this once the hub does
    all of that and it is re-vendored.

    Confidential issues are left out: the board has no way to keep a card from
    the tenant's other members.

    Jira and Azure DevOps are read here so that a cut run can be read on (#736).
    """
    if isinstance(provider, AzureDevOpsProvider):
        return await _ado_issues(provider, filters)
    if getattr(provider, "provider_type", None) == ProviderType.JIRA:
        return await _jira_issues(provider, filters)
    if not isinstance(provider, GitLabProvider):
        return await provider.fetch_issues(filters)
    # Oldest update first, so a run cut at ``limit`` can be read on from (#731).
    params: dict[str, Any] = {"confidential": "false", "order_by": "updated_at", "sort": "asc"}
    if filters.state != "all":
        params["state"] = "opened" if filters.state == "open" else filters.state
    if filters.labels:
        params["labels"] = ",".join(filters.labels)
    if filters.since is not None:
        params["updated_after"] = _stamp(filters.since)
    return await _gitlab_issue_pages(provider, params, filters.limit)


async def _jira_issues(provider: Any, filters: IssueFilters) -> list[IssueData]:
    """Every matching Jira issue is listed; the ``limit`` updated longest ago are kept.

    Listed by creation, which an edit cannot reorder, so no page slides past an
    issue. Ordering by update on the server would cut earlier, but pages of a list
    that reorders under the read can skip, and JQL compares times too coarsely to
    step through it safely.

    shortcut: a cut run lists the whole match (100 issues a request), and CFACTORY_IMPORT_MAX
    or more updated within one minute may be read again and again.

    shortcut: the JQL repeats the vendored ``JiraProvider.fetch_issues``, which
    stops at 5000 issues. Drop this once the hub orders and reads on (re-vendor).
    """
    from runners.github.providers.jira_provider import (  # noqa: PLC0415 — as _build_jira
        _FIELDS,
        _jql_quote,
        _label,
    )

    clauses = [f"project = {_jql_quote(provider.repo)}"]
    if filters.state != "all":
        clauses.append(f"statusCategory {'!=' if filters.state == 'open' else '='} Done")
    clauses += [f"labels = {_jql_quote(_label(name))}" for name in filters.labels]
    if filters.since is not None:
        clauses.append(f"updated >= {int(filters.since.timestamp() * 1000)}")
    params: dict[str, Any] = {
        "jql": " AND ".join(clauses) + " ORDER BY created ASC",
        "fields": _FIELDS,
        "maxResults": 100,
    }
    issues: list[IssueData] = []
    for _ in range(_JIRA_MAX_PAGES):
        page = await provider._request("GET", "/search/jql", "fetch_issues", params=params)
        issues += [provider._parse_issue(item) for item in page.get("issues") or []]
        # Trimmed every page, so a large project is never held whole.
        issues = sorted(issues, key=lambda issue: issue.updated_at)[: filters.limit]
        if not page.get("nextPageToken"):
            return issues
        params["nextPageToken"] = page["nextPageToken"]
    raise RuntimeError("the Jira issue list does not end")


async def _ado_issues(provider: Any, filters: IssueFilters) -> list[IssueData]:
    """The ``limit`` work items changed longest ago, since ``filters.since``.

    WIQL answers every matching id at once, so there is nothing to page. A work
    item changed after that answer (``asOf``) is left for the next run: kept, it
    would take the mark past the ones the limit cut off. A work item that cannot
    be read fails the run, for the same reason.

    shortcut: CFACTORY_IMPORT_MAX or more changed in one second are read again and
    again. The vendored ``fetch_issues`` ignores ``since``; drop this once the hub
    does not (re-vendor).
    """
    where = [f"[System.TeamProject] = {_wiql_literal(provider._proj)}"]
    # Finished states differ per work item type; the vendored reader has the rule (#4064).
    finished = [
        (_wiql_literal(kind), ", ".join(map(_wiql_literal, states)))
        for kind, states in (await provider._finished_states()).items()
        if states
    ]
    if filters.state == "closed":
        if not finished:
            return []
        kinds = (f"([System.WorkItemType] = {k} AND [System.State] IN ({s}))" for k, s in finished)
        where.append(f"({' OR '.join(kinds)})")
    elif filters.state == "open":
        where += [
            f"([System.WorkItemType] <> {k} OR [System.State] NOT IN ({s}))" for k, s in finished
        ]
    if filters.since is not None:
        where.append(f"[System.ChangedDate] >= '{_stamp(filters.since)}'")
    query = (
        f"SELECT [System.Id] FROM workitems WHERE {' AND '.join(where)} "  # noqa: S608 — WIQL, escaped
        "ORDER BY [System.ChangedDate] ASC"
    )
    url = (
        f"{provider._base_url}/{provider._org}/{provider._proj}"
        f"/_apis/wit/wiql?api-version=7.1&timePrecision=true&$top={filters.limit}"
    )
    async with provider._client() as client:
        response = await client.post(url, json={"query": query})
        response.raise_for_status()
    found = response.json()
    as_of = datetime.fromisoformat(found["asOf"])
    issues = [await provider.fetch_issue(ref["id"]) for ref in found["workItems"][: filters.limit]]
    return [issue for issue in issues if issue.updated_at <= as_of]


async def confidential_issue_numbers(provider: IssueProvider) -> set[str]:
    """Every GitLab issue that is confidential now, so its thread is not read.

    Raises rather than answer with part of the list: a missed one would be copied.
    """
    if not isinstance(provider, GitLabProvider):
        return set()
    limit = _ISSUE_RECOVERY_MAX_PAGES * _GITLAB_PAGE_SIZE
    issues = await _gitlab_issue_pages(provider, {"confidential": "true"}, limit)
    if len(issues) >= limit:
        raise RuntimeError("too many confidential issues to list")
    return {str(issue.number) for issue in issues}


async def _gitlab_issue_pages(
    provider: GitLabProvider, params: dict[str, Any], limit: int
) -> list[IssueData]:
    # Checked here too: a proxy or host that drops the parameter must not leak (#724).
    confidential = params["confidential"] == "true"
    # The confidential list asks for no order, so it has no time to move on from
    # and keeps #724's page count.
    ordered = "order_by" in params
    # A read that moves on in time reads some issues twice: up to three requests
    # for a page of new ones, so the ordered list gets four times the count.
    cap = max(_ISSUE_RECOVERY_MAX_PAGES, limit // _GITLAB_PAGE_SIZE) * (4 if ordered else 1)
    issues: dict[Any, IssueData] = {}  # by number: a re-read one moves to the end
    async with provider._client() as client:
        page: int | None = 1
        previous = None
        requests = 0
        while page and len(issues) < limit:
            requests += 1
            if requests > cap:
                raise RuntimeError("too many issue pages; does the host filter them?")
            resp = await client.get(
                f"/api/v4/projects/{provider._project_id}/issues",
                params={**params, "per_page": _GITLAB_PAGE_SIZE, "page": page},
            )
            resp.raise_for_status()
            batch = resp.json()
            for item in batch:
                if _past_the_count(item, params.get("updated_after"), page):
                    continue
                if bool(item.get("confidential")) is confidential:
                    issue = provider._parse_issue_data(item)
                    issues.pop(issue.number, None)
                    issues[issue.number] = issue
            if not ordered:
                page = page + 1 if len(batch) >= _GITLAB_PAGE_SIZE else None
                continue
            # Only a counted page can repeat: a new time may answer the same issues.
            _check_new_page(batch, previous if page > 1 else None)
            previous = batch
            page = _next_page(params, "updated_after", batch, page, _GITLAB_PAGE_SIZE)
    return list(issues.values())[:limit]


async def add_issue_comment(provider: IssueProvider, number: IssueRef, body: str) -> int:
    """POST one comment to an issue and return its id (#722).

    Never the vendored ``add_comment``: it tries the merge or pull request with
    the same number first and can post twice.
    """
    if isinstance(provider, HttpGitHubProvider):
        path = f"/repos/{provider.repo}/issues/{as_issue_int(number, 'GitHub')}/comments"
        client = provider._client()
    elif isinstance(provider, GitLabProvider):
        iid = as_issue_int(number, "GitLab")
        path = f"/api/v4/projects/{provider._project_id}/issues/{iid}/notes"
        client = provider._client()
    else:
        raise NotImplementedError(
            f"{provider.provider_type.value}: issue comments are not supported"
        )
    async with client:
        resp = await client.post(path, json={"body": body})
        resp.raise_for_status()
        data = resp.json()
    comment_id = data.get("id") if isinstance(data, dict) else None
    if not isinstance(comment_id, int) or isinstance(comment_id, bool):
        raise ValueError("The provider did not return a comment id")
    return comment_id


def build_provider(
    target: GitTarget,
    project: str,
    *,
    transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
) -> IssueProvider:
    """The provider the TENANT's git config names, pointed at *project*.

    ``target`` is the resolved tenant configuration (RFC-0020 §3.3) — a stored
    row, or the deployment environment for a tenant that has none. It supplies
    the host kind, the base URL (so a self-hosted GitLab or GitHub Enterprise
    works) and the credential.

    ``project`` is passed separately rather than read off the target because the
    two differ on the path that matters most: adopting an issue uses the CARD's
    own project, not the tenant's configured one, so a card can point at a repo
    the board does not itself sync with.

    Raises ``ValueError`` on an unknown provider or a project path the provider
    cannot address — both are configuration errors, and the caller turns them into
    a visible ``github_sync_error`` on the card rather than a 500.

    **This is the credential injection point (RFC-0020 §3.4).** The target does
    not carry a token; it carries a handle, and the plaintext is fetched HERE,
    once, for the provider about to be built. Nothing above this line has it,
    nothing holds it after the provider is collected, and the fetch is what
    writes the audit entry. Every provider takes it as an explicit argument —
    there is no ambient-auth path in this backend to defend (see the module
    docstring on why ``gh`` is not used), so the leak surface is logs, exception
    text and API responses, and that is where the guards are.
    """
    kind = (target.provider or ProviderType.GITHUB.value).strip().lower()
    token = target.credential.token()
    # SSRF (#412). The stored base_url is caller-chosen and every branch below
    # hands it a real credential, so it is checked HERE, where it is read, and
    # the checked return value is what flows on.
    base_url = safe_git_base_url(target.base_url)

    if kind == ProviderType.GITHUB.value:
        return HttpGitHubProvider(
            project,
            token,
            base_url or PROVIDER_DEFAULT_BASE_URL[ProviderType.GITHUB.value],
            _async_transport(transport),
        )

    if kind == ProviderType.GITLAB.value:
        kwargs: dict[str, Any] = {"_token": token}
        if base_url:
            kwargs["_base_url"] = gitlab_web_root(base_url)
        return get_provider(ProviderType.GITLAB, project, **kwargs)

    if kind == ProviderType.AZURE_DEVOPS.value:
        parts = project.split("/")
        if len(parts) != _ADO_PATH_PARTS:
            raise ValueError(f"azure_devops needs 'organization/project/repo', got {project!r}")
        organization, ado_project, repo = parts
        ado: dict[str, Any] = {
            "_pat": token,
            "_organization": organization,
            "_project": ado_project,
        }
        if base_url:
            ado["_base_url"] = base_url
        return get_provider(ProviderType.AZURE_DEVOPS, repo, **ado)

    if kind == JIRA:
        return _build_jira(project, base_url, token, transport)

    raise ValueError(f"unknown git provider: {kind!r} (expected one of {SUPPORTED_PROVIDERS})")


def _build_jira(
    project: str,
    base_url: str | None,
    token: str | None,
    transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None,
) -> IssueProvider:
    """A Jira work-item provider (RFC-0022 Phase 3), behind the feature flag.

    The flag is checked here as well as at connection create: a connection stored
    while it was on must stop working when it is switched off.
    """
    if not get_settings().jira_enabled:
        raise ValueError("jira is disabled on this deployment (CFACTORY_JIRA_ENABLED)")
    if not base_url:
        raise ValueError("a jira connection needs base_url: the Jira Cloud site root")
    credential = decode_jira_credential(token)
    try:
        from runners.github.providers.jira_provider import JiraProvider  # noqa: PLC0415
    except ImportError:
        # shortcut: until runners/github is re-vendored from the hub (plan step 5),
        # the provider is not in this image; say so rather than failing obscurely.
        raise ValueError(
            "the Jira provider is not vendored into this build yet (Factory#3775 plan step 5)"
        ) from None
    return JiraProvider(
        _repo=project,
        _email=credential.email,
        _api_token=credential.api_token,
        _base_url=base_url,
        _transport=_async_transport(transport),
    )
