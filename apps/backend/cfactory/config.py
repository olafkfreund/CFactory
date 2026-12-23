"""Runtime configuration, sourced from CFACTORY_* environment variables.

The dev shell (flake.nix) exports sensible local defaults; production overrides
via real environment variables or a .env file.
"""

from __future__ import annotations

import json
import logging
import re
import warnings
from functools import cache, lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, NoDecode, PydanticBaseSettingsSource, SettingsConfigDict

from .error_ref import InputRejectedError

logger = logging.getLogger(__name__)

# The clearly-labelled dev default for the audit-chain HMAC secret. Anchoring the
# tamper-evident audit chain on this in-repo value makes the chain forgeable by
# anyone who can read the source, so a hosted/shared deploy MUST override it via
# CFACTORY_AUDIT_HMAC_SECRET. See check_audit_secret() below (#81).
DEV_AUDIT_HMAC_SECRET = "dev-insecure-audit-hmac-secret-change-me"  # noqa: S105 — the dev default itself, see above

# The single implicit tenant in local/single-tenant mode (#172).
DEFAULT_TENANT = "default"
_GRANTS_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_GRANTS_KEY = re.compile(r"[A-Za-z0-9._~+/-]+=*")


def _parse_grants_bindings(raw: SecretStr) -> dict[str, tuple[str, SecretStr]] | None:
    entries = raw.get_secret_value().strip()
    bindings: dict[str, tuple[str, SecretStr]] = {}
    if not entries:
        return bindings
    for entry in entries.split(","):
        head, colon, key = entry.partition(":")
        tenant, equals, org_id = head.partition("=")
        if not equals:
            tenant, org_id = DEFAULT_TENANT, tenant
        tenant, org_id, key = tenant.strip(), org_id.strip(), key.strip()
        if (
            not colon
            or not _GRANTS_ID.fullmatch(tenant)
            or not _GRANTS_ID.fullmatch(org_id)
            or not _GRANTS_KEY.fullmatch(key)
            or tenant in bindings
        ):
            return None
        bindings[tenant] = (org_id, SecretStr(key))
    return bindings


@lru_cache(maxsize=1024)
def warn_unbound_grants_tenant(tenant: str) -> None:
    logger.warning("Project authorization has no grants binding for tenant %r", tenant)


class _ServiceReadExcludedSource(PydanticBaseSettingsSource):
    def __init__(self, source: PydanticBaseSettingsSource) -> None:
        super().__init__(source.settings_cls)
        self.source = source

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return self.source.get_field_value(field, field_name)

    def __call__(self) -> dict[str, Any]:
        values = self.source()
        values.pop("aifactory_grants_url", None)
        values.pop("aifactory_grants", None)
        values.pop("aifactory_registry", None)
        return values


