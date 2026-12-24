"""HITL action surface: propose (advise-only), execute (audited write), plus the
audit trail and the live activity feed.
"""

from __future__ import annotations

import posixpath
import re
from http import HTTPStatus
from typing import Annotated, Any
from urllib.parse import unquote, urlsplit

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from .access import CardAccess
from .actions import (
    PreparedAction,
    _base_url_for,
    _nothing_to_act_on,
    execute_action,
    propose,
)
from .api_deps import (
    ProposeRequest,
    action_transport_dep,
    audit_dep,
    cards_store_dep,
    deployment_admin_dep,
    store_dep,
)
from .audit import AuditStore, ChainReport
from .auth import require_scope
from .cards import CardStore
from .config import Settings, get_settings, resolve_tenant
from .enterprise import identity_dep
from .models import WorkItem
from .store import RowVersion, WorkItemStore
from .visibility import (
    RepoTable,
    project_of,
    repo_table,
    visible_access_dep,
    visible_store_dep,
)

router = APIRouter(tags=["actions"])

# AIFactory writes that accept work, so must not run on a paused task (Factory#3906).
_APPROVAL_WRITES = ("create-pr", "merge", "apply-correction")
_APPROVAL_PATH = re.compile(r"/api/tasks/([^/]+)/(?:worktree/(?:create-pr|merge)|apply-correction)")


def _writes_to_aifactory(settings: Settings, target_service: str) -> bool:
    """Decided by where the write goes, not by the label: services may share a URL."""
    try:
        destination = _base_url_for(settings, target_service)
    except KeyError:
        return False  # execute_action refuses an unknown service
    urls = (destination, settings.aifactory_api_url)
    return len({str(httpx.URL(url)).rstrip("/") for url in urls}) == 1


def _refused(status_code: int, error: str) -> dict[str, Any]:
    return {"status_code": status_code, "ok": False, "error": error, "steps": []}


def _approval_tasks(endpoints: list[str]) -> tuple[set[str], bool] | None:
    """The tasks these endpoints approve and whether any opens or merges a PR.

    None means an endpoint cannot be classified, so nothing may be sent.
    """
    task_ids: set[str] = set()
    opens_pr = False
    for endpoint in endpoints:
        # The server decodes once. A path still encoded after that is ambiguous.
        decoded = unquote(urlsplit(endpoint).path)
        if unquote(decoded) != decoded:
            return None
        path = posixpath.normpath(re.sub(r"/+", "/", decoded))
        if path.rsplit("/", 1)[-1].lower() not in _APPROVAL_WRITES:
            continue
        match = _APPROVAL_PATH.fullmatch(path)
        if match is None:
            return None
        task_ids.add(match.group(1))
        opens_pr = opens_pr or not path.endswith("/apply-correction")
    return task_ids, opens_pr


def _paused_error(task: object, task_id: str, *, opens_pr: bool) -> str | None:
    # Unpaused is only proven by this task's own body saying so.
    if not (
        isinstance(task, dict)
        and task.get("id") == task_id
        and isinstance(task.get("reviewReason", False), str | None)
    ):
        raise ValueError("invalid AIFactory task response")
    reason = task["reviewReason"]
    if reason in ("needs_input", "approval_rejected"):
        return "Answer in AIFactory before reviewing this task"
    if reason == "plan_review" and opens_pr:
        return "Approve the plan in AIFactory first"
    return None


def _pause_refusal(
    target_service: str, endpoints: list[str], transport: httpx.BaseTransport | None
) -> dict[str, Any] | None:
    """Why these writes must not be sent to a paused AIFactory task, or None."""
    settings = get_settings()
    if not _writes_to_aifactory(settings, target_service):
        return None
    approvals = _approval_tasks(endpoints)
    if approvals is None:
        return _refused(409, "cannot verify AIFactory review task")
    task_ids, opens_pr = approvals
    if not task_ids:
        return None
    headers = (
        {"Authorization": f"Bearer {token}"} if (token := settings.token_for("aifactory")) else {}
    )
    try:
        with httpx.Client(
            base_url=settings.aifactory_api_url, timeout=10.0, transport=transport, headers=headers
        ) as client:
            for task_id in task_ids:
                response = client.get(f"/api/tasks/{task_id}")
                response.raise_for_status()
                if error := _paused_error(response.json(), task_id, opens_pr=opens_pr):
                    return _refused(409, error)
    except (httpx.HTTPError, ValueError):
        return _refused(503, "could not verify AIFactory pause state")
    return None


