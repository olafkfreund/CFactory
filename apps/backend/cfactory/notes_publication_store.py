"""Durable, tenant-scoped publication history and cross-tenant path claims."""

from __future__ import annotations

from sqlalchemy import BigInteger, Integer, String, UniqueConstraint, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from .db import Base


class NotesPublicationRow(Base):
    __tablename__ = "notes_publications"
    __table_args__ = (
        UniqueConstraint("tenant_id", "operation_id", name="uq_notes_publication_operation"),
        UniqueConstraint(
            "host", "github_repository_id", "claimed_path", name="uq_notes_publication_path"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(128))
    operation_id: Mapped[str] = mapped_column(String(36))
    fingerprint: Mapped[str] = mapped_column(String(64))
    project_id: Mapped[str] = mapped_column(String(128))
    repository_id: Mapped[int] = mapped_column(Integer)
    connection_id: Mapped[int] = mapped_column(Integer)
    host: Mapped[str] = mapped_column(String(32))
    github_repository_id: Mapped[int] = mapped_column(BigInteger)
    repository_url: Mapped[str] = mapped_column(String(270))
    visibility: Mapped[str] = mapped_column(String(7))
    path: Mapped[str] = mapped_column(String(22))
    claimed_path: Mapped[str | None] = mapped_column(String(22))
    content_sha256: Mapped[str] = mapped_column(String(64))
    branch: Mapped[str] = mapped_column(String(64))
    base_branch: Mapped[str] = mapped_column(String(255))
    base_sha: Mapped[str] = mapped_column(String(40))
    head_sha: Mapped[str | None] = mapped_column(String(40))
    phase: Mapped[str] = mapped_column(String(24))
    pull_request_number: Mapped[int | None] = mapped_column(BigInteger)


class NotesPublicationStore:
    def __init__(self, sessions: sessionmaker[Session], tenant: str) -> None:
        self._sessions = sessions
        self._tenant = tenant

    def _lookup(self, session: Session, operation_id: str) -> NotesPublicationRow | None:
        return session.scalar(
            select(NotesPublicationRow).where(
                NotesPublicationRow.tenant_id == self._tenant,
                NotesPublicationRow.operation_id == operation_id,
            )
        )

    def get(self, operation_id: str) -> NotesPublicationRow | None:
        with self._sessions() as session:
            return self._lookup(session, operation_id)

    def claim(self, row: NotesPublicationRow) -> tuple[NotesPublicationRow, bool]:
        """Commit before returning ownership. A collision never grants ownership."""
        row.tenant_id = self._tenant
        row.claimed_path = row.path
        row.phase = "claimed"
        try:
            with self._sessions.begin() as session:
                session.add(row)
            return row, True
        except IntegrityError:
            # The failed insert can only collide with the operation or path.
            # Keep a conflict row even if the path winner just released its claim.
            try:
                with self._sessions.begin() as session:
                    existing = self._lookup(session, row.operation_id)
                    if existing is not None:
                        return existing, False
                    row.claimed_path = None
                    row.phase = "conflict"
                    session.add(row)
                return row, False
            except IntegrityError:
                existing = self.get(row.operation_id)
                if existing is None:
                    raise
                return existing, False

    def advance(
        self,
        row: NotesPublicationRow,
        phase: str,
        *,
        head_sha: str | None = None,
        pull_request_number: int | None = None,
    ) -> None:
        transitions = {
            "claimed": ("branch_dispatched", "no-write", "conflict"),
            "branch_dispatched": ("file_dispatched",),
            "file_dispatched": ("file_verified",),
            "file_verified": ("pr_dispatched",),
            "pr_dispatched": ("succeeded",),
        }
        if phase not in transitions.get(row.phase, ()):
            raise ValueError("invalid publication transition")
        fields: dict[str, str | int | None] = {"phase": phase}
        if phase in ("no-write", "conflict"):
            fields["claimed_path"] = None
        if phase == "file_verified":
            if head_sha is None:
                raise ValueError("missing verified head")
            fields["head_sha"] = head_sha
        if phase == "succeeded":
            if pull_request_number is None:
                raise ValueError("missing verified pull request")
            fields["pull_request_number"] = pull_request_number
        with self._sessions.begin() as session:
            result = session.execute(
                update(NotesPublicationRow)
                .where(
                    NotesPublicationRow.id == row.id,
                    NotesPublicationRow.tenant_id == self._tenant,
                    NotesPublicationRow.claimed_path == row.path,
                    NotesPublicationRow.phase == row.phase,
                )
                .values(**fields)
            )
            if not isinstance(result, CursorResult) or result.rowcount != 1:
                raise ValueError("invalid publication transition")
        for name, value in fields.items():
            setattr(row, name, value)
