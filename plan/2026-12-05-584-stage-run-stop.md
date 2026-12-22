---
status: approved
issue: 584
spec: spec/2026-12-05-584-stage-run-stop.md
coders:
  1: claude # wave team implementer (Fable-only wave); steps run in order in one session
  2: claude # same session as step 1
  3: claude # same session
  4: claude # same session
  5: claude # same session
  6: claude # same session
tiers:
  1: "heavy — concurrency: the locked read-merge-write every stage write will use"
  2: "heavy — concurrency: revision, history and the stop guard decide which write wins"
  3: "standard — local guards in existing functions, each with a regression test"
  4: "heavy — concurrency and an upstream write: reserve, then relay to the exact task"
  5: "standard — routine REST route, MCP tool and audit wiring with a parity gate"
  6: "light — schema enum, description text and a regenerated contract file, existing checks"
reviewers:
  - codex # plan review of this draft, before approval
  - codex (diff) # diff review after step 6; a provider other than the implementer
files:
  - intent/2026-12-05-584-stage-run-stop.md
  - spec/2026-12-05-584-stage-run-stop.md
  - plan/2026-12-05-584-stage-run-stop.md
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/actions.py
  - apps/backend/cfactory/card_ops.py
  - apps/backend/cfactory/routes_cards.py
  - apps/backend/cfactory/mcp.py
  - apps/frontend-web/src/api.ts
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/cards.test.tsx
  - apps/frontend-web/src/api-contract.json # regenerated, never hand-edited
  - openapi.yaml
  - tests/test_card_stage_actions.py
  - tests/test_board_parity.py
  - tests/test_mcp.py
  - tests/test_mcp_board_tools.py
dependencies: []
---

# Plan: Run identity on stage_runs and an exact-run stop tool