@router.post("/api/actions/propose")
async def propose_action(
    req: ProposeRequest,
    store: Annotated[WorkItemStore, Depends(visible_store_dep)],
) -> PreparedAction:
    """Build (but do NOT execute) a PreparedAction for the given work item.

    Advise-only: this never touches an upstream service. 400 for an unknown
    kind; 404 if there's no work item for the correlation key; 409 if the item
    exists but has nothing to act on for this kind (e.g. every stage is
    terminal), with the reason in ``detail`` (#467)."""

    def _propose() -> tuple[PreparedAction | None, WorkItem | None]:
        action = propose(store, req.kind, req.correlation_key, req.note)
        return action, (store.get(req.correlation_key) if action is None else None)

    try:
        action, wi = await run_in_threadpool(_propose)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"unknown action kind: {req.kind!r}") from None
    if action is not None:
        return action
    if wi is None:
        raise HTTPException(status_code=404, detail=f"no work item for {req.correlation_key!r}")
    raise HTTPException(status_code=409, detail=_nothing_to_act_on(req.kind, wi))


def _authorize_execute(
    action: PreparedAction, visible: WorkItemStore, access: CardAccess, table: RepoTable
) -> RowVersion:
    """A restricted caller runs only what would be proposed now, on an item of a
    project they are ``member`` of (#636): the endpoint is sent with the service
    token. Returns the row version that was judged."""
    seen = visible.version(action.correlation_key)
    if seen is None:
        raise HTTPException(status_code=404, detail=f"no work item for {action.correlation_key!r}")
    access.require_project(project_of(seen[2], table), "member")
    note = action.payload.get("feedback") or action.payload.get("reason")
    proposed = propose(
        visible, action.kind, action.correlation_key, note if isinstance(note, str) else None
    )
    if visible.version(action.correlation_key) != seen:
        raise HTTPException(status_code=409, detail="The work item changed; propose again")
    sent = ("target_service", "method", "endpoint", "payload", "follow_ups")
    if proposed is None or any(getattr(proposed, f) != getattr(action, f) for f in sent):
        raise HTTPException(status_code=403, detail="Not the proposed action for this work item")
    return seen