class Settings(BaseSettings):
    """Deployment configuration, including every secret the cockpit holds.

    **Every credential-bearing field below carries ``repr=False`` (Factory#377).**
    A ``BaseSettings`` instance renders all of its fields in ``repr()`` exactly
    like a dataclass, and this object is a long-lived process singleton: it sits
    in the traceback frame of anything that reads configuration, which put nine
    live secrets one unhandled exception away from the log sink.

    Most credentials use ``repr=False`` rather than ``SecretStr``. These values
    are interpolated directly — ``f"Bearer {token}"`` (from ``token_for``) in
    :mod:`cfactory.actions` and :mod:`cfactory.upstream_ws` — and under
    ``SecretStr`` that line still compiles while silently sending
    ``Authorization: Bearer **********``. A masked credential at the point of use
    is a broken auth path, not a secure one. ``repr=False`` loses nothing that
    ``SecretStr`` would gain, because no Settings instance is ever
    ``model_dump()``-ed. Request models, whose secret is read at exactly one call
    site where a miss fails loudly, use ``SecretStr`` — see
    :class:`cfactory.routes_git_config.GitCredentialUpdate`. Grants bindings also
    use ``SecretStr`` so parsed keys stay masked until the grants client sends them.
    """

    model_config = SettingsConfigDict(
        env_prefix="CFACTORY_", env_file=".env", extra="ignore", populate_by_name=True
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],  # noqa: ARG003 — BaseSettings hook signature
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            _ServiceReadExcludedSource(dotenv_settings),
            _ServiceReadExcludedSource(file_secret_settings),
        )

    # Server
    backend_port: int = 3111
    frontend_port: int = 3110

    # Workspace root for local state (mirrors the sibling Factories' ~/.<name>).
    workspace_root: str = "~/.cfactory"

    # Upstream service endpoints the adapters talk to.
    # Canonical local port map (UI / API): AIFactory 3100/3101, TFactory 3102/3103,
    # PFactory 3104/3105, CFactory 3110/3111. Editable at runtime via the Services view.
    aifactory_api_url: str = "http://localhost:3101"
    pfactory_api_url: str = "http://localhost:3105"
    tfactory_api_url: str = "http://localhost:3103"

    # OpenObserve ("observe") — the OTLP/telemetry backend the fleet ships traces,
    # metrics and logs to. NOT a PARR factory: it has no completion-event API and is
    # never polled/hydrated into the WorkItem store. It appears ONLY in the Services
    # reachability view so the cockpit can show whether observe is up. Probed at its
    # real OpenObserve health path (GET /healthz → 200 "ok"). The default is the
    # local dev port; the in-cluster prod value is
    # http://observe.factory.svc.cluster.local:5080 — set CFACTORY_OBSERVE_API_URL in
    # the deployment manifest (don't hardcode the cluster DNS as the default).
    observe_api_url: str = "http://localhost:5080"

    # Shared bearer token for authenticated calls to the sibling factories. All
    # three (PFactory/AIFactory/TFactory) guard their REST + WS surface with the
    # same scheme — `Authorization: Bearer <APP_API_TOKEN>` — so the cockpit sends
    # this token on every adapter request, the live-progress poll, and each
    # upstream WS subscription. Leave unset for local dev where the factories run
    # with APP_DISABLE_AUTH=true. Stays server-side — never sent to the browser.
    upstream_token: str | None = Field(default=None, repr=False)

    # Per-factory scoped keys (#312). When set, every outbound call to that
    # factory (adapter, action chain, upstream WS, live-agents proxy) sends it as
    # `Authorization: Bearer <token>`. Each falls back to `upstream_token` when
    # unset (see `token_for`). Leave all unset for local dev where the factories
    # run with DISABLE_AUTH. Tokens stay server-side — never sent to the browser.
    aifactory_token: str | None = Field(default=None, repr=False)
    pfactory_token: str | None = Field(default=None, repr=False)
    tfactory_token: str | None = Field(default=None, repr=False)

    # Extra org-bound keys per factory (Factory#3702), comma separated. Each opens
    # one more upstream `/ws/events` socket, so a cockpit watching several orgs
    # sees them all. Every key stays bound to ONE org upstream. Unset = no change.
    aifactory_org_tokens: str | None = Field(default=None, repr=False)
    pfactory_org_tokens: str | None = Field(default=None, repr=False)
    tfactory_org_tokens: str | None = Field(default=None, repr=False)

    aifactory_grants: SecretStr = Field(default=SecretStr(""), repr=False, frozen=True)
    aifactory_registry: SecretStr = Field(default=SecretStr(""), repr=False, frozen=True)
    aifactory_grants_url: str = Field(default="", frozen=True)
    _grants_bindings: dict[str, tuple[str, SecretStr]] = PrivateAttr(default_factory=dict)
    _registry_bindings: dict[str, tuple[str, SecretStr]] = PrivateAttr(default_factory=dict)

    # ── DEPRECATED: a one-release SEED, not configuration (RFC-0020 §3.3) ────
    # AIFactory project a dispatched planning card is built in (RFC-0019 §3.2).
    # AIFactory's `/api/tasks/from-issue` requires a project_id and a card
    # carries none. This used to be the ONLY way to set it, which is the problem
    # RFC-0020 §3.3 names: an operator could not tell from the portal what it
    # was, why it existed, or what to set it to.
    #
    # It is now the TENANT's git configuration (`aifactory_project_id`), editable
    # in Settings > Git integration. This variable survives one release as a
    # seed: on first boot a tenant with no stored config materialises one from it
    # (CardStore.seed_git_config_from_env), after which the stored value is
    # authoritative and edits are never overwritten by a restart. Removed next
    # release. Note it is an AIFactory project UUID, not a repository path.
    intake_project_id: str | None = None

    # GitHub card <-> issue sync (RFC-0019 §3.5, Phase 6). Sync is OFF unless
    # this is set, so an unconfigured deploy behaves exactly as before: no
    # network call on a card write, no issue opened. Server-side only.
    #
    # Deliberately does NOT accept the bare GITHUB_TOKEN / GH_TOKEN the way the
    # copilot accepts OLLAMA_API_KEY. Those are ambient on any machine with `gh`
    # logged in, and this credential OPENS ISSUES in someone's repo — inheriting
    # it would turn the feature on by accident for every developer, which is
    # exactly what happened the first time this was wired that way.
    github_token: str | None = Field(default=None, repr=False)
    # DEPRECATED as configuration, a one-release SEED (RFC-0020 §3.3), exactly
    # like intake_project_id above: the repository a card's issue is OPENED in is
    # now the TENANT's `project`, editable in Settings > Git integration. Format
    # unchanged: "owner/repo" on GitHub, "group/project" (subgroups allowed) on
    # GitLab, "organization/project/repo" on Azure DevOps. Adopting an existing
    # issue needs no default — the card's own issue_ref names its project.
    github_repo: str | None = None
    # Overridable for GitHub Enterprise (and pinned in tests). Seeds the tenant's
    # `base_url` on a GitHub deploy; per-tenant thereafter.
    github_api_url: str = "https://api.github.com"

    # Which git host the board syncs cards with (RFC-0020 phase 1): "github"
    # (default), "gitlab" or "azure_devops". DEPRECATED as configuration on the
    # same one-release seed rule as the two above — the tenant's `provider` is
    # the answer now. The default keeps every existing deploy on exactly the
    # behaviour it has today.
    git_provider: str = "github"
    # Credential for the selected provider. The provider-neutral name for
    # `github_token` above: set either, this one wins. It carries the same
    # deliberate omission — the bare GITHUB_TOKEN / GH_TOKEN is NOT accepted,
    # because it is ambient wherever `gh` is logged in and this credential opens
    # issues in someone's repo.
    git_provider_token: str | None = Field(default=None, repr=False)
    # Base URL of the provider instance — a self-hosted GitLab, an Azure DevOps
    # server, a GitHub Enterprise. Unset means the provider's public default
    # (`github_api_url` for GitHub, https://gitlab.com, https://dev.azure.com).
    # DEPRECATED as configuration on the same one-release seed rule: the tenant's
    # `base_url` is the answer now.
    git_provider_url: str | None = None

    # ── Importing a repo's EXISTING issues (RFC-0020 §3.6) ───────────────────
    # Which issues a backfill asks for: "open" (the default), "closed" or "all".
    # The default is deliberately the WIDE one — "connect my repo" means "show me
    # my backlog", and a filter that quietly hides most of it produces the worst
    # failure this feature has, with no error to diagnose. The incremental pass
    # always uses "all" regardless, so closures and reopenings are not missed.
    import_state: str = "open"
    # Optional comma-separated label filter for the backfill. Empty (the default)
    # means no filter. Opt-in narrowing, never the default.
    import_labels: str = ""
    # Ceiling on how many issues one import brings in. Truncation is REPORTED in
    # the result, never silent — a board holding the first 1000 of 3000 issues
    # looks complete and is not.
    import_max: int = 1000
    # Background reconciliation (#374). Import is POLL-BASED, not live: there is
    # no webhook receiver, so an issue filed after the last pass appears at the
    # next one. The cadence default is the RFC's five minutes — fast enough that a
    # board is rarely more than a coffee out of date, slow enough that a hundred
    # tenants do not exhaust a rate limit.
    #
    # ON by default, unlike the other background loops here (subscribe_upstreams,
    # live_progress), and deliberately: "will the issues be imported
    # automatically?" is a question whose only defensible answer is yes. A board
    # that silently drifts from the repository is worse than no import at all,
    # because it looks current. The loop is inert on a deployment with no
    # configured repository or no credential — it resolves nothing and calls
    # nobody — so switching it on costs an unconfigured deploy one no-op per five
    # minutes. Set CFACTORY_IMPORT_POLL=false to stop it.
    import_poll: bool = True
    import_poll_seconds: float = 300.0
    # Pause between two repositories inside one cycle. THE RATE-LIMIT GUARD: a
    # tenant with forty repositories must not fire forty reads at one host in one
    # tick, however cheap each one is. Two seconds spreads forty repositories over
    # eighty seconds of a three-hundred-second cycle, which no provider notices.
    # Zero disables the pacing and is a deliberate foot-gun, not a tuning.
    import_poll_gap_seconds: float = 2.0
    # Import an issue's COMMENTS along with its body (Factory#375). On by default:
    # for planning, the thread is usually where the decision lives, and a card that
    # silently drops it is the failure this feature exists to fix.
    #
    # Affordable because the refresh uses the provider's BULK path where it has one
    # — GitHub answers a whole board's comment refresh in ONE request via the
    # repository-wide endpoint with `since`. The cold backfill has no window to
    # narrow and costs one call per card, which is why it is spread across passes
    # rather than fired in one tick (see `import_comment_backfill_max`). Providers
    # with no bulk endpoint (GitLab, Azure DevOps) refresh one call per card; set
    # this false if that is not a trade you want.
    import_comments: bool = True
    # How many NEVER-READ cards one pass may backfill. The bound on the only
    # unbounded path: a freshly connected 200-issue repository would otherwise
    # spend 200 comment calls in a single tick, which is exactly the stampede
    # `import_poll_gap_seconds` exists to prevent one level up. Cards are taken
    # oldest first, so a board becomes comment-complete over consecutive passes
    # instead of all at once, and every already-read card still refreshes on
    # every pass. Zero disables the backfill without disabling the refresh.
    import_comment_backfill_max: int = 25

    # Jira connections (RFC-0022 Phase 3, Factory#3775). OFF by default: a `jira`
    # connection is rejected with a message naming this flag until the owner has a
    # Jira Cloud site and credential and has run the live smoke test.
    jira_enabled: bool = False

    # Read-only investigations through AIFactory (#561). "off": no routes or tools;
    # "on": everything; "drain": no new cards or runs, but lease, stop and reads
    # keep working so a rollback can wait for live runs to finish.
    investigations: Literal["off", "on", "drain"] = "off"

    # Standup notes publication (#601). Unset hides and disables the MCP tools.
    notes_publication_tenant: str | None = None
    notes_publication_public_allowlist: Annotated[dict[str, list[int]], NoDecode] = Field(
        default_factory=dict
    )
    # Omitted preserves private publication. An explicit empty map denies it.
    notes_publication_private_allowlist: Annotated[dict[str, list[int]] | None, NoDecode] = Field(
        default=None, validate_default=False
    )
    notes_publication_github_token_file: Path | None = None

    @field_validator("notes_publication_github_token_file")
    @classmethod
    def _validate_notes_publication_github_token_file(
        cls, path: Path | None, info: ValidationInfo
    ) -> Path | None:
        if path is None:
            return None
        if not path.is_absolute() or "\0" in str(path):
            raise ValueError("notes publication GitHub token file must be an absolute path")
        private = info.data.get("notes_publication_private_allowlist")
        if (
            not info.data.get("notes_publication_tenant")
            or info.data.get("notes_publication_public_allowlist") != {}
            or not private
            or len(private) != 1
            or any(len(ids) != 1 or ids[0] >= 2**63 for ids in private.values())
        ):
            raise ValueError(
                "notes publication GitHub token file requires a pinned tenant, "
                "one private project and repository ID, and an empty public allowlist"
            )
        return path

    @field_validator("notes_publication_tenant", mode="before")
    @classmethod
    def _normalize_notes_publication_tenant(cls, v: object) -> str | None:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("CFACTORY_NOTES_PUBLICATION_TENANT must be a string")
        cleaned = v.strip()
        return cleaned or None

    @field_validator(
        "notes_publication_public_allowlist", "notes_publication_private_allowlist", mode="before"
    )
    @classmethod
    def _validate_notes_publication_allowlist(
        cls, v: object, info: ValidationInfo
    ) -> dict[str, list[int]]:
        if info.field_name == "notes_publication_public_allowlist" and (
            v is None or (isinstance(v, str) and not v.strip())
        ):
            return {}
        setting = f"CFACTORY_{info.field_name}".upper()
        parsed: object
        if isinstance(v, str):
            try:
                parsed = json.loads(v.strip())
            except json.JSONDecodeError as exc:
                raise ValueError(f"{setting} must be valid JSON") from exc
        else:
            parsed = v
        if not isinstance(parsed, dict):
            raise ValueError(f"{setting} must be a JSON object")
        out: dict[str, list[int]] = {}
        for project_id, repo_ids in parsed.items():
            if not isinstance(project_id, str) or not project_id.strip():
                raise ValueError("allowlist project IDs must be non-empty strings")
            if not isinstance(repo_ids, list):
                raise ValueError("allowlist entries must be lists of positive integers")
            cleaned_ids: list[int] = []
            for repo_id in repo_ids:
                if isinstance(repo_id, bool) or not isinstance(repo_id, int) or repo_id <= 0:
                    raise ValueError("allowlist repository IDs must be positive integers")
                cleaned_ids.append(repo_id)
            out[project_id.strip()] = cleaned_ids
        return out

    # WorkItem correlation store (set when Postgres is wired in #6).
    database_url: str | None = None

    # Opt-in: connect to each upstream service's WebSocket on startup (#10).
    # Off by default so dev/tests don't reconnect-loop against down services.
    subscribe_upstreams: bool = False

    # Opt-in live progress (#v2 P3): poll PFactory/TFactory + subscribe AIFactory
    # progress, broadcasting {type:"progress"}. Off by default (siblings + Postgres).
    live_progress: bool = False
    poll_interval_seconds: float = 3.0

    # Agentic copilot (#13). Model id; meaning depends on copilot_provider below.
    copilot_model: str = "claude-opus-5-5"

    # Copilot LLM provider (#59). "claude" (default; Claude Agent SDK, reads
    # ANTHROPIC_API_KEY) or "ollama"/"openai_compatible" (any OpenAI-compatible
    # chat-completions endpoint — e.g. Ollama Cloud at https://ollama.com/v1).
    # When using Ollama Cloud, set copilot_model to a cloud model id (e.g.
    # "gpt-oss:120b") and supply ollama_api_key below.
    copilot_provider: str = "claude"

    # OpenAI-compatible endpoint for the copilot when copilot_provider != "claude".
    # base_url includes the /v1 suffix; the runner POSTs {base}/chat/completions
    # and the connectivity check GETs {base}/models. The key is sent as
    # `Authorization: Bearer <key>` and never leaves the backend. Accepts the bare
    # OLLAMA_API_KEY / OLLAMA_CLOUD_BASE_URL env (matching the shared secret) as
    # well as the CFACTORY_-prefixed forms.
    ollama_cloud_base_url: str = Field(
        default="https://ollama.com/v1",
        validation_alias=AliasChoices("CFACTORY_OLLAMA_CLOUD_BASE_URL", "OLLAMA_CLOUD_BASE_URL"),
    )
    ollama_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CFACTORY_OLLAMA_API_KEY", "OLLAMA_API_KEY"),
        repr=False,
    )

    # Opt-in model gateway for OpenAI-compatible copilot chat and provider status.
    # URL is the origin without /v1, unlike ollama_cloud_base_url. Only the
    # CFACTORY_-prefixed names are accepted so ambient env cannot enable it
    # accidentally (see github_token above).
    model_gateway_url: str = ""
    model_gateway_token: str | None = Field(default=None, repr=False)

    # Scoped API keys (#20). When empty/None, API requests are denied unless
    # api_dev_open is enabled. When set, requests must carry a known key with
    # the required scope. Format: "<key>:read,write;<key2>:read".
    api_keys: str | None = Field(default=None, repr=False)

    # Explicit local-dev opt-in for /api and /connect when no keys are configured.
    # Ignored once api_keys is set; never enable on a hosted/shared deployment.
    api_dev_open: bool = False

    # Bearer token the MCP transport (POST /mcp) requires (#113). Treated as a
    # LEGACY FULL-SCOPE credential since RFC-0019 Phase 2a: a caller presenting it
    # holds both read and write. Existing prod clients keep working unchanged.
    # Routed through Settings so every secret flows through one typed boundary
    # rather than an inline os.environ read in mcp.py.
    mcp_secret: str | None = Field(default=None, repr=False)

    # Only "allow" grants the legacy MCP secret full scope; other values deny it.
    mcp_legacy_secret_mode: str = "allow"  # noqa: S105 — an auth mode, not a password

    # Explicit dev opt-in that re-opens /mcp when NO credential is configured
    # (RFC-0019 Phase 2a). Unconfigured used to mean "open"; it now means DENY, so
    # that adding write tools cannot silently expose mutation on a fail-open
    # surface. Set CFACTORY_MCP_DEV_OPEN=true for local dev only — never in a
    # hosted/shared deploy. Ignored once mcp_secret or api_keys is set.
    mcp_dev_open: bool = False

    # Auth on the inbound /api/events webhook (CFactory#501). "warn" accepts an
    # event without a WRITE key but logs and counts it; any other value
    # (including "enforce") rejects it, so a typo fails closed.
    events_auth_mode: str = "warn"

    @field_validator("api_dev_open", "mcp_dev_open", mode="before")
    @classmethod
    def _strict_true(cls, v: object) -> bool:
        # Only a case-insensitive "true" opens a surface; pydantic's bool would
        # also accept 1/yes/on/t/y (CFactory#501).
        return v if isinstance(v, bool) else str(v).lower() == "true"

    # Public base URL of the token-gated API surface for editor/external clients
    # (#73 follow-up). When set (e.g. https://cfactory-api.freundcloud.org.uk —
    # the cloudflared host that reaches the backend directly, bypassing the
    # oauth2-proxy that fronts the browser cockpit), the /settings/token page shows
    # it next to the token so the operator knows where to point the editor. Display
    # only; leave unset for local/dev.
    public_api_url: str | None = None

    # Multi-tenant mode (#23). Local-first: OFF by default, so tenant resolution
    # always yields the single "default" tenant (unchanged local behaviour). When
    # CFACTORY_MULTI_TENANT=true (hosted deploy), the tenant is resolved per
    # request from the "X-Tenant-Id" header (falling back to "default") — the
    # header is injected by oauth2-proxy from the Keycloak ``tenant`` claim
    # (factory-gitops#13), never trusted from the browser directly. Work-item
    # reads/writes are scoped to the resolved tenant via store_dep (#172).
    multi_tenant: bool = False
    # Hide the mixed-provider selector until CFACTORY_MIXED_TENANT_UI is enabled.
    mixed_tenant_ui: bool = False

    # ── Who the audit trail names (#251 part b) ──────────────────────────────
    #
    # Issuer of the OIDC ID token that oauth2-proxy already injects in front of
    # the cockpit (e.g. https://keycloak.example/realms/factory). SET IT and a
    # confirmed HITL action is attributed to the PERSON who confirmed it
    # (``user:<email>``); UNSET (the local/dev default, and any deployment with
    # no IdP) and the actor stays the honest ``unattributed:key-<digest>``
    # reference to the API key that acted.
    #
    # Not a secret and not a credential: it is the public issuer URL, used to
    # fetch the JWKS (via OIDC discovery) and to check the token's ``iss``. It
    # grants nothing — authorization remains the keystore's job — so the worst
    # a wrong value does is drop back to the unattributed actor.
    oidc_issuer: str | None = None

    # Expected ``aud`` on that ID token — the OIDC client id the cockpit's
    # oauth2-proxy is registered as. UNSET MEANS: accept any token the issuer
    # signed, which is right for a single-realm deployment where the issuer is
    # the trust boundary. Set it where the realm also serves clients whose users
    # must not be able to name themselves in this trail.
    oidc_audience: str | None = None

    # Key-encryption key (KEK) for the per-tenant git credential store (RFC-0020
    # §3.4, phase 3). It wraps a per-record data key; the credential itself is
    # sealed with that data key (AES-GCM). Format:
    #
    #     <key-id>:<base64 of 32 random bytes>
    #
    # comma-separated when rotating, ACTIVE KEY FIRST — every older key stays
    # listed so records wrapped with it can still be unwrapped (and re-wrapped
    # onto the active one). A bare base64 value with no ``<key-id>:`` prefix is
    # read as key id ``v1``.
    #
    # UNSET MEANS: storing a credential is REFUSED, loudly. It never falls back
    # to writing plaintext, and it never invents a key — an unset KEK is an
    # operator decision not to hold credentials, not a reason to hold them badly.
    # Losing this value makes every stored credential permanently undecryptable.
    credential_key: str | None = Field(default=None, repr=False)

    # ── The install flow (RFC-0020 §3.4, phase 4) ────────────────────────────
    #
    # THE APP CREDENTIALS ARE DEPLOYMENT CONFIGURATION, NOT TENANT DATA. A GitHub
    # App is registered by a human at github.com/settings/apps and a GitLab OAuth
    # application in that instance's admin UI; both hand back credentials only
    # that person can obtain. Putting them here — one set for the whole
    # deployment, supplied by environment/secret — is what lets a SELF-HOSTED
    # operator register their own rather than depending on ours. See
    # docs/guides/git-app-install.md for the registration runbook.
    #
    # None of these is ever written to the database, and none is ever returned by
    # any API: what a tenant stores is an ``installation_id`` (GitHub — an
    # identifier, not a secret) or a sealed refresh token (GitLab).

    # Public base URL the PROVIDER redirects back to. It must reach this backend
    # WITHOUT passing oauth2-proxy: a provider redirect arrives unauthenticated
    # and would be bounced to a login page, losing the code. The deployed answer
    # is the MCP host (https://cfactory-mcp.freundcloud.org.uk), which already
    # bypasses the auth perimeter — no exemption is carved into the perimeter that
    # fronts the cockpit. Unset means the install flow is OFF: the panel keeps the
    # paste box and every install:start is refused rather than minting a state
    # bound to a callback nobody can reach.
    install_callback_base_url: str | None = None

    # The GitHub App's numeric App ID (from its settings page). Not a secret.
    github_app_id: str | None = None
    # The App's URL slug, used to build the install link
    # (https://github.com/apps/<slug>/installations/new). Not a secret.
    github_app_slug: str | None = None
    # The App's RSA private key, PEM as downloaded from GitHub. THE ONE
    # DEPLOYMENT-WIDE SECRET of the GitHub half: it signs a short-lived App JWT,
    # which mints an installation token scoped to the repositories the installer
    # selected. Multi-line values are fine in an env var (mount a k8s Secret via
    # config.extraEnv). Prefer github_app_private_key_file where the platform
    # mounts secrets as files.
    github_app_private_key: str | None = Field(default=None, repr=False)
    # Path to that PEM on disk. Read at use time, never cached, and it WINS over
    # the inline value so a mounted secret cannot be shadowed by a stale env var.
    github_app_private_key_file: str | None = None

    # GitLab OAuth application (Applications > New application on the instance).
    # The client id is public; the secret is the deployment-wide secret of the
    # GitLab half. Both are per-DEPLOYMENT, and a tenant's own refresh token —
    # which IS per tenant — goes into the phase-3 encrypted store instead.
    gitlab_oauth_client_id: str | None = None
    gitlab_oauth_client_secret: str | None = Field(default=None, repr=False)
    # Scope requested from GitLab. ``api`` is what reading and writing issues
    # needs; narrowing it further breaks the board's writes.
    gitlab_oauth_scope: str = "api"

    # HMAC secret anchoring the tamper-evident audit chain (#21). Each audit
    # entry's hash is HMAC-SHA256 over its canonical fields chained to the prior
    # entry's hash, so any after-the-fact mutation breaks the chain. The default
    # below is a CLEARLY-LABELLED dev secret: set CFACTORY_AUDIT_HMAC_SECRET to a
    # real secret in any hosted/shared deployment.
    audit_hmac_secret: str = Field(default=DEV_AUDIT_HMAC_SECRET, repr=False)

    # Audit-entry ids whose chain FORK this deployment has already explained
    # (#306, #309) — comma separated, e.g. "2178". A fork is a concurrent append,
    # not a mutation: every HMAC in it is valid, and relinking the row would be
    # the one edit the chain exists to detect. So the row is left exactly as
    # written and named here instead, and `GET /api/audit/chain` counts it
    # without reddening the verdict. Anything NOT named still does.
    #
    # Unset (the default) acknowledges nothing, which is what a fresh database
    # wants. This only ever forgives a `forked` classification — a mutated,
    # duplicate or dangling entry is reported whatever is listed here.
    audit_acknowledged_forks: str = ""

    @model_validator(mode="after")
    def _validate_grants_config(self) -> Self:
        bindings = _parse_grants_bindings(self.aifactory_grants)
        if bindings is None:
            raise RuntimeError(
                "Invalid CFACTORY_AIFACTORY_GRANTS binding. "
                "Use comma-separated tenant=org_id:key entries with unique tenants."
            )
        self._grants_bindings = bindings
        registry = _parse_grants_bindings(self.aifactory_registry)
        if registry is None:
            raise RuntimeError(
                "Invalid CFACTORY_AIFACTORY_REGISTRY binding. "
                "Use comma-separated tenant=org_id:key entries with unique tenants."
            )
        self._registry_bindings = registry
        if bindings or registry:
            self._validate_grants_url()
        if self.oidc_issuer:
            if bindings:
                from .auth import COCKPIT, parse_api_keys  # noqa: PLC0415 — auth imports Settings

                if not any(COCKPIT in scopes for scopes in parse_api_keys(self.api_keys).values()):
                    raise RuntimeError(
                        "OIDC grants require a CFACTORY_API_KEYS entry with the cockpit scope"
                    )
            if DEFAULT_TENANT not in bindings:
                warn_unbound_grants_tenant(DEFAULT_TENANT)
        return self

    def _validate_grants_url(self) -> None:
        url = self.aifactory_grants_url
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.username is None
                and not parsed.query
                and not parsed.fragment
                and not any(c.isspace() or not c.isprintable() or c == "\\" for c in url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError(
                "CFACTORY_AIFACTORY_GRANTS_URL must be an HTTP(S) base URL "
                "when grants or registry bindings are configured"
            )

    def grants_binding(self, tenant: str) -> tuple[str, SecretStr] | None:
        """Return the AIFactory org and grants key bound to this tenant."""
        return self._grants_bindings.get(tenant)

    def registry_binding(self, tenant: str) -> tuple[str, SecretStr] | None:
        return self._registry_bindings.get(tenant)

    @property
    def registry_tenants(self) -> tuple[str, ...]:
        return tuple(self._registry_bindings)

    def token_for(self, service: str) -> str | None:
        """Bearer token for ``service``: its own key, else the shared upstream one."""
        own = {
            "pfactory": self.pfactory_token,
            "aifactory": self.aifactory_token,
            "tfactory": self.tfactory_token,
        }.get(service)
        return own or self.upstream_token

    def extra_org_bindings_for(self, service: str) -> list[tuple[str | None, str]]:
        """Extra org-bound keys as ``(tenant, key)``: entries are ``key`` or ``tenant=key``.

        Stripped, de-duplicated by key, minus the primary. A tenant binds the
        socket's events to that tenant when multi-tenant mode is on.
        """
        raw = {
            "pfactory": self.pfactory_org_tokens,
            "aifactory": self.aifactory_org_tokens,
            "tfactory": self.tfactory_org_tokens,
        }.get(service)
        primary = self.token_for(service)
        out: dict[str, str | None] = {}
        for part in (p.strip() for p in (raw or "").split(",")):
            head, sep, tail = part.partition("=")
            tenant, key = ((head.strip() or None), tail.strip()) if sep else (None, part)
            if key and key != primary:
                out.setdefault(key, tenant)
        return [(tenant, key) for key, tenant in out.items()]

    def extra_tokens_for(self, service: str) -> list[str]:
        """Extra org-bound keys for ``service``: stripped, de-duplicated, minus the primary."""
        return [key for _, key in self.extra_org_bindings_for(service)]

    def upstream_ws_urls(self) -> dict[str, str]:
        """Derive ws(s):// URLs for each service's live feed from its API URL."""

        def to_ws(url: str) -> str:
            ws = url.replace("https://", "wss://").replace("http://", "ws://")
            # The upstream live feed is `/ws/events` on every service (PFactory,
            # AIFactory, TFactory all mount events_ws there). NOT `/api/ws` — that
            # is CFactory's OWN cockpit-facing endpoint (routes_ws.py); dialing it
            # upstream hits no route and Starlette 403s the WS, so the cockpit gets
            # zero pushed events and falls back to polling only (Mission Control
            # looks dead while task lists still populate). See routes_ws + the
            # services' server/websockets/events.py.
            return ws.rstrip("/") + "/ws/events"

        return {
            "pfactory": to_ws(self.pfactory_api_url),
            "aifactory": to_ws(self.aifactory_api_url),
            "tfactory": to_ws(self.tfactory_api_url),
        }


def resolve_tenant(x_tenant_id: str | None = None, settings: Settings | None = None) -> str:
    """Resolve the tenant for a request (#23/#172).

    Multi-tenant OFF (local default): always ``DEFAULT_TENANT``, whatever headers
    say. ON: the ``X-Tenant-Id`` header value (injected by oauth2-proxy from the
    Keycloak tenant claim), falling back to ``DEFAULT_TENANT`` when absent/blank.
    """
    settings = settings or get_settings()
    if not settings.multi_tenant:
        return DEFAULT_TENANT
    return (x_tenant_id or "").strip() or DEFAULT_TENANT


def cors_origins(settings: Settings) -> list[str]:
    """Browser origins other than this host's own: the Vite dev server (default :3110)."""
    return [f"http://localhost:{settings.frontend_port}", "http://localhost:3110"]


@cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()


_clear_settings_cache = get_settings.cache_clear


def reset_settings() -> None:
    """Drop the cached Settings so the next ``get_settings()`` re-reads the
    environment (tests, and anything that mutates env at runtime)."""
    # Bound at import rather than looked up on the module: tests monkeypatch
    # ``config.get_settings`` with a plain stand-in that has no cache to clear.
    _clear_settings_cache()


def is_local_only(settings: Settings) -> bool:
    """True when the cockpit is running in single-user local mode — i.e. neither
    scoped API keys (#20) nor multi-tenant mode (#23) are configured. In that
    posture the dev audit secret is acceptable; in any hosted/shared posture it
    is not (#81)."""
    return not (settings.api_keys or settings.multi_tenant)


def check_audit_secret(settings: Settings | None = None) -> bool:
    """Hard-warn at startup when the tamper-evident audit chain (#21) is still
    anchored on the in-repo dev default while NOT in local-only mode (i.e. API
    keys or multi-tenant are configured — a hosted/shared deploy). Leaving the
    default in place there makes the audit chain forgeable by anyone who knows
    the in-repo secret. Returns True when the dev default is in use in a
    non-local posture (the unsafe case), False otherwise."""
    settings = settings or get_settings()
    if settings.audit_hmac_secret == DEV_AUDIT_HMAC_SECRET and not is_local_only(settings):
        msg = (
            "INSECURE AUDIT SECRET: CFACTORY_AUDIT_HMAC_SECRET is still the "
            "in-repo dev default while API keys or multi-tenant mode are "
            "configured (hosted/shared posture). The tamper-evident audit chain "
            "is FORGEABLE — set CFACTORY_AUDIT_HMAC_SECRET to a real secret."
        )
        logger.error(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)
        return True
    return False


# ── Editable upstream endpoints ──────────────────────────────────────────────
# The three upstream URLs can be edited at runtime from the Services view. Edits
# mutate the shared Settings singleton (so every consumer picks them up live) and
# are persisted to a small JSON file in the workspace, so they survive a restart.

EDITABLE_SERVICES = ("aifactory", "pfactory", "tfactory")


def _overrides_path(settings: Settings) -> Path:
    return Path(settings.workspace_root).expanduser() / "service-endpoints.json"


def load_service_overrides(settings: Settings | None = None) -> Settings:
    """Apply any persisted endpoint overrides onto the settings instance."""
    settings = settings or get_settings()
    try:
        data = json.loads(_overrides_path(settings).read_text())
    except (FileNotFoundError, ValueError, OSError):
        return settings
    if isinstance(data, dict):
        for name in EDITABLE_SERVICES:
            url = data.get(name)
            if isinstance(url, str) and url:
                setattr(settings, f"{name}_api_url", url)
    return settings


def set_service_url(name: str, url: str, settings: Settings | None = None) -> None:
    """Update one upstream endpoint at runtime and persist it. Raises
    :class:`~cfactory.error_ref.InputRejectedError` (a :class:`ValueError`
    subclass, so existing ``except ValueError`` handlers keep working) on an
    unknown service or a malformed URL -- developer-written text about the
    caller's own request, safe to hand back verbatim (#718)."""
    settings = settings or get_settings()
    if name not in EDITABLE_SERVICES:
        raise InputRejectedError(f"unknown service: {name!r}")
    url = url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise InputRejectedError("url must start with http:// or https://")
    setattr(settings, f"{name}_api_url", url)
    path = _overrides_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    current = {n: getattr(settings, f"{n}_api_url") for n in EDITABLE_SERVICES}
    path.write_text(json.dumps(current, indent=2))


# ── Editable copilot settings ────────────────────────────────────────────────
# The copilot provider + model are editable at runtime from the Settings view.
# Edits mutate the Settings singleton and persist to a small JSON file (provider
# + model only — the API key is NEVER written to disk; it stays env/secret).

COPILOT_PROVIDERS = ("claude", "ollama")


def _copilot_settings_path(settings: Settings) -> Path:
    return Path(settings.workspace_root).expanduser() / "copilot-settings.json"


def load_copilot_overrides(settings: Settings | None = None) -> Settings:
    """Apply any persisted copilot provider/model overrides onto the settings."""
    settings = settings or get_settings()
    try:
        data = json.loads(_copilot_settings_path(settings).read_text())
    except (FileNotFoundError, ValueError, OSError):
        return settings
    if isinstance(data, dict):
        provider = data.get("provider")
        if isinstance(provider, str) and provider in COPILOT_PROVIDERS:
            settings.copilot_provider = provider
        model = data.get("model")
        if isinstance(model, str) and model:
            settings.copilot_model = model
    return settings


def set_copilot_settings(provider: str, model: str, settings: Settings | None = None) -> None:
    """Update the copilot provider + model at runtime and persist them. Raises
    :class:`~cfactory.error_ref.InputRejectedError` (a :class:`ValueError`
    subclass) on an unknown provider or empty model -- developer-written text
    about the caller's own request, safe to hand back verbatim (#718). The API
    key is not touched here — it is supplied via the environment/secret only."""
    settings = settings or get_settings()
    provider = (provider or "").strip().lower()
    if provider not in COPILOT_PROVIDERS:
        raise InputRejectedError(
            f"unknown provider: {provider!r} (expected one of {COPILOT_PROVIDERS})"
        )
    model = (model or "").strip()
    if not model:
        raise InputRejectedError("model must not be empty")
    settings.copilot_provider = provider
    settings.copilot_model = model
    path = _copilot_settings_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"provider": provider, "model": model}, indent=2))
