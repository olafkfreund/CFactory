"""Tenant-scoped git configuration (RFC-0020 §3.3).

Which git host the board talks to, and which project it syncs with, is a
**tenant-level resource** here rather than a process-global environment
variable. It is editable from the cockpit, and it is the single thing every
consumer reads: :mod:`cfactory.github_sync` (open/adopt an issue),
:mod:`cfactory.issue_import` (pull a repo's backlog in) and
:mod:`cfactory.card_intake` (dispatch a card into AIFactory/TFactory) all resolve
through :meth:`cfactory.cards.CardStore.git_target_for` and nowhere else.

**Phase 8 made it many, not one.** A tenant used to have exactly ONE
configuration row — one provider against one repository — which is wrong for any
organisation with repos on more than one host. :mod:`cfactory.git_connections`
holds the model that replaced it: many CONNECTIONS per tenant, many REPOSITORIES
per connection, one repository marked as the tenant default. What stays here is
the vocabulary both levels share (the supported providers, the default hosts, the
project/label/base-url validation, the derived status) plus the FLAT view the
pre-phase-8 endpoints and MCP tools still speak, which
:class:`cfactory.cards.CardStore` now serves from the tenant's default repository.

:class:`GitConfigRow` is the legacy table. Nothing writes it any more; it is read
exactly once, by :meth:`cfactory.cards.CardStore.adopt_legacy_git_config` at boot,
which turns each row into a connection plus a default repository.

**Why this exists at all.** Before it, the two questions a user most wants to
answer — "which repo does my board sync with?" and "which project do my builds
land in?" — could only be answered by an operator with a redeploy, and one of
the two env vars (``CFACTORY_INTAKE_PROJECT_ID``) was an opaque UUID with no
explanation anywhere in the portal.

**The environment is a SEED, not a source of truth.** On first boot
:meth:`cfactory.cards.CardStore.seed_git_config_from_env` materialises the
default tenant's row from the legacy env vars, exactly once; from then on the
stored row is authoritative and editable, and the env vars are ignored for that
tenant. A tenant that has no row yet still *resolves* against the env values, so
a deploy that never boots the seed — or a unit test that never writes a row —
behaves precisely as it did before this module existed. That fallback is the
one-release bridge; when the env vars are removed, resolution simply returns
``unconfigured`` until somebody fills the panel in.

**The credential is a separate resource, not a field here.** RFC-0020 §3.4
(phase 3) gives a tenant its own encrypted credential — see
:mod:`cfactory.credentials` — stored in its own table and reached through
:class:`~cfactory.credentials.Credential`, which carries *whether* there is one
and a way to fetch it for a single provider call. What this module holds is the
masked view (:class:`~cfactory.credentials.CredentialInfo`), and that is all any
read of a configuration ever sees. A deployment that still sets
``CFACTORY_GIT_PROVIDER_TOKEN`` keeps working: :func:`provider_token` is the
environment fallback for a tenant that has stored none, and a stored one wins.
``credential_missing`` is the status for a tenant that named a project and has no
usable credential to reach it with — absent, undecryptable, or rejected by the
host on the last verify.

**Two intake fields, not one.** RFC-0020 §3.3 lists one ``intake_project``,
described as "where intake files if different from the sync target". In this
codebase those are two different things in two different namespaces:

* ``intake_project`` — a git project path. Which repository the board *imports*
  issues from, when that differs from the one it opens issues in. Defaults to
  ``project``, which is the RFC's rule.
* ``aifactory_project_id`` — an AIFactory project UUID. What
  ``CFACTORY_INTAKE_PROJECT_ID`` has always actually held: the ``project_id``
  AIFactory's ``/api/tasks/from-issue`` and TFactory's ``/api/specs/ingest``
  both require and a card does not carry.

Defaulting the second to the first (as the RFC's single field would) would send
a repo path where a UUID is required, so they are kept apart and both are
editable in the panel.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from .config import DEFAULT_TENANT, Settings, get_settings
from .credentials import Credential, CredentialInfo, env_credential
from .db import Base

logger = logging.getLogger(__name__)

# The provider types the board can be pointed at. A subset of the canonical
# ProviderType: bitbucket/gitea are declared there but unimplemented, and
# offering a setting that only ever raises would be a lie in the config surface.
# Kept here rather than in git_providers so the config layer does not have to
# import the provider layer to validate a field.
GITHUB, GITLAB, AZURE_DEVOPS = "github", "gitlab", "azure_devops"
# Jira (RFC-0022 Phase 3) is NOT in SUPPORTED_PROVIDERS: it is accepted only while
# CFACTORY_JIRA_ENABLED is on (see validate_provider), so the advertised provider
# list, which the cockpit and MCP schemas render, never offers it by default.
JIRA = "jira"
JIRA_PROJECT_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
SUPPORTED_PROVIDERS: tuple[str, ...] = (GITHUB, GITLAB, AZURE_DEVOPS)
# RFC-0022 Phase 4: which kinds may serve each SIDE of a connection. All three
# kinds implement both protocols today; Jira joins the first tuple and Bitbucket
# the second when those providers land.
WORK_ITEM_PROVIDERS: tuple[str, ...] = SUPPORTED_PROVIDERS
CODE_PROVIDERS: tuple[str, ...] = SUPPORTED_PROVIDERS
# The provider of a work-item side whose referenced connection no longer exists.
# Not a kind and not "" (which build_provider reads as GitHub), so building a
# provider for it raises before any credential fetch or network call.
UNRESOLVED_PROVIDER = "unresolved"

# Where each provider talks when the tenant has not named a self-hosted instance.
# Present so a self-hosted GitLab / GitHub Enterprise / Azure DevOps Server works
# without a code change — that is the whole reason ``base_url`` is a field.
PROVIDER_DEFAULT_BASE_URL: dict[str, str] = {
    GITHUB: "https://api.github.com",
    GITLAB: "https://gitlab.com",
    AZURE_DEVOPS: "https://dev.azure.com",
}

# Azure DevOps addresses a repo as organization/project/repo, unlike the two-part
# path GitHub and GitLab use.
ADO_PATH_PARTS = 3

# A project path ("owner/repo", or "group/sub/project" on a GitLab with
# subgroups). Anchored and character-restricted because these strings end up
# interpolated into a request PATH by the provider: an unvalidated project
# carrying "../" or a host would let a config write choose which resource we
# call. Every segment must contain at least one alphanumeric, which is what keeps
# ".." out now that a path may be deeper than two segments. Lives here rather
# than in github_sync because a stored config is the first place a project path
# arrives from the outside — validation belongs at that boundary.
_SEGMENT = "[A-Za-z0-9_.-]*[A-Za-z0-9][A-Za-z0-9_.-]*"
PROJECT_PATTERN = rf"{_SEGMENT}(?:/{_SEGMENT})+"
PROJECT_RE = re.compile(rf"^({PROJECT_PATTERN})$")

# RFC-0011's intake trigger. A label with this prefix on an issue makes the fleet
# build it, so it must never arrive via ``default_labels`` — see
# :func:`validate_labels`.
_INTAKE_LABEL_PREFIX = "factory:"

# The provider qualification a repo reference carries when it leaves this service
# (RFC-0020 §3.5). ``gitlab:group/project``; ``owner/repo`` unqualified.
_QUALIFIER = ":"

# The derived status (RFC-0020 §3.3). Not a stored column: it is a function of
# the configuration plus the credential plus the last verification, and storing
# a value that three other things determine is how a status goes stale.
UNCONFIGURED = "unconfigured"
CONFIGURED = "configured"
CREDENTIAL_MISSING = "credential_missing"
VERIFIED = "verified"


def _now() -> datetime:
    return datetime.now(UTC)


class GitConfigError(ValueError):
    """A rejected git configuration. Rendered as a 400 over REST, an error
    payload over MCP — the same shape both surfaces already use."""


class GitConfigRow(Base):
    """The LEGACY one-row-per-tenant git configuration (phases 2 to 7).

    Kept, unwritten, for exactly one purpose: RFC-0020 phase 8 reads it at boot and
    adopts each row into a connection plus a default repository (see
    :meth:`cfactory.cards.CardStore.adopt_legacy_git_config`). Deleting the table
    would make the upgrade unrepeatable and a downgrade impossible, so it stays
    until a later release drops both together.
    """

    __tablename__ = "tenant_git_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(64), default=DEFAULT_TENANT, server_default=DEFAULT_TENANT
    )
    provider: Mapped[str] = mapped_column(String(32), default=GITHUB, server_default=GITHUB)
    # NULL means "the provider's public default" (PROVIDER_DEFAULT_BASE_URL), so
    # a tenant that never touches this keeps working if a default ever moves.
    base_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    project: Mapped[str | None] = mapped_column(String(256), nullable=True)
    intake_project: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # The AIFactory project id a dispatched card is BUILT in — an opaque UUID,
    # not a repository path. See the module docstring for why it is a separate
    # field from ``intake_project``.
    aifactory_project_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    default_labels: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Set by a successful verify, CLEARED by any edit: a verification proves the
    # config that was verified, so it cannot survive that config changing.
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verify_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # True when the last verify was refused by the HOST for the credential (401 /
    # 403), as opposed to failing for any other reason. RFC-0020 §3.4 requires a
    # REJECTED credential to read as ``credential_missing`` and not as a green
    # ``configured``: from the board's point of view a token the host will not
    # accept is a token it does not have. NULL means "not known" — nothing has
    # been proved either way. Cleared by any config edit and by storing a
    # credential, both of which make the last answer obsolete.
    credential_rejected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_now, onupdate=_now)

    __table_args__ = (Index("ix_tenant_git_config_tenant", "tenant_id", unique=True),)


class GitConfig(BaseModel):
    """The wire view of a tenant's git configuration.

    ``status`` is DERIVED on every read (see :func:`derive_status`), and
    ``source`` says whether the values came from the tenant's stored row or are
    still falling back to the deployment's environment.
    """

    model_config = ConfigDict(from_attributes=True)

    tenant_id: str
    provider: str
    # Always populated on a read — the tenant's own value, or the provider
    # default — so the panel can show where calls actually go.
    base_url: str
    project: str | None
    intake_project: str | None
    aifactory_project_id: str | None
    default_labels: list[str]
    status: str
    # THE MASKED INDICATOR (RFC-0020 §3.4). Whether this tenant has a credential,
    # when it was stored and which key wraps it — never the credential. This is
    # the only thing any read surface says about it, over REST and over MCP.
    credential: CredentialInfo
    verified_at: datetime | None = None
    verify_error: str | None = None
    source: str  # "stored" | "env"


class GitConfigUpdate(BaseModel):
    """PUT body. A full replacement, not a patch: an omitted optional field is
    CLEARED, which is what makes "take the intake project back off" expressible."""

    provider: str = GITHUB
    base_url: str | None = Field(default=None, max_length=512)
    project: str | None = Field(default=None, max_length=256)
    intake_project: str | None = Field(default=None, max_length=256)
    aifactory_project_id: str | None = Field(default=None, max_length=128)
    default_labels: list[str] = Field(default_factory=list)


# ── validation ───────────────────────────────────────────────────────────────


def validate_provider(provider: str) -> str:
    kind = (provider or "").strip().lower()
    if kind == JIRA:
        if not get_settings().jira_enabled:
            raise GitConfigError(
                "jira connections are disabled on this deployment: set CFACTORY_JIRA_ENABLED=true "
                "once a Jira Cloud site and credential exist (RFC-0022 Phase 3)"
            )
        return kind
    if kind not in SUPPORTED_PROVIDERS:
        raise GitConfigError(
            f"unknown provider: {provider!r} (expected one of {', '.join(SUPPORTED_PROVIDERS)})"
        )
    return kind


def project_is_addressable(project: str, provider: str) -> bool:
    """Whether *project* is a path *provider* can address (import-time twin of validate_project)."""
    return (JIRA_PROJECT_RE if provider == JIRA else PROJECT_RE).match(project) is not None


def validate_project(project: str | None, provider: str, *, field: str = "project") -> str | None:
    """A project path the configured provider can actually address.

    Rejected here rather than at call time because the alternative is a config
    that saves cleanly and then fails on every card write with an error nobody
    connects back to this form.
    """
    value = (project or "").strip()
    if not value:
        return None
    if provider == JIRA:
        if JIRA_PROJECT_RE.match(value) is None:
            raise GitConfigError(f"{field} on jira must be a Jira project key such as 'PROJ'")
        return value
    if PROJECT_RE.match(value) is None:
        raise GitConfigError(
            f"{field} must be a provider project path such as 'owner/repo' (got {project!r})"
        )
    if provider == AZURE_DEVOPS and len(value.split("/")) != ADO_PATH_PARTS:
        raise GitConfigError(f"{field} on azure_devops must be 'organization/project/repo'")
    return value


def validate_base_url(base_url: str | None) -> str | None:
    """A host root, or None for the provider's public default.

    A trust boundary: this string becomes an httpx ``base_url``, so anything that
    is not plainly an http(s) origin is refused rather than normalised.
    """
    value = (base_url or "").strip().rstrip("/")
    if not value:
        return None
    if not (value.startswith("http://") or value.startswith("https://")):
        raise GitConfigError("base_url must start with http:// or https://")
    return value


def validate_labels(labels: list[str] | None) -> list[str]:
    """Labels the board puts on issues it opens.

    ``factory:*`` is refused: RFC-0011's intake triggers on exactly that label,
    and the card being synced is already on its way into the factory — so a
    default label of ``factory:low`` would build every card twice. Refusing is
    better than silently dropping it, because a silently-dropped label looks
    saved and is not.
    """
    cleaned = [label.strip() for label in (labels or []) if label and label.strip()]
    intake = [label for label in cleaned if label.lower().startswith(_INTAKE_LABEL_PREFIX)]
    if intake:
        raise GitConfigError(
            f"default_labels must not contain the intake trigger {intake[0]!r}: a "
            "'factory:<tier>' label on an issue the board opens would build the same "
            "card a second time (RFC-0011)"
        )
    return cleaned


def validated_fields(update: GitConfigUpdate) -> dict[str, Any]:
    """The stored column values for a config write, or raise :class:`GitConfigError`."""
    provider = validate_provider(update.provider)
    return {
        "provider": provider,
        "base_url": validate_base_url(update.base_url),
        "project": validate_project(update.project, provider),
        "intake_project": validate_project(update.intake_project, provider, field="intake_project"),
        "aifactory_project_id": (update.aifactory_project_id or "").strip() or None,
        "default_labels": validate_labels(update.default_labels),
        # An edit invalidates any earlier verification: it proved a different
        # configuration, and it proved it against whatever credential was in
        # play then.
        "verified_at": None,
        "verify_error": None,
        "credential_rejected": None,
    }


# ── the provider-qualified repo reference (RFC-0020 §3.5) ────────────────────
#
# The ONE thing this phase adds to what leaves CFactory. PFactory, AIFactory and
# TFactory each used to pick a git host from their own environment default, so a
# GitLab tenant's PARR run opened a GitHub PR. They now read the host off the
# repo reference the task contract already carried, which means the tenant's
# declaration travels with the work instead of being re-guessed three times.
#
# GitHub stays UNQUALIFIED. That is not an inconsistency, it is the migration
# rule the RFC states (§7, "unqualified refs read as github:") pushed one step
# further: a GitHub tenant's contract is byte-for-byte what it was before this
# phase, so nothing downstream has to change to keep working and there is no
# backfill. Both forms round-trip through parse/qualify unchanged.


def qualify_repo(provider: str | None, project: str | None) -> str | None:
    """``project`` tagged with the host it lives on, for a contract's repo ref.

    ``None`` in, ``None`` out: a tenant with no project configured has no repo
    reference to send, and inventing one would be worse than sending nothing.
    """
    if not project:
        return None
    kind = (provider or GITHUB).strip().lower()
    return project if kind == GITHUB else f"{kind}{_QUALIFIER}{project}"


def gitlab_web_root(base_url: str | None) -> str:
    """Web root URL for a GitLab instance, with any trailing ``/api/v4`` stripped."""
    return (base_url or "https://gitlab.com").strip().rstrip("/").removesuffix("/api/v4")


def clone_url(provider: str | None, base_url: str | None, project: str | None) -> str | None:
    """HTTPS clone URL for ``project`` on its own host, or ``None``.

    TFactory's ``specs/ingest`` self-registers an unknown ``project_id`` when it
    is given a clone URL, and CFactory sends it an AIFactory project id -- the
    two services keep separate registries, so without this the test stage is
    unreachable through a card (CFactory#438).

    ``base_url`` is the tenant's API root, which is not always the clone host:
    github.com's API lives on ``api.github.com`` while its repos do not. A GitHub
    Enterprise or GitLab API root shares its host with the repos, so its netloc is
    used as-is. ``None`` in, ``None`` out, like :func:`qualify_repo` -- inventing a
    host would send the run at the wrong server.
    """
    if not project:
        return None
    kind = (provider or GITHUB).strip().lower()
    parsed = urlsplit((base_url or "").strip())
    netloc = parsed.netloc.rpartition("@")[2]  # a clone URL never carries userinfo
    public_github = (parsed.hostname or "").lower() in {"github.com", "api.github.com"}
    if kind == GITHUB:
        host = netloc if netloc and not public_github else "github.com"
    elif netloc:
        host = netloc
    else:
        return None
    # http only for a self-hosted http connection: github.com is always https (#649).
    scheme = "http" if parsed.scheme == "http" and netloc and not public_github else "https"
    if kind == GITLAB:
        mount = urlsplit(gitlab_web_root(base_url)).path.strip("/")
        return f"{scheme}://{host}/{mount + '/' if mount else ''}{project.strip('/')}.git"
    return f"{scheme}://{host}/{project.strip('/')}.git"


def registry_connection_identity(provider: str, base_url: str) -> tuple[str, str] | None:
    """Return the web authority and mount path of a stored API endpoint."""
    try:
        parsed = urlsplit(base_url or PROVIDER_DEFAULT_BASE_URL.get(provider, ""))
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not host or parsed.scheme not in {"http", "https"} or parsed.username is not None:
        return None
    if provider == GITHUB and host == "api.github.com":
        host = "github.com"
    default_port = 443 if parsed.scheme == "https" else 80
    authority = host if port in (None, default_port) else f"{host}:{port}"
    suffix = {GITHUB: "/api/v3", GITLAB: "/api/v4"}.get(provider, "")
    return authority, parsed.path.rstrip("/").removesuffix(suffix).strip("/")


def owns_project(target: GitTarget, project: str) -> bool:
    """Whether ``project``, as an ``issue_ref`` names it, is one of ``target``'s.

    A target is the tenant default when nothing else matched, and that one must not
    be taken for the issue's repository (#725). True when the target names none.
    """
    side = target.work_item_side
    owned = {p.casefold() for p in (target.project, side.project, side.import_project) if p}
    return not owned or project.strip().casefold() in owned


def parse_repo_ref(ref: str | None) -> tuple[str, str] | None:
    """``(provider, project)`` for a repo reference, or ``None`` if there is none.

    Only a KNOWN provider name is treated as a qualification. That is what keeps
    ``https://gitlab.example/g/p`` (a clone URL, which PFactory's reconnaissance
    accepts) and any future colon-bearing path from being shredded into a
    nonsense provider — an unrecognised prefix means the whole string is the
    project, exactly as it was read before this phase.
    """
    value = (ref or "").strip()
    if not value:
        return None
    head, sep, tail = value.partition(_QUALIFIER)
    if sep and head.strip().lower() in SUPPORTED_PROVIDERS and tail.strip():
        return head.strip().lower(), tail.strip()
    return GITHUB, value


# ── credential (the DEPLOYMENT's, when a tenant has stored none) ─────────────


def provider_token(settings: Settings) -> str | None:
    """The deployment's environment credential, or ``None``.

    ``git_provider_token`` is the provider-neutral name; ``github_token`` is the
    pre-RFC-0020 one and still works, so a deploy that set it keeps working
    untouched. Neither falls back to a bare ``GITHUB_TOKEN``/``GH_TOKEN`` — see
    the comment on those settings in :mod:`cfactory.config` for why that omission
    is load-bearing rather than an oversight.

    Since RFC-0020 §3.4 this is the FALLBACK, not the answer: a tenant with a
    stored credential uses its own, and this one covers every tenant that has
    not stored one (which is every tenant of a single-tenant deployment on the
    day phase 3 ships). A multi-tenant deployment on this path shares the
    operator's token across tenants and is explicitly not isolated — storing a
    per-tenant credential is what fixes that.
    """
    return settings.git_provider_token or settings.github_token


# ── resolution ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GitTarget:
    """Everything a consumer needs to talk to a tenant's git host.

    The ONE thing ``github_sync`` / ``issue_import`` / ``card_intake`` /
    ``git_providers`` read. They do not look at ``Settings`` for a provider, a
    repo or an intake project any more — if they did, the stored config would be
    a second opinion rather than the answer.
    """

    tenant: str
    provider: str
    base_url: str
    project: str | None
    # Where an import reads issues FROM. Defaults to ``project`` (RFC-0020 §3.3).
    import_project: str | None
    aifactory_project_id: str | None
    default_labels: tuple[str, ...]
    # NOT a token. A handle that says whether there is a credential and can fetch
    # it for exactly one provider call — see :class:`cfactory.credentials.Credential`.
    credential: Credential
    stored: bool
    verified_at: datetime | None = None
    verify_error: str | None = None
    credential_rejected: bool | None = None
    # Which connection and which repository this target came from (RFC-0020 §3.3
    # phase 8). NULL on a target resolved from the deployment environment, which
    # is not a stored resource and has nothing to record a verification against.
    connection_id: int | None = None
    repository_id: int | None = None
    # RFC-0022 Phase 4: the work-item side of a MIXED connection (its own
    # provider, host, credential and project). None means this target serves both
    # sides, which is every pre-Phase-4 connection.
    work_item: GitTarget | None = None
    # The environment fallback may still draw its credential from a stored connection.
    credential_connection_id: int | None = None

    @property
    def work_item_side(self) -> GitTarget:
        """The target issue paths use: the work-item side, else this one."""
        return self.work_item or self

    @property
    def status(self) -> str:
        return derive_status(
            project=self.project,
            has_credential=self.credential.configured,
            verified_at=self.verified_at,
            credential_rejected=self.credential_rejected,
        )


def derive_status(
    *,
    project: str | None,
    has_credential: bool,
    verified_at: Any,
    credential_rejected: bool | None = None,
) -> str:
    """The RFC-0020 §3.3 derived status, in the order the questions are asked.

    ``credential_missing`` outranks ``verified`` on purpose, and covers two
    cases the board cannot usefully tell apart: no credential at all, and a
    credential the host REFUSED on the last verify (RFC-0020 §3.4). A tenant
    whose token has been withdrawn or revoked since the last successful
    verification cannot reach its project now, and reporting the stale green
    would be the most misleading answer available.

    An undecryptable stored credential lands here too, by construction:
    ``has_credential`` is false when nothing can be unsealed, so a lost or
    rotated-away KEK reads as "no credential", which is exactly what it is from
    the board's point of view.
    """
    if not project:
        return UNCONFIGURED
    if not has_credential or credential_rejected:
        return CREDENTIAL_MISSING
    return VERIFIED if verified_at else CONFIGURED


def target_from_settings(
    settings: Settings, tenant: str = DEFAULT_TENANT, credential: Credential | None = None
) -> GitTarget:
    """The target a deployment's ENVIRONMENT describes — the one-release bridge.

    Used for a tenant with no stored row (including every unit test that never
    writes one), and as the source the one-release seed materialises from. A
    tenant may still have stored its own credential without storing a
    configuration, so ``credential`` is supplied here too.
    """
    provider = (settings.git_provider or GITHUB).strip().lower()
    base_url = (
        settings.git_provider_url
        or (settings.github_api_url if provider == GITHUB else None)
        or PROVIDER_DEFAULT_BASE_URL.get(provider, "")
    )
    project = (settings.github_repo or "").strip() or None
    return GitTarget(
        tenant=tenant,
        provider=provider,
        base_url=base_url,
        project=project,
        import_project=project,
        aifactory_project_id=(settings.intake_project_id or "").strip() or None,
        default_labels=(),
        credential=credential or env_credential(provider_token(settings)),
        stored=False,
    )


def target_from_row(
    row: GitConfigRow, settings: Settings, credential: Credential | None = None
) -> GitTarget:
    """The target a stored row describes.

    ``credential`` is supplied by the store (which is what knows how to unseal a
    tenant's own), falling back to the deployment's environment credential for a
    tenant that has stored none.
    """
    provider = (row.provider or GITHUB).strip().lower()
    return GitTarget(
        tenant=row.tenant_id,
        provider=provider,
        base_url=row.base_url or PROVIDER_DEFAULT_BASE_URL.get(provider, ""),
        project=row.project,
        import_project=row.intake_project or row.project,
        aifactory_project_id=row.aifactory_project_id,
        default_labels=tuple(
            label for label in (row.default_labels or []) if isinstance(label, str)
        ),
        credential=credential or env_credential(provider_token(settings)),
        stored=True,
        verified_at=row.verified_at,
        verify_error=row.verify_error,
        credential_rejected=row.credential_rejected,
    )


def config_view(target: GitTarget) -> GitConfig:
    """The wire model for a resolved target."""
    return GitConfig(
        tenant_id=target.tenant,
        provider=target.provider,
        base_url=target.base_url,
        project=target.project,
        # Reported as the tenant set it, not as it resolves: showing ``project``
        # echoed back in the intake box would look like an edit nobody made.
        intake_project=target.import_project if target.import_project != target.project else None,
        aifactory_project_id=target.aifactory_project_id,
        default_labels=list(target.default_labels),
        status=target.status,
        credential=target.credential.info,
        verified_at=target.verified_at,
        verify_error=target.verify_error,
        source="stored" if target.stored else "env",
    )