@router.post("/api/actions/execute")
async def execute_prepared_action(  # noqa: PLR0913 — FastAPI dependency declarations
    action: PreparedAction,
    store: Annotated[WorkItemStore, Depends(store_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    actor: Annotated[str, Depends(identity_dep)],
    access: Annotated[CardAccess, Depends(visible_access_dep)],
    visible: Annotated[WorkItemStore, Depends(visible_store_dep)],
    cards: Annotated[CardStore, Depends(cards_store_dep)],
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
) -> dict[str, object]:
    """Run a CONFIRMED PreparedAction against its target service. This is the
    explicit write step — the caller has already reviewed the action.

    Every confirmed action is recorded in the audit log (the HITL trail)
    before the result is returned. The audit ``actor`` is the caller
    identity from the identity seam — an ``unattributed:key-<digest>``
    reference to the presented key when keys are configured, else ``"local"``.
    Never the key itself (#251).

    Requires the ``write`` scope when API keys are configured; in local
    single-user mode (no keys) it is open."""
    settings = get_settings()
    seen: RowVersion | None = None
    if access.restricted:
        tenant = resolve_tenant(x_tenant_id, settings)
        table = await run_in_threadpool(repo_table, cards.scoped(tenant), settings)
        seen = await run_in_threadpool(_authorize_execute, action, visible, access, table)
        store = visible
    endpoints = [action.endpoint, *(step.endpoint for step in action.follow_ups)]
    refusal = await run_in_threadpool(_pause_refusal, action.target_service, endpoints, transport)
    if refusal is not None:
        result = refusal
    else:
        result = await run_in_threadpool(
            execute_action,
            action,
            settings=settings,
            transport=transport,
            # The task can pause while earlier steps run, so look again each time.
            before_follow_up=lambda endpoint: _pause_refusal(
                action.target_service, [endpoint], transport
            ),
        )
    # Remove also prunes the card from CFactory's own board, not just the
    # upstream factory. The upstream DELETE is best-effort: an orphaned/failed
    # task whose upstream is already gone (404) must STILL leave the cockpit, so
    # prune the local work item regardless of the upstream result.
    # A paused task stays on the board: its refused delete changes nothing.
    if (
        refusal is None
        and not result.get("pause_refused")
        and action.kind == "delete_task"
        and result.get("reason") != "investigations_via_executor"
    ):
        # ``seen`` keeps a row changed or replaced during the upstream call.
        removed = await run_in_threadpool(store.delete, action.correlation_key, seen)
        result["work_item_removed"] = bool(removed)
        # A 404 from the upstream means the task is ALREADY gone (e.g. an orphaned
        # duplicate keyed by a bare spec_id with no live factory task). Combined
        # with the local prune, the Remove goal — card off the board — is achieved,
        # so report success instead of surfacing a confusing "Failed (404)" for a
        # task that has, in fact, been removed.
        if removed and int(result.get("status_code", 0)) == HTTPStatus.NOT_FOUND:
            result["ok"] = True
            result["status_code"] = int(HTTPStatus.OK)
    await run_in_threadpool(
        audit.record,
        actor=actor,
        kind=(
            "investigation_executor_refused"
            if result.get("reason") == "investigations_via_executor"
            else action.kind
        ),
        correlation_key=(
            action.correlation_key[:128]
            if result.get("reason") == "investigations_via_executor"
            else action.correlation_key
        ),
        target_service=action.target_service,
        endpoint=(
            str(result["refused_endpoint"])[:512]
            if result.get("reason") == "investigations_via_executor"
            else action.endpoint
        ),
        status_code=int(result.get("status_code", 0)),
        ok=bool(result.get("ok", False)),
    )
    return result


@router.get("/api/audit")
def list_audit(
    audit: Annotated[AuditStore, Depends(audit_dep)],
    access: Annotated[CardAccess, Depends(visible_access_dep)],
    after_id: Annotated[int | None, Query(ge=0)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, object]:
    """Recent confirmed actions, newest first — the human-in-the-loop trail.

    With ``after_id``, return up to ``limit`` newer entries in ascending ID
    order for incremental paging. Without it, return the latest entries first.

    ``attribution`` says what this trail is CAPABLE of naming, and it exists
    because the actor column alone cannot say (#251 part b). Every row here
    reads ``unattributed:key-<digest>`` in two very different situations: no IdP
    is configured, so no row will EVER name a person; or one is, and the tokens
    are silently failing to verify. A compliance reader asking "who approved
    this" must be able to tell those apart — the trail is sold as EU AI Act
    Article 14 human oversight, whose whole point is a named human, and a
    surface that stays quiet about naming nobody is the same defect
    :func:`ChainLine` was written for: it reads healthy while it knows nothing.

    ``oidc``
        An issuer is configured, so a confirmed action CAN be attributed to the
        person who confirmed it. Rows still fall back to the key reference for
        any request that arrived without a verifiable ID token.
    ``unattributed``
        No issuer. Every actor is a shared client, never a person. "Who
        approved this" is unanswerable here and must not be presented as
        satisfied.

    Deliberately configuration, not a live probe: answering "are tokens
    verifying right now" would mean a JWKS round-trip on a polled read. The
    residual — issuer set but verification failing — is visible anyway, because
    the reader has been told to expect ``user:`` actors and sees none.
    """
    access.require_org_admin()  # entries name work items of every project (#636)
    entries = audit.list(limit=limit, after_id=after_id)
    return {
        "count": len(entries),
        "attribution": "oidc" if get_settings().oidc_issuer else "unattributed",
        "entries": [e.model_dump(mode="json") for e in entries],
    }


@router.get("/api/audit/chain")
def audit_chain(
    audit: Annotated[AuditStore, Depends(audit_dep)],
    access: Annotated[CardAccess, Depends(visible_access_dep)],
    deployment_admin: Annotated[bool, Depends(deployment_admin_dep)],
) -> ChainReport:
    """The tamper-evidence verdict for the whole trail (#309).

    Deliberately NOT folded into ``GET /api/audit``, which the Audit view polls:
    this walks every row and recomputes every HMAC, where that one reads the
    latest hundred. The store serves a cached result for 30s so the endpoint
    cannot be turned into a full-table scan per request.

    Same READ scope as the rest of ``/api/*`` (enforced by the app's key
    middleware, including on the direct-to-backend editor host). Nothing here is
    narrower than what ``GET /api/audit`` already returns to the same caller —
    that serves whole entries with their full hashes, this serves counts, ids,
    kinds and hash prefixes. The HMAC secret is never an input to the response
    and never appears in it.

    Under project grants both are for org admins only (#636).

    The chain covers every tenant, so in multi-tenant mode only the default
    tenant reads this report (#679).
    """
    access.require_org_admin()
    if not deployment_admin:
        raise HTTPException(status_code=403, detail="Deployment administrator required")
    return audit.report()


@router.get("/api/activity")
def list_activity(
    store: Annotated[WorkItemStore, Depends(visible_store_dep)],
    limit: int = 50,
) -> dict[str, object]:
    """Live activity feed: completion events flattened across all work items,
    newest first. Read-only; powers the Audit page's Activity panel so it
    reflects real pipeline traffic even before any action is executed."""
    items = store.list()
    titles = {wi.correlation_key: wi.title for wi in items}
    events: list[dict[str, object]] = []
    for wi in items:
        for ev in wi.timeline:
            ts = ev.updated_at
            events.append(
                {
                    "service": ev.service.value,
                    "correlation_key": ev.correlation_key,
                    "status": ev.status,
                    "phase": ev.phase,
                    "updated_at": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                    "title": titles.get(ev.correlation_key),
                }
            )
    events.sort(key=lambda e: str(e["updated_at"]), reverse=True)
    return {"count": len(events), "activity": events[: max(0, limit)]}
