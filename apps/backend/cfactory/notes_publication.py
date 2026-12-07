"""Publish one approved standup file through a tenant's GitHub connection."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from .audit import redact_actor
from .card_ops import AuditContext
from .cards import CardStore
from .git_config import GITHUB
from .git_connections import resolved_base_url
from .git_providers import (
    GITHUB_NOTES_API,
    GITHUB_NOTES_HOST,
    NOTES_MAX_BYTES,
    GitHubNotesConflictError,
    GitHubNotesError,
    GitHubNotesPullRequest,
    GitHubNotesRepository,
    HttpGitHubProvider,
    github_notes_slug,
    run_sync,
)
from .notes_publication_store import NotesPublicationRow
from .projects import list_projects

_DESTINATION_KEYS = {"project_id", "repository_id"}
_PUBLICATION_KEYS = _DESTINATION_KEYS | {
    "operation_id",
    "repository_url",
    "github_repository_id",
    "visibility",
    "path",
    "content",
    "content_sha256",
}
_REPO_PREFIX = f"https://{GITHUB_NOTES_HOST}/"


class PublicationRefusedError(ValueError):
    """Invalid input or an unauthorized publication destination."""


def _id(value: Any, ceiling: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value < ceiling:
        raise PublicationRefusedError
    return value


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise PublicationRefusedError
    return value


def _operation_id(value: Any) -> str:
    text = _text(value, 36)
    try:
        parsed = UUID(text)
    except ValueError as exc:
        raise PublicationRefusedError from exc
    if str(parsed) != text or not parsed.int:
        raise PublicationRefusedError
    return text


def _outcome(status: str, operation_id: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"outcome": status}
    if operation_id is not None:
        result["operation_id"] = operation_id
    return result


def _success(row: NotesPublicationRow, pr: GitHubNotesPullRequest) -> dict[str, Any]:
    return {
        **_outcome("succeeded", row.operation_id),
        "repository_id": row.repository_id,
        "github_repository_id": row.github_repository_id,
        "path": row.path,
        "content_sha256": pr.content_sha256,
        "pull_request_number": pr.number,
        "pull_request_url": pr.url,
    }


class NotesPublicationService:
    def __init__(  # noqa: PLR0913 — the mounted credential is optional for existing callers.
        self,
        cards: CardStore,
        audit: AuditContext,
        public_allowlist: Mapping[str, Sequence[int]],
        transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
        *,
        private_allowlist: Mapping[str, Sequence[int]] | None = None,
        github_token_file: Path | None = None,
    ) -> None:
        self._cards = cards
        self._audit = audit
        self._public_allowlist = public_allowlist
        self._private_allowlist = private_allowlist
        self._github_token_file = github_token_file
        self._transport = transport
        self._ledger = cards.notes_publications()

    def _public_allowed(self, project: str, repo: GitHubNotesRepository) -> bool:
        return repo.id in self._public_allowlist.get(project, ())

    def _destination(
        self, project: str, repository_id: int, *, connection_id: int | None = None
    ) -> tuple[HttpGitHubProvider, GitHubNotesRepository, int]:
        if not any(
            item["id"] == project and repository_id in item["repository_ids"]
            for item in list_projects(self._cards)
        ):
            raise PublicationRefusedError
        repository = self._cards.repository(repository_id)
        connection = self._cards.connection(repository.connection_id)
        if (
            (connection_id is not None and connection_id != connection.id)
            or connection.provider != GITHUB
            or resolved_base_url(connection.provider, connection.base_url) != GITHUB_NOTES_API
            or not github_notes_slug(repository.project)
            or (
                self._transport is not None
                and not isinstance(self._transport, httpx.AsyncBaseTransport)
            )
        ):
            raise PublicationRefusedError
        token = self._github_token(project, connection.id)
        provider = HttpGitHubProvider(repository.project, token, GITHUB_NOTES_API, self._transport)
        try:
            repo = run_sync(provider.notes_repository())
        except GitHubNotesError as exc:
            raise PublicationRefusedError from exc
        if repo.visibility == "public" and (
            self._github_token_file is not None or not self._public_allowed(project, repo)
        ):
            raise PublicationRefusedError
        if (
            repo.visibility == "private"
            and self._private_allowlist is not None
            and repo.id not in self._private_allowlist.get(project, ())
        ):
            raise PublicationRefusedError
        return provider, repo, connection.id

    def _github_token(self, project: str, connection_id: int) -> str:
        if self._github_token_file is not None:
            if self._private_allowlist is None or not self._private_allowlist.get(project):
                raise PublicationRefusedError
            try:
                raw = self._github_token_file.read_bytes().decode("utf-8")
            except (OSError, UnicodeError):
                raise PublicationRefusedError from None
            # GitHub's bearer token must fit in an ASCII HTTP header.
            match = re.fullmatch(r"([!-~]+)(?:\r?\n)?", raw)
            if match is None:
                raise PublicationRefusedError
            return match[1]

        credential = self._cards.connection_credential(
            connection_id,
            actor=self._audit.actor,
            audit=self._audit.audit,
            required_install_target=(GITHUB, GITHUB_NOTES_API),
        )
        if credential.info.source not in ("tenant", "install"):
            raise PublicationRefusedError
        token = credential.token()
        if not token:
            raise PublicationRefusedError
        return token

    def destination(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if args.keys() != _DESTINATION_KEYS:
                raise PublicationRefusedError
            project = _text(args["project_id"], 128)
            repository_id = _id(args["repository_id"], 2**31)
            _, repo, _ = self._destination(project, repository_id)
            return {
                "repository_id": repository_id,
                "repository_url": repo.url,
                "github_repository_id": repo.id,
                "visibility": repo.visibility,
                "public_allowed": self._public_allowed(project, repo),
            }
        except Exception:  # noqa: BLE001 — provider, credential and DB errors are internal.
            return {"error": "notes publication unavailable"}

    def publish(self, args: dict[str, Any]) -> dict[str, Any]:
        operation_id = None
        try:
            operation_id = _operation_id(args.get("operation_id"))
            row, content = self._request(args, operation_id)
        except (ValueError, TypeError, AttributeError):
            return _outcome("refused", operation_id)
        try:
            existing = self._ledger.get(operation_id)
            if existing is not None:
                return self._replay(existing, row.fingerprint)
            provider, repo, row.connection_id = self._destination(row.project_id, row.repository_id)
            self._check_binding(row, repo)
            row.base_branch = repo.default_branch
            if row.base_branch == row.branch:
                raise PublicationRefusedError
            row.base_sha = run_sync(provider.notes_base_head(row.base_branch))
            claimed, owner = self._ledger.claim(row)
            if not owner:
                return self._replay(claimed, row.fingerprint)
        except PublicationRefusedError:
            return _outcome("refused", operation_id)
        except Exception:  # noqa: BLE001 — a failed lookup or claim cannot exclude another caller.
            return _outcome("unconfirmed", operation_id)
        return self._publish_claim(claimed, content)

    def _request(
        self, args: dict[str, Any], operation_id: str
    ) -> tuple[NotesPublicationRow, bytes]:
        if args.keys() != _PUBLICATION_KEYS:
            raise PublicationRefusedError
        project = _text(args["project_id"], 128)
        repository_id = _id(args["repository_id"], 2**31)
        github_id = _id(args["github_repository_id"], 2**63)
        url = _text(args["repository_url"], 270)
        if not url.startswith(_REPO_PREFIX) or not github_notes_slug(url[len(_REPO_PREFIX) :]):
            raise PublicationRefusedError
        visibility = args["visibility"]
        if visibility not in ("public", "private"):
            raise PublicationRefusedError
        path = _text(args["path"], 22)
        if not (match := re.fullmatch(r"standups/([0-9]{4}-[0-9]{2}-[0-9]{2})\.md", path)):
            raise PublicationRefusedError
        day = date.fromisoformat(match[1])
        text = args["content"]
        if not isinstance(text, str) or len(text) > NOTES_MAX_BYTES:
            raise PublicationRefusedError
        content = text.encode("utf-8")
        digest = sha256(content).hexdigest()
        if len(content) > NOTES_MAX_BYTES or args["content_sha256"] != digest:
            raise PublicationRefusedError
        fingerprint = sha256(
            json.dumps([project, repository_id, github_id, url, visibility, path, digest]).encode()
        ).hexdigest()
        return NotesPublicationRow(
            operation_id=operation_id,
            fingerprint=fingerprint,
            actor=redact_actor(self._audit.actor)[:128],
            project_id=project,
            repository_id=repository_id,
            host=GITHUB_NOTES_HOST,
            github_repository_id=github_id,
            repository_url=url,
            visibility=visibility,
            path=path,
            content_sha256=digest,
            branch=f"cfactory/standup-notes/{day.isoformat()}",
        ), content

    @staticmethod
    def _check_binding(row: NotesPublicationRow, repo: GitHubNotesRepository) -> None:
        if (repo.id, repo.url, repo.visibility) != (
            row.github_repository_id,
            row.repository_url,
            row.visibility,
        ):
            raise PublicationRefusedError

    def _bound_destination(
        self, row: NotesPublicationRow, *, writing: bool = False
    ) -> tuple[HttpGitHubProvider, GitHubNotesRepository]:
        provider, repo, _ = self._destination(
            row.project_id, row.repository_id, connection_id=row.connection_id
        )
        self._check_binding(row, repo)
        if writing and repo.default_branch != row.base_branch:
            raise PublicationRefusedError
        return provider, repo

    def _record(self, row: NotesPublicationRow, phase: str, status_code: int) -> None:
        self._audit.audit.record(
            actor=self._audit.actor,
            kind=f"notes_publication_{phase}",
            correlation_key=row.operation_id,
            target_service="github",
            endpoint=self._audit.endpoint,
            status_code=status_code,
            ok=True,
        )

    def _dispatch(self, row: NotesPublicationRow, phase: str) -> None:
        self._record(row, phase.removesuffix("_dispatched") + "_authorized", 202)
        self._ledger.advance(row, phase)

    def _publish_claim(self, row: NotesPublicationRow, content: bytes) -> dict[str, Any]:
        # A failed phase commit may have reached the database. Once dispatch is
        # attempted, keep the claim unless the stored phase proves it was pre-write.
        try:
            provider, _ = self._bound_destination(row, writing=True)
            run_sync(
                provider.notes_preflight(
                    row.github_repository_id, row.base_branch, row.base_sha, row.branch, row.path
                )
            )
            provider, _ = self._bound_destination(row, writing=True)
            if run_sync(provider.notes_base_head(row.base_branch)) != row.base_sha:
                return self._finish_without_write(row, "no-write")
            self._dispatch(row, "branch_dispatched")
            run_sync(provider.notes_create_branch(row.branch, row.base_sha))

            provider, _ = self._bound_destination(row, writing=True)
            run_sync(provider.notes_require_branch(row.branch, row.base_sha))
            self._dispatch(row, "file_dispatched")
            head = run_sync(provider.notes_create_file(row.branch, row.path, content))
            run_sync(provider.notes_verify_commit(head, row.base_sha, row.path, row.content_sha256))
            self._ledger.advance(row, "file_verified", head_sha=head)

            provider, _ = self._bound_destination(row, writing=True)
            run_sync(
                provider.notes_preflight(
                    row.github_repository_id,
                    row.base_branch,
                    run_sync(provider.notes_base_head(row.base_branch)),
                    row.branch,
                    row.path,
                    expected_branch_sha=head,
                )
            )
            provider, repo = self._bound_destination(row, writing=True)
            run_sync(provider.notes_require_branch(row.branch, head))
            self._dispatch(row, "pr_dispatched")
            number = run_sync(provider.notes_create_pr(row.branch, row.base_branch))
            pr = self._verify_pr(row, provider, repo, number=number)
            self._record(row, "succeeded", 201)
            self._ledger.advance(row, "succeeded", pull_request_number=pr.number)
            return _success(row, pr)
        except GitHubNotesConflictError:
            return self._finish_without_write(row, "conflict")
        except Exception:  # noqa: BLE001 — never forward request or upstream data.
            return self._finish_without_write(row, "no-write")

    def _finish_without_write(self, row: NotesPublicationRow, status: str) -> dict[str, Any]:
        if row.phase == "claimed":
            try:
                self._ledger.advance(row, status)
                return _outcome(status, row.operation_id)
            except Exception:  # noqa: BLE001 — a failed transition is unresolved.
                return _outcome("unconfirmed", row.operation_id)
        return _outcome("unconfirmed", row.operation_id)

    def _verify_pr(
        self,
        row: NotesPublicationRow,
        provider: HttpGitHubProvider,
        repo: GitHubNotesRepository,
        *,
        number: int | None = None,
    ) -> GitHubNotesPullRequest:
        if row.head_sha is None:
            raise ValueError("missing verified publication head")
        return run_sync(
            provider.notes_verify_pr(
                repo,
                row.branch,
                row.base_branch,
                row.base_sha,
                row.head_sha,
                row.path,
                row.content_sha256,
                number=number,
            )
        )

    def _replay(self, row: NotesPublicationRow, fingerprint: str) -> dict[str, Any]:
        if row.fingerprint != fingerprint:
            return _outcome("refused", row.operation_id)
        return self._result(row)

    def status(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if args.keys() != {"operation_id"}:
                return _outcome("unconfirmed")
            row = self._ledger.get(_operation_id(args["operation_id"]))
            if row is not None:
                return self._result(row)
        except Exception:  # noqa: BLE001 — indistinguishable from an inaccessible operation.
            return _outcome("unconfirmed")
        return _outcome("unconfirmed")

    def _result(self, row: NotesPublicationRow) -> dict[str, Any]:
        try:
            provider, repo = self._bound_destination(row)
            if row.phase in ("conflict", "no-write"):
                return _outcome(row.phase, row.operation_id)
            if row.phase == "claimed":
                return _outcome("pending", row.operation_id)
            if row.phase in ("pr_dispatched", "succeeded"):
                pr = self._verify_pr(row, provider, repo, number=row.pull_request_number)
                if row.pull_request_number is None or row.pull_request_number == pr.number:
                    return _success(row, pr)
            return _outcome("unconfirmed", row.operation_id)
        except Exception:  # noqa: BLE001 — unavailable and unauthorized reads are unresolved.
            return _outcome("unconfirmed")