Line numbers are for `origin/dev` at `d510f1d`. Backend paths are under
`apps/backend/cfactory/`. Other teams are editing `card_intake.py` (#583,
#617): re-locate by function name if the lines have moved, and change nothing
this plan does not name.

## Decisions (copied from the spec)

**Entry shape.** A plan/code/test entry of `cards.stage_runs` gains optional
keys: `run_id` (uuid4 string, one per attempt), `revision` (int, 1 for a new
attempt, +1 on every change to that entry), `upstream_id` (the intake
response's `task_id`, or null), `repository_id` (id of the repository the
card resolved to when the attempt was queued, rewritten once by `_send` with
the dispatch-time value; null when the tenant has no repository rows),
`stop_relay_at` (ISO time the last stop relay was reserved) and
`history` (at most 5 earlier attempts, newest first, each without its own
`history`). `ref` is unchanged. Entries
without `run_id` stay valid and still settle. No migration.

**New attempt.** `start_sequence` issues a new `run_id` for every stage it
queues. `_send` issues one unless the entry on the card it was given is
`queued` with a `run_id`. `_send` writes the `run_id` on its failed and its
dispatched record.

**States.** `stopping` and `stopped`, neither in `_PENDING`.

**Write path.** Every stage write goes through one locked
read-merge-write, `CardStore.update_stage_runs`. In the merge, per entry:
when the stored `run_id` is not the `run_id` the caller's copy of the card
had for that stage, the update is dropped (stale writer; null equals null,
so entries without `run_id` still settle); a different `run_id` moves the stored entry (if it has a `run_id`) to
`history` and sets `revision` 1; the same attempt gets `revision + 1`
(no revision for entries without `run_id`); an update to a `stopping` or
`stopped` entry is dropped unless it carries a different `run_id` or itself
sets `stopping`/`stopped`.

**Stop.** Reserve in one locked call, before any upstream request:

| Stored entry | Result |
| ------------ | ------ |
| `repository_id` is not the one recorded on the attempt (null matches null) | refused `run_not_found` |
| `run_id` not current and not in `history`, or the entry has no `run_id` | refused `run_not_found` |
| `run_id` only in `history` | refused `already_terminal` |
| `revision` differs from `expected_revision` | refused `revision_mismatch` |
| `done`, `failed`, `stopped` | refused `already_terminal` |
| `queued` | `stopped`, `detail: "stopped before dispatch"`, card `blocked`; outcome `stopped`; no relay |
| `dispatched` | `stopping`, `stop_relay_at` = now; relay |
| `stopping`, `stop_relay_at` less than 15 s ago | refused `stop_in_progress` |
| `stopping`, older or absent | `stop_relay_at` = now (revision rises); relay again |
| anything else | refused `not_stoppable` |

Relay: `POST /api/tasks/{upstream_id}/stop` on the entry's `service`,
through `execute_action`.

| Upstream answer | Entry | Outcome, reason |
| --------------- | ----- | --------------- |
| `ok` | `stopped`, card `blocked` | `stopped`, null |
| status 404, service `aifactory` | `stopped`, `detail: "upstream_not_running"`, card `blocked` | `stopped`, `upstream_not_running` |
| status 404, service `tfactory` | stays `stopping` | `stop_accepted`, `upstream_not_running` |
| anything else | stays `stopping` | `stop_accepted`, `upstream_unconfirmed` |
| service `pfactory` | stays `stopping`, no request | `stop_accepted`, `upstream_stop_unsupported` |
| no `upstream_id` | stays `stopping`, no request | `stop_accepted`, `no_upstream_id` |

Answer: `{repository_id, card_key, stage, run_id, revision, outcome, reason}`,
`revision` as stored after the call (the caller's `expected_revision` on a
refusal). A refusal is an HTTP 200 answer, writes nothing, calls nothing and
is not audited. The identity check is type-strict in one shared place:
`run_id` must be a `str`; `expected_revision` and a non-null `repository_id`
must be exactly `int` (`type(x) is int`, so not `bool` or `float`). Anything
else does not match. The gate is the write
scope plus the audit entry, as for the existing stage tools; the person's
approval is taken on the RFactory page.

**Guards.** `_settle` turns a `stopping` entry into `stopped`
(`detail: "upstream ended: <status>"`, card `blocked`) when the upstream
slice satisfies `is_terminal` (done or failed; `stuck` is not enough), and
otherwise leaves `stopping`/`stopped` alone.
`_advance` dispatches nothing while any stage is `stopping` or `stopped`.
`apply_status` does not map the work item's status onto the card while any
stage is `stopping` or `stopped`, checked in the same locked call that writes
the status. A `_send` whose record was dropped (after its write the stored
entry is not its `run_id` with status `dispatched`) answers
`dispatched: false`, `ok: false`, reason `superseded`. `refuse_reason` (that stage) and
`start_sequence` (any stage) refuse with `stage_stopping`. `dispatch_card`
treats `stopping` like `dispatched`. `stopped` is not `done`: the existing
tools start a new attempt and skip `done` stages.

**Read.** By `(repository_id, card_key, stage, run_id)`: the current entry or
the matching `history` item, as `{repository_id, card_key, stage, run_id,
revision, status, service, dispatched_at, detail, current}`. No match:
`StageRefusedError("run_not_found", ...)`.

**Surfaces.**

| Operation | REST | MCP | Scope |
| --------- | ---- | --- | ----- |
| stop | `POST /api/cards/{card_key}/actions/stop`, body `{repository_id, stage, run_id, expected_revision}` | `cfactory_stop_card_stage` | write |
| read | `GET /api/cards/{card_key}/stages/{stage}/runs/{run_id}?repository_id=` | `cfactory_get_card_stage_run` | read |

**Out of scope.** Matching a completion event to the exact attempt or
repository (#583). A dispatch reservation taken before the upstream call
(#617): until then a dispatch that read the card before a stop still reaches
the upstream; its record is dropped and the stop stands, but that upstream
task is not tracked. Re-ingesting a stopped test stage in TFactory (same
`spec_id`, existing workspace, 409). A manual override for a run that stays
`stopping`. A PFactory stop
route for plan sessions. CSS for the two new chips.

## Steps

1. `cards.py`, after `CardStore.update` (:931-952): add
   `update_stage_runs(self, card_key, mutate) -> Card | None`. One
   `self._session.begin()` transaction: run the no-op lock `UPDATE` exactly as
   `locked_investigation` does (:1001-1006) but scoped like `_get_row`
   (:818-822, tenant and not deleted), re-read the row with `_get_row`, call
   `mutate(dict(row.stage_runs or {}))`. `None` means no write. Otherwise it
   returns `(runs, card_fields)`: assign `row.stage_runs = runs`, `setattr`
   each card field, set `updated_at`, flush, return `self._card(row)`. Return
   `None` when the card does not exist.
   → verify by a new test in `tests/test_card_stage_actions.py` that calls it
   on a `CardStore` fixture: a `mutate` returning `None` leaves `updated_at`
   and `stage_runs` unchanged; a `mutate` that returns a merged dict persists
   and sees the row's current value, not a stale copy.
   Deps: none
   Also add `repository_id_for_card(self, card) -> int | None` beside
   `git_target_for_card` (:1763-1784): `resolve_repository(repository_id=
   card.repository_id, project=_issue_project(card.issue_ref))` (:1640) and
   return `.repository.id`, or `None` when nothing resolves. One test: a card
   with no `repository_id` whose `issue_ref` is in a non-default repository
   resolves to that repository's id.
   Traps: SQLAlchemy does not see an in-place edit of a JSON column (see
   `write_investigation` :1025-1030); always assign a new dict. Keep the
   `IntegrityError` handling of `update` out: this method never sets
   `issue_ref`.

2. `card_intake.py`:
   - :109-112: add `STOPPING, STOPPED = "stopping", "stopped"` and
     `_STOP_STATES = (STOPPING, STOPPED)`. Leave `_PENDING` as it is. Update
     the entry-shape comment at :462-466.
   - `_write_runs` (:487-495): replace the body with a call to
     `store.update_stage_runs(card.card_key, mutate)` where `mutate` merges
     `updates` into the row's runs with the four merge rules above and
     returns `(runs, card_fields)`. The stale-writer rule compares the row's
     `run_id` for the stage with `_runs(card).get(stage, {}).get("run_id")`
     from the `card` argument (the stage may have no entry yet), so no caller
     passes anything new. Put the per-entry merge in a small helper
     `_merge_run(stored, fields) -> dict | None` (`None` = dropped by the stop
     guard). When every update is dropped and there are no `card_fields`,
     return `None`. When updates are dropped, drop `card_fields` too (a stale
     `_send` must not set `status="in_progress"` on a stopped card). Keep the
     `or card` fallback.
   - `_send` (:543-608): before `execute_action`, compute
     `entry = _runs(card).get(stage.value, {})` and
     `run_id = entry["run_id"] if entry.get("status") == QUEUED and entry.get("run_id") else str(uuid4())`.
     Add `"run_id": run_id` to both the failed (:568) and the dispatched
     (:588-596) record, and `"upstream_id"` to the dispatched one:
     `str(body["task_id"])` when the response body is a dict with a truthy
     `task_id`, else `None`. Add
     `"repository_id": store.repository_id_for_card(card)` to both records
     (the dispatch-time value, also when the run was queued earlier). After
     the dispatched write, if the returned card's entry is not this `run_id`
     with status `DISPATCHED` (the write was dropped), return `{"dispatched": False, "ok":
     False, "stage": ..., "target_service": ..., "reason": "superseded: the
     stage changed while it was being dispatched"}` instead of the success
     shape.
   - `start_sequence` (:761-769): add `"run_id": str(uuid4())` and
     `"repository_id": store.repository_id_for_card(card)` to each queued
     record.
   → verify by new tests: a dispatched stage has `run_id`, `revision` and
   `upstream_id == "task-7"`; `run` gives each queued stage its own `run_id`,
   and the first stage keeps its `run_id` from queued to dispatched with a
   higher revision; a second attempt after a failure has a new `run_id`,
   `revision == 1`, and the failed attempt is `history[0]`; after seven
   attempts `history` has five items and none has a `history` key; a
   `_write_runs` call given a stale `Card` (read before another attempt
   replaced the entry) changes nothing; a `_send` given a card read before the
   stage was queued and stopped leaves the entry `stopped` and answers
   `superseded`, and so does a `_send` given a card read while the stage was
   already `queued` (same `run_id`) when the stop lands before its write
   (interleave by calling `card_intake` functions directly with the earlier
   `cards.get(...)` result); a card whose `repository_id` is changed between
   queue and dispatch records the dispatch-time id, and a later change does
   not alter a dispatched entry; on a tenant with no repository rows the
   entry's `repository_id` is null; an entry written
   directly with `cards.update` without `run_id` still settles to `done` on
   `complete(...)`. Then `just test tests/test_card_stage_actions.py
   tests/test_card_intake.py` (or the intake test file that exists) → pass.
   Deps: 1
   Traps: `_send` is also reached from `dispatch_card` (tier routing), where
   no queued entry exists: it must still get a `run_id`. `from uuid import
   uuid4` is a new import. Do not change `_upstream_key` or `ref`.

3. `card_intake.py` guards:
   - `refuse_reason` (:408-424): after the `stage_already_running` rule, refuse
     with `StageRefusal("stage_stopping", ...)` when
     `stage_status(card, stage) == STOPPING`. Add it to the rule list comment
     (:373-392).
   - `dispatch_card` (:627): `in (DISPATCHED, DONE, STOPPING)`.
   - `start_sequence` (:740-750): after the `live` check, the same refusal for
     the first stage that is `STOPPING`.
   - `_settle` (:775-792): keep the `!= DISPATCHED` skip for everything except
     `STOPPING`. For a `STOPPING` entry whose slice status satisfies
     `is_terminal` (import it from `.status_taxonomy`, :57), write
     `{"status": STOPPED, "detail": f"upstream ended: {status}"}` and pass
     `status="blocked"` to `_write_runs`.
   - `_advance` (:806-813): after the `DISPATCHED` check, return `card` when
     any stage's status is in `_STOP_STATES`.
   - `apply_status` (:870-879): replace the final `cards.update(...,
     {"status": status})` with `cards.update_stage_runs(card.card_key,
     mutate)` where `mutate(runs)` returns `None` when any plan/code/test
     entry's status is in `_STOP_STATES`, else `(runs, {"status": status})`.
     When it wrote nothing, return `advanced if advanced != card else None`.
   → verify by new tests (they need step 4's stop to set the state; until
   then set it with `cards.update`): after a stop of the running plan stage of
   a `run`, `complete(client, "pfactory", ...)` leaves code `queued`, sends
   nothing to `CODE_DOOR`, and the card is not `done`; a late
   `complete(client, "aifactory", ...)` leaves a `stopped` code entry
   `stopped`; a `stopping` entry becomes `stopped` on a terminal event and
   stays `stopping` on a `stuck` event; plan, code and run answer 409
   `stage_stopping` while `stopping`; with `card_intake._advance` wrapped
   (monkeypatch) so that a stop is committed just after it returns, the
   completion event leaves the card `blocked`, not `done`.
   Deps: 2
   Traps: `refuse_reason` and `start_sequence` are near the ruff branch and
   return ceilings (`PLR0911`, `PLR0912`); if the linter objects, fold the new
   refusal into the existing running check rather than adding `noqa`. The
   mirror in `apps/frontend-web/src/cards.ts` is step 6.

4. Stop and read in the domain layer:
   - `actions.py` :68: add `STOP_TASK_ENDPOINT = "/api/tasks/{task_id}/stop"`;
     :80-91: add `"stop_stage"` to `ActionKind`.
   - `card_intake.py`, after `start_sequence`: `find_run(card, stage, run_id)
     -> tuple[dict, bool] | None` (entry, is-current) reading the current
     entry then `history`; and `stop_stage(store, card, stage, run_id,
     expected_revision, *, repository_id, settings=None, transport=None) -> dict` returning
     `{"outcome", "reason", "revision", "relay"}` (`relay` is the
     `execute_action` result or `None`, for the audit entry). The reservation
     is a `mutate` closure passed to `store.update_stage_runs` that applies
     the reserve table to the row's current entry and records its verdict in a
     local. The repository row of the table is checked there too, against the
     entry's `repository_id` only (no fallback to the card). Put the identity
     comparison in one helper, `_same_identity(entry, repository_id, run_id)`,
     with the type rules above (`type(x) is int`, `isinstance(run_id, str)`),
     and use it from `find_run` as well. `stop_relay_at` is
     `datetime.now(UTC).isoformat()`; the 15 s rule is a module constant
     `_STOP_RELAY_GRACE_S = 15` with a comment that it must exceed
     `execute_action`'s 10 s timeout. The 404 rule is a module constant
     `_NOT_RUNNING_MEANS_STOPPED = {Service.AIFACTORY.value}` with the reason
     in a comment. The relay builds
     `PreparedAction(kind="stop_stage", correlation_key=card.correlation_key or card.card_key, target_service=<entry service>, method="POST", endpoint=STOP_TASK_ENDPOINT.format(task_id=quote(upstream_id, safe=":")), rationale=...)`
     and calls `execute_action`. The final `stopped` write is ONE
     `store.update_stage_runs` call whose `mutate` re-checks `run_id` and
     `status == STOPPING` on the row and merges with `_merge_run` directly.
     Never call `_write_runs` or any other store method from inside a
     `mutate`: the outer transaction already holds the lock.
   → verify by new tests: stop of a dispatched code run → outcome `stopped`,
   `upstream.paths` contains `/api/tasks/task-7/stop` exactly once, entry
   `stopped`, card `blocked`; wrong `run_id`, stale `expected_revision` →
   `refused` with the right reason, `upstream.paths` unchanged and
   `cards.get(...)` equal to before; a queued run → `stopped`, no stop path
   called; `upstream.fail_at("/api/tasks/task-7/stop")` → `stop_accepted`
   `upstream_unconfirmed`, entry `stopping`; an immediate second stop with the
   new revision → `refused` `stop_in_progress`, no request; after
   `stop_relay_at` is aged past 15 s (rewrite the entry through the store) and
   the override removed, a stop with the current revision → `stopped`, and a
   second caller reusing that same revision → `revision_mismatch`; an
   override of `(404, {"detail": "Task is not running"})` on a code run →
   `stopped` `upstream_not_running`, on a test run → `stop_accepted`
   `upstream_not_running` with the entry `stopping`; `expected_revision`
   given as `True`, `1.0` or `"1"` to `stop_stage` → `refused`, no request; a
   dispatched plan run → `stop_accepted`
   `upstream_stop_unsupported`, no request; a dispatched code run whose
   intake answer had no `task_id` (override `CODE_DOOR` with
   `{"spec_id": "003-x", "correlation_key": "o/r#42"}`) → `stop_accepted`
   `no_upstream_id`, no request; a stop naming a `run_id` that is only in
   `history` → `refused` `already_terminal`, no request; `find_run` returns the stopped
   attempt with `current False` after `run` started a newer one, and that
   `run` skipped `done` stages and issued a new `run_id`.
   Deps: 3
   Traps: `PreparedAction` validates the endpoint (`is_safe_endpoint`) and
   `execute_action` refuses any path with a segment starting `investigation`
   (:51-60); `quote` comes from `urllib.parse`. `execute_action` never raises
   and returns `status_code: 0` on a transport error: that is
   `upstream_unconfirmed`. Keep `stop_stage` under the branch ceiling by
   splitting reserve and relay into two helpers. `card_intake` must not import
   `card_ops` (it is the other direction).

5. Surfaces:
   - `card_ops.py`, after `run_card_sequence` (:448-465):
     `stop_card_stage(store, ctx, card_key, *, repository_id, stage, run_id,
     expected_revision, transport=None) -> dict` and
     `get_card_stage_run(store, card_key, *, repository_id, stage, run_id)
     -> dict`. Both: `parse_stage` (else `UnknownStageError`), `get_card`
     (raises `CardNotFoundError`; an investigation card raises
     `InvestigationCardError`). The repository check is in `card_intake`
     (step 4) for the stop; the read applies the same comparison to the entry
     or history item `find_run` returned and raises
     `StageRefusedError("run_not_found", ...)` on a mismatch. `stop_card_stage` builds the answer from
     `card_intake.stop_stage` and, when the outcome is not `refused`, calls
     `ctx.audit.record(actor=ctx.actor, kind="stop_card_stage",
     correlation_key=card.correlation_key or card_key, target_service=<entry
     service>, endpoint=f"{ctx.endpoint}/{card_key}", status_code=<relay
     status_code or 0>, ok=<relay is None or relay["ok"]>)`.
   - `routes_cards.py`, after `run_card` (:375-384): the two routes of the
     table. The stop body is a small pydantic model with `repository_id: int`,
     `stage: str`, `run_id: StrictStr`, `expected_revision: StrictInt`, and
     `repository_id: StrictInt | None` (required, nullable). Reuse
     `StageActionDeps` for the stop; the read needs only the store and
     `require_scope("read")` (copy the dependencies of `get_card` :212-221).
     Map errors as `_stage_action` does (:70-87); unknown stage is 422.
   - `mcp.py`: tool schemas after `cfactory_run_card` (:423-440), both
     requiring every argument (`repository_id` is
     `{"type": ["integer", "null"]}`, `expected_revision` is
     `{"type": "integer"}` with no minimum); the handlers pass the raw
     argument values through, without `_repository_id(args)`, so the shared
     strict check decides; `TOOL_SCOPES` (:1141-1145):
     stop `WRITE`, read `READ`; handlers in `_TOOL_HANDLERS` (:1671-1674).
     The GET route takes `repository_id` as an optional integer query
     parameter; absent means null.
   - `tests/test_board_parity.py` :95-98: two `BoardOperation` lines.
     `tests/test_mcp.py` :114-123 and `tests/test_mcp_board_tools.py` :61-65:
     add the tool names where those lists enumerate tools (the stop to the
     write-scope list with valid arguments).
   → verify by new tests: the stop and the read over MCP give the same
   payload as over REST, including the read of a stopped attempt through the
   GET route and the MCP tool after `run` started a newer one (`current` is
   false); a wrong `repository_id` is `run_not_found` on both;
   `expected_revision` 0 is `revision_mismatch` on both; `true`, `1.0` and
   `"1"` as `expected_revision` stop nothing on either surface (MCP: refused;
   REST: 422) and send no request;
   a stop writes one audit entry of kind `stop_card_stage` and a refusal
   writes none. Then `just test tests/test_board_parity.py tests/test_mcp.py
   tests/test_mcp_board_tools.py tests/test_card_stage_actions.py` → pass.
   Deps: 4
   Traps: the parity gate fails if a route exists without a tool or the
   reverse, and checks scope from the HTTP method. `StageRefusedError` is
   already mapped at `mcp.py` :1735 and `routes_cards.py` :79; add no new
   exception type. FastAPI signatures here carry `# noqa: PLR0913` with a
   reason when they exceed the argument limit; prefer the deps dataclass.

6. Contract and cockpit:
   - `apps/frontend-web/src/api.ts` :1566: add `"stopping", "stopped"` to the
     `status` enum.
   - `apps/frontend-web/src/cards.ts` `stageBlocker` (:68-82): return
     `` `${stage} is being stopped` `` when the action's stage (for `run`:
     any stage) is `stopping`. One test in `cards.test.tsx` beside :369-376,
     and one that `CardSchema` parses a `stopped` entry with `run_id`,
     `revision` and `history`.
   - `openapi.yaml` :1401-1409: extend the `stage_runs` description with the
     new keys and the two states. Hand-edited file; keep block style.
   - Regenerate the contract:
     `PYTHONPATH=apps/backend apps/backend/.venv/bin/python scripts/dump_api_contract.py`
     and commit `apps/frontend-web/src/api-contract.json`.
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/python
   scripts/dump_api_contract.py --check` → exit 0;
   `cd apps/frontend-web && npm run typecheck && npm test` → pass.
   Deps: 5
   Traps: never edit `api-contract.json` by hand. The worktree has no
   `apps/backend/.venv` and no `apps/frontend-web/node_modules`: symlink the
   venv from the main clone; for the frontend hooks run `npm ci` in the
   worktree. Never skip hooks. `openapi.yaml` must stay a valid 3.0.3
   document (no commas in a flow-style description).

## Post-merge

1. Tell RFactory#28 the tool names, the answer shape and the reason codes.
2. Open a PFactory issue for a plan-session stop route if the owner wants
   `stopped` for a running plan stage before the session ends.
3. Open a TFactory issue: `POST /api/tasks/{id}/stop` answers 404 while the
   ingest planner is still running, and `/api/specs/ingest` answers 409 for a
   stopped spec's existing workspace, so a stopped test stage cannot be
   confirmed by the relay or resumed until TFactory changes.

## Tests

- `just test` → the whole backend suite passes (run it with the venv
  symlinked; `PYTHONPATH=apps/backend`).
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python scripts/dump_api_contract.py --check` → exit 0.
- `cd apps/frontend-web && npm run lint && npm run typecheck && npm test` → pass.
- `ruff check apps/backend tests && ruff format --check apps/backend tests` → clean.

## Rollback

Revert the PR. Entries already written with `run_id`, `revision`,
`upstream_id` or `history` are ignored by the old code. An entry left
`stopping` or `stopped` is unknown to the old code: the old `stage_status`
readers treat it as neither running nor done, so `run` re-queues it, and the
old cockpit schema rejects the card until the entry is rewritten. Before a
rollback, resume or clear such entries (list cards whose `stage_runs` contain
`stopping` or `stopped`).

## Draft review

Codex plan review (`codex exec --sandbox read-only`, 2026-12-05), round 1:
NOT READY, 6 findings.

1. Blocker, "no enforceable human approval gate" (AGENTS.md:91): REFUTED as a
   plan defect, kept for the owner. The existing stage tools
   (`cfactory_plan_card` … `cfactory_run_card`, `cfactory_investigation_stop`)
   write upstream on the write scope plus an audit entry, and the issue places
   the person's approval on the RFactory page. The decision is now stated in
   the spec (D4) and above. If the owner wants CFactory to verify an approval
   token, that is a spec change.
2. Blocker, a stale dispatch can replace a stopped run: CONFIRMED, fixed. New
   stale-writer merge rule, `_send` answers `superseded`, interleaving tests
   in steps 2 and 4.
3. Blocker, a completion can still write `done` after a stop: CONFIRMED,
   fixed. `apply_status` checks and writes in one locked call (step 3), with
   an interleaving test.
4. Blocker, the repository check can reject the repository that ran the
   task: CONFIRMED, fixed. `repository_id` is recorded on the attempt through
   `resolve_repository` and compared from there (steps 1, 2, 4).
5. High, `stuck` treated as ended: CONFIRMED, fixed. `is_terminal` (step 3),
   with a test.
6. High, verification gaps: CONFIRMED, fixed. Tests added for the historical
   read over both surfaces, a stop of a historical id, `no_upstream_id` and
   the history cap; `expected_revision` has no minimum on either surface.

Claims: "approved decisions" while the spec is a draft, CONFIRMED, heading
renamed. Upstream stop routes UNVERIFIED by the reviewer: checked in the
sibling clones, `POST /api/tasks/{task_id}/stop` exists in AIFactory, PFactory
and TFactory (`apps/web-server/server/routes/execution.py`), answers 404
`Task is not running` and `{"success": true, ...}`; PFactory plan sessions
have approve, reject and process only. Only the current attempt is ever
relayed, so a reused upstream `task_id` cannot reach an older attempt.

Round 2 (same command, fixes of round 1 confirmed for findings 3 and 5):
NOT READY, 7 findings. This was the last round; the fixes below were not
re-reviewed.

1. Blocker, an in-flight stop retry can reach a newer run that reuses the
   task id: CONFIRMED, narrowed. Every relay is reserved under the lock with
   `stop_relay_at` and a revision bump, and a retry within 15 s is refused
   `stop_in_progress`. A relay that the upstream processes after the 10 s
   client timeout is a remaining risk (spec, Risks).
2. Blocker, the final write would call `_write_runs` inside a locked
   `mutate`: CONFIRMED, fixed in step 4.
3. High, a dropped dispatch record with the same `run_id` still reports
   success: CONFIRMED, fixed. `_send` checks `run_id` and `dispatched`; the
   stale check tolerates a missing entry; test added.
4. High, queue-time repository can differ from the dispatch target, and a
   null repository cannot be named: CONFIRMED, fixed. `_send` records the
   dispatch-time id; `repository_id` is nullable on both surfaces; no
   fallback to the card snapshot.
5. High, TFactory's 404 does not prove the run stopped: CONFIRMED, fixed.
   Only AIFactory's 404 is `stopped`; TFactory's leaves `stopping`.
6. High, a stopped test stage cannot be re-ingested by TFactory (409):
   CONFIRMED, deferred. Upstream behaviour that a re-run of a failed test
   stage already meets today; listed under Out of scope and Post-merge 3.
7. High, wrong-type revisions (`True`, `1.0`) compare equal to 1: CONFIRMED,
   fixed. One shared type-strict check, strict REST fields, tests on both
   surfaces.

## Deviations

Implementation (steps 1-6, one session):

1. `find_run(card, stage, run_id, *, repository_id)` takes the repository too,
   and both it and the reservation go through one helper `_find`, which applies
   `_same_identity` to the current entry and to each `history` item. The plan
   had `find_run` match on `run_id` and `card_ops` repeat the comparison; one
   place is harder to get wrong.
2. A new attempt starts from its own fields only (plus `revision` and
   `history`). `ref`, `dispatched_at`, `upstream_id` and `stop_relay_at` of the
   earlier attempt are not carried into the new entry; they stay on the
   `history` item. Carrying `upstream_id` over would let a stop of a queued
   attempt name the previous attempt's upstream task.
3. `update_stage_runs` returns the stored card also when `mutate` returns
   `None`, so `_send` can compare the stored entry with what it tried to write.
   `stop_stage` also returns `service` (for the audit entry), and the
   `superseded` answer also carries `status_code` (the audit entry reads it).
4. `repository_id_for_card` answers `None` when the card names a repository
   that no longer exists, instead of raising inside `_send`.
5. `mcp.py` maps `UnknownStageError` to an error payload (it was unmapped
   because no tool took a stage argument before), and `routes_cards.py` has
   one helper `_run_identity_call` with the error mapping of `_stage_action`.
6. `# noqa` with a reason on `_reserve_stop` (`PLR0911`, one return per table
   row) and on `stop_stage` / `stop_card_stage` (`PLR0913`, the identity is
   four values).
7. Tests: the completion-during-stop interleaving stops a second in-flight
   stage (plan) while the code completion is handled; `stage_stopping` is
   asserted for `plan` and `run`.

From the diff review (details under Review triage):

8. The stale-writer rule compares `revision` as well as `run_id`; while any
   stage is `stopping`/`stopped` a stage write can set the card status only
   to `blocked`; `start_sequence` writes its queue records all or nothing and
   answers `superseded` (409) when the card changed under it.
9. No new attempt starts while a stop relay may be in flight: while
   `stopping`, and for 15 s after `stop_relay_at` once `stopped`
   (`stage_stopping`). The plan let a `stopped` stage restart at once.
10. `_settle` decides on the row's current records inside the locked call
    instead of on the card it was given.
11. The MCP handlers pass `""` for an omitted `repository_id`, so it matches
    nothing instead of matching null.

12. Round 3: `_send` sends nothing while a stop relay may be in flight
    (`superseded`); a relay is sent only within 5 s of its reservation;
    `_settle` settles only the `run_id` its caller saw; the stop answer is
    built from the entry as stored after the relay.

The three Draft review findings left open:

- Round 1 finding 1 (no approval gate enforced by CFactory): not changed.
  Spec decision D4, approved by the owner: write scope plus an audit entry, as
  for the existing stage tools; the person's approval is taken on the RFactory
  page. The stop route and tool require the write scope (in the write-scope
  test list) and every stop that is not refused writes one `stop_card_stage`
  audit entry (tested).
- Round 2 finding 1 (a relay the upstream processes late can reach a newer
  run that reuses the task id): not closed, and it cannot be closed in
  CFactory alone, because the upstream stop route takes only a task id. What
  is implemented: every relay is reserved under the lock with `stop_relay_at`
  and a revision bump, a retry within 15 s is refused, new attempts are
  refused while the entry is `stopping`, and a new attempt does not inherit
  `upstream_id` (deviation 2). The remaining window needs an upstream stop
  that names the attempt; that belongs with #617 or an AIFactory issue.
- Round 2 finding 6 (TFactory answers 409 when a stopped test stage is
  ingested again): not changed. Upstream behaviour that a re-run of a failed
  test stage already meets today; Post-merge 3 opens the TFactory issue.

- Commit the stop audit entry with the reservation and save the signed relay result on the same row (post-merge review).
- Stamp each dispatched attempt with the repository ID from its prepared target (post-merge review).
- Read the named attempt from current state or history after the relay (post-merge review).
- Files outside `files:` for this follow-up: `apps/backend/cfactory/audit.py` (relay result column and signature), migration `a61fbc2d849e_stop_audit_relay_result.py`, `tests/test_notes_publication_store.py` (expected Alembic head), and `apps/frontend-web/package-lock.json` (cross-spawn 7.1.0 → 7.1.2 for CVE-2026-137197, which failed the Trivy check on dev).

## Evidence

- `pytest tests -q` (whole backend suite, 2026-12-05): 1632 passed, 1 skipped,
  1 failed; the failure was `test_api_contract_gate` run before the contract
  was regenerated, and it passes after (`pytest tests/test_api_contract_gate.py
  tests/test_card_stage_actions.py tests/test_board_parity.py` → 62 passed).
- `scripts/dump_api_contract.py --check` → exit 0.
- `ruff check apps/backend/cfactory` and `ruff format --check` → clean.
- Frontend: `npm run typecheck` → exit 0; `vitest run src/cards.test.tsx
  src/apiContract.test.ts` → 114 passed.

## Review triage

Codex diff review, round 1 (2026-12-05): NOT READY, 4 findings.

1. Blocker, a `run` that read the card before a stop can replace the stopped
   attempt and dispatch: CONFIRMED, fixed. The stale-writer rule now compares
   `revision` as well as `run_id`, and `start_sequence` answers `superseded`
   and dispatches nothing when any of its queue writes was dropped. Test added.
   This is a deviation from the plan's merge rule (run_id only).
2. High, one stage's dispatch write can set a card `in_progress` after another
   stage was stopped: CONFIRMED, fixed. In the locked write the card status
   can only become `blocked` while any stage is `stopping`/`stopped`. Test
   added.
3. High, CFactory does not enforce the human approval gate (AGENTS.md:91 vs
   spec D4): not changed; the owner approved D4. Kept for the owner, as in
   the Draft review.
4. An omitted MCP `repository_id` was read as null: CONFIRMED, fixed. The
   handlers pass a value that matches nothing. Test added.

Codex diff review, round 2 (2026-12-05): NOT READY, 3 findings; round 1
fixes 1, 2 and 4 confirmed.

1. Blocker, a reserved stop can reach a replacement run before any timeout (a
   completion settles the old run and a new attempt reuses the task id before
   the relay is sent): CONFIRMED, fixed. No new attempt starts while a relay
   may be in flight: while `stopping`, and for 15 s after `stop_relay_at` once
   `stopped`. Enforced in the locked merge (`_merge_run`), and answered up
   front as `stage_stopping` by plan/code/test/run. Deviation from the plan
   (a `stopped` stage could be restarted at once; a `stopping` entry yielded
   to a new `run_id`). A stop of a queued run sends no relay and is not held.
   Test added.
2. High, a terminal event that read the card before the stop was reserved
   left the run `stopping` for good: CONFIRMED, fixed. `_settle` decides on
   the row's current records inside the locked call. Test added.
3. High, a `superseded` sequence start still committed its other queue
   writes: CONFIRMED, fixed. The queue write is all or nothing. Test extended.

Codex diff review, round 3 (2026-12-05, the last round): NOT READY, 4
findings; round 2 fixes 2 and 3 confirmed. The fixes below were NOT
re-reviewed.

1. Blocker, promotion to `ready` could dispatch a replacement during the stop
   grace period (the locked merge rejected its record only after the intake
   request had gone out): CONFIRMED, fixed. `_send`, the one function every
   dispatch path goes through, sends nothing while a stop relay may be in
   flight and answers `superseded`. Test added.
2. High, a worker paused between the reservation and the relay could send the
   stop after the grace period: CONFIRMED, fixed. A relay is sent only within
   5 s of its reservation (15 s grace minus the 10 s request timeout);
   otherwise nothing is sent and the answer is `stop_accepted`
   `upstream_unconfirmed`. Test added.
3. High, `_settle` could apply a completion to a replacement attempt that
   appeared after the handler read the card: CONFIRMED, fixed. It settles
   only the `run_id` the handler saw (any revision). Test added.
4. Medium, the answer could say `stop_accepted` with the reservation's
   revision after a completion settled the run during the relay: CONFIRMED,
   fixed. The answer is built from the entry as stored after the relay.
