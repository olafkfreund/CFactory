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
from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from .actions import PreparedAction, _nothing_to_act_on, execute_action, propose
from .api_deps import ProposeRequest, action_transport_dep, audit_dep, store_dep
from .audit import AuditStore, ChainReport
from .auth import require_scope
from .config import get_settings
from .enterprise import identity_dep
from .models import WorkItem
from .store import WorkItemStore

router = APIRouter(tags=["actions"])

# AIFactory writes that accept work, so must not run on a paused task (Factory#3906).
_APPROVAL_WRITES = ("create-pr", "merge", "apply-correction")
_APPROVAL_PATH = re.compile(r"/api/tasks/([^/]+)/(?:worktree/(?:create-pr|merge)|apply-correction)")


def _pause_refusal(
    action: PreparedAction, transport: httpx.BaseTransport | None
) -> dict[str, Any] | None:
    if action.target_service != "aifactory":
        return None
    # Decided by destination alone: ``kind`` is whatever the client says it is.
    task_ids = set()
    for endpoint in [action.endpoint, *(step.endpoint for step in action.follow_ups)]:
        # The server decodes once. A path still encoded after that is ambiguous.
        decoded = unquote(urlsplit(endpoint).path)
        path = posixpath.normpath(re.sub(r"/+", "/", decoded))
        match = _APPROVAL_PATH.fullmatch(path)
        if unquote(decoded) == decoded:
            if path.rsplit("/", 1)[-1].lower() not in _APPROVAL_WRITES:
                continue
            if match is not None:
                task_ids.add(match.group(1))
                continue
        return {
            "status_code": 409,
            "ok": False,
            "error": "cannot verify AIFactory review task",
            "steps": [],
        }
    if not task_ids:
        return None
    settings = get_settings()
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
                task = response.json()
                # Unpaused is only proven by this task's own body saying so.
                if not (
                    isinstance(task, dict)
                    and task.get("id") == task_id
                    and isinstance(task.get("reviewReason", False), str | None)
                ):
                    raise ValueError("invalid AIFactory task response")
                if task.get("reviewReason") in (
                    "needs_input",
                    "approval_rejected",
                ):
                    return {
                        "status_code": 409,
                        "ok": False,
                        "error": "Answer in AIFactory before reviewing this task",
                        "steps": [],
                    }
    except (httpx.HTTPError, ValueError):
        return {
            "status_code": 503,
            "ok": False,
            "error": "could not verify AIFactory pause state",
            "steps": [],
        }
    return None


@router.post("/api/actions/propose")
async def propose_action(
    req: ProposeRequest,
    store: Annotated[WorkItemStore, Depends(store_dep)],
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


@router.post("/api/actions/execute")
async def execute_prepared_action(
    action: PreparedAction,
    store: Annotated[WorkItemStore, Depends(store_dep)],
    transport: Annotated[httpx.BaseTransport | None, Depends(action_transport_dep)],
    audit: Annotated[AuditStore, Depends(audit_dep)],
    _scope: Annotated[str | None, Depends(require_scope("write"))],
    actor: Annotated[str, Depends(identity_dep)],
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
    refusal = await run_in_threadpool(_pause_refusal, action, transport)
    if refusal is not None:
        result = refusal
    else:
        result = await run_in_threadpool(
            execute_action, action, settings=settings, transport=transport
        )
    # Remove also prunes the card from CFactory's own board, not just the
    # upstream factory. The upstream DELETE is best-effort: an orphaned/failed
    # task whose upstream is already gone (404) must STILL leave the cockpit, so
    # prune the local work item regardless of the upstream result.
    # A paused task stays on the board: its refused delete changes nothing.
    if (
        refusal is None
        and action.kind == "delete_task"
        and result.get("reason") != "investigations_via_executor"
    ):
        removed = await run_in_threadpool(store.delete, action.correlation_key)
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
    entries = audit.list(limit=limit, after_id=after_id)
    return {
        "count": len(entries),
        "attribution": "oidc" if get_settings().oidc_issuer else "unattributed",
        "entries": [e.model_dump(mode="json") for e in entries],
    }


@router.get("/api/audit/chain")
def audit_chain(audit: Annotated[AuditStore, Depends(audit_dep)]) -> ChainReport:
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
    """
    return audit.report()


@router.get("/api/activity")
def list_activity(
    store: Annotated[WorkItemStore, Depends(store_dep)],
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
