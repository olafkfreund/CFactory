---
status: draft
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

## Approved decisions (copied from the spec)

**Entry shape.** A plan/code/test entry of `cards.stage_runs` gains optional
keys: `run_id` (uuid4 string, one per attempt), `revision` (int, 1 for a new
attempt, +1 on every change to that entry), `upstream_id` (the intake
response's `task_id`, or null) and `history` (at most 5 earlier attempts,
newest first, each without its own `history`). `ref` is unchanged. Entries
without `run_id` stay valid and still settle. No migration.

**New attempt.** `start_sequence` issues a new `run_id` for every stage it
queues. `_send` issues one unless the entry on the card it was given is
`queued` with a `run_id`. `_send` writes the `run_id` on its failed and its
dispatched record.

**States.** `stopping` and `stopped`, neither in `_PENDING`.

**Write path.** Every stage write goes through one locked
read-merge-write, `CardStore.update_stage_runs`. In the merge, per entry:
a different `run_id` moves the stored entry (if it has a `run_id`) to
`history` and sets `revision` 1; the same attempt gets `revision + 1`
(no revision for entries without `run_id`); an update to a `stopping` or
`stopped` entry is dropped unless it carries a different `run_id` or itself
sets `stopping`/`stopped`.

**Stop.** Reserve in one locked call, before any upstream request:

| Stored entry | Result |
| ------------ | ------ |
| `repository_id` is not the card's (or the tenant default's when the card names none) | refused `run_not_found` |
| `run_id` not current and not in `history`, or the entry has no `run_id` | refused `run_not_found` |
| `run_id` only in `history` | refused `already_terminal` |
| `revision` differs from `expected_revision` | refused `revision_mismatch` |
| `done`, `failed`, `stopped` | refused `already_terminal` |
| `queued` | `stopped`, `detail: "stopped before dispatch"`, card `blocked`; outcome `stopped`; no relay |
| `dispatched` | `stopping`; relay |
| `stopping` | no write; relay again |
| anything else | refused `not_stoppable` |

Relay: `POST /api/tasks/{upstream_id}/stop` on the entry's `service`,
through `execute_action`.

| Upstream answer | Entry | Outcome, reason |
| --------------- | ----- | --------------- |
| `ok` | `stopped`, card `blocked` | `stopped`, null |
| status 404 | `stopped`, `detail: "upstream_not_running"`, card `blocked` | `stopped`, `upstream_not_running` |
| anything else | stays `stopping` | `stop_accepted`, `upstream_unconfirmed` |
| service `pfactory` | stays `stopping`, no request | `stop_accepted`, `upstream_stop_unsupported` |
| no `upstream_id` | stays `stopping`, no request | `stop_accepted`, `no_upstream_id` |

Answer: `{repository_id, card_key, stage, run_id, revision, outcome, reason}`,
`revision` as stored after the call (the caller's `expected_revision` on a
refusal). A refusal is an HTTP 200 answer, writes nothing, calls nothing and
is not audited.

**Guards.** `_settle` turns a `stopping` entry into `stopped`
(`detail: "upstream ended: <status>"`, card `blocked`) when the upstream
slice is terminal, and otherwise leaves `stopping`/`stopped` alone.
`_advance` dispatches nothing while any stage is `stopping` or `stopped`.
`apply_status` does not map the work item's status onto the card while any
stage is `stopping` or `stopped`. `refuse_reason` (that stage) and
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
repository (#583). A dispatch reservation that closes the window between
`_advance` reading a card and `_send` writing it (#617). A PFactory stop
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
     `updates` into the row's runs with the three merge rules above and
     returns `(runs, card_fields)`. Put the per-entry merge in a small helper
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
     `task_id`, else `None`.
   - `start_sequence` (:761-769): add `"run_id": str(uuid4())` to each queued
     record.
   → verify by new tests: a dispatched stage has `run_id`, `revision` and
   `upstream_id == "task-7"`; `run` gives each queued stage its own `run_id`,
   and the first stage keeps its `run_id` from queued to dispatched with a
   higher revision; a second attempt after a failure has a new `run_id`,
   `revision == 1`, and the failed attempt is `history[0]`; an entry written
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
     `is_failure_or_stuck` or `is_done`, write
     `{"status": STOPPED, "detail": f"upstream ended: {status}"}` and pass
     `status="blocked"` to `_write_runs`.
   - `_advance` (:806-813): after the `DISPATCHED` check, return `card` when
     any stage's status is in `_STOP_STATES`.
   - `apply_status` (:870-877): after `_advance`, when any stage of `advanced`
     is in `_STOP_STATES`, return `advanced if advanced != card else None`
     without calling `card_status_for`.
   → verify by new tests (they need step 4's stop to set the state; until
   then set it with `cards.update`): after a stop of the running plan stage of
   a `run`, `complete(client, "pfactory", ...)` leaves code `queued`, sends
   nothing to `CODE_DOOR`, and the card is not `done`; a late
   `complete(client, "aifactory", ...)` leaves a `stopped` code entry
   `stopped`; a `stopping` entry becomes `stopped` on a terminal event; plan,
   code and run answer 409 `stage_stopping` while `stopping`.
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
     expected_revision, *, settings=None, transport=None) -> dict` returning
     `{"outcome", "reason", "revision", "relay"}` (`relay` is the
     `execute_action` result or `None`, for the audit entry). The reservation
     is a `mutate` closure passed to `store.update_stage_runs` that applies
     the reserve table to the row's current entry and records its verdict in a
     local. The relay builds
     `PreparedAction(kind="stop_stage", correlation_key=card.correlation_key or card.card_key, target_service=<entry service>, method="POST", endpoint=STOP_TASK_ENDPOINT.format(task_id=quote(upstream_id, safe=":")), rationale=...)`
     and calls `execute_action`. The final `stopped` write goes through
     `_write_runs` (the stop guard lets a `stopped` update through) inside a
     `mutate` that first re-checks `run_id` and `status == STOPPING`.
   → verify by new tests: stop of a dispatched code run → outcome `stopped`,
   `upstream.paths` contains `/api/tasks/task-7/stop` exactly once, entry
   `stopped`, card `blocked`; wrong `run_id`, stale `expected_revision` →
   `refused` with the right reason, `upstream.paths` unchanged and
   `cards.get(...)` equal to before; a queued run → `stopped`, no stop path
   called; `upstream.fail_at("/api/tasks/task-7/stop")` → `stop_accepted`
   `upstream_unconfirmed`, entry `stopping`, then with the override removed a
   second stop with the new revision → `stopped`; an override of
   `(404, {"detail": "Task is not running"})` → `stopped`
   `upstream_not_running`; a dispatched plan run → `stop_accepted`
   `upstream_stop_unsupported`, no request; `find_run` returns the stopped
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
     `InvestigationCardError`), then the repository check:
     `card.repository_id`, or `store.default_repository()`'s repository id
     when the card has none (:1627-1638; read `ResolvedRepository` for the
     attribute name). A mismatch is `run_not_found` (stop: a refused answer;
     read: `StageRefusedError`). `stop_card_stage` builds the answer from
     `card_intake.stop_stage` and, when the outcome is not `refused`, calls
     `ctx.audit.record(actor=ctx.actor, kind="stop_card_stage",
     correlation_key=card.correlation_key or card_key, target_service=<entry
     service>, endpoint=f"{ctx.endpoint}/{card_key}", status_code=<relay
     status_code or 0>, ok=<relay is None or relay["ok"]>)`.
   - `routes_cards.py`, after `run_card` (:375-384): the two routes of the
     table. The stop body is a small pydantic model with `repository_id: int`,
     `stage: str`, `run_id: str`, `expected_revision: int`. Reuse
     `StageActionDeps` for the stop; the read needs only the store and
     `require_scope("read")` (copy the dependencies of `get_card` :212-221).
     Map errors as `_stage_action` does (:70-87); unknown stage is 422.
   - `mcp.py`: tool schemas after `cfactory_run_card` (:423-440), both
     requiring every argument (`repository_id` uses `_REPOSITORY_ID_PROP`,
     `expected_revision` is an integer ≥ 1); `TOOL_SCOPES` (:1141-1145):
     stop `WRITE`, read `READ`; handlers in `_TOOL_HANDLERS` (:1671-1674),
     using `_repository_id(args)` (:1446) for the id.
   - `tests/test_board_parity.py` :95-98: two `BoardOperation` lines.
     `tests/test_mcp.py` :114-123 and `tests/test_mcp_board_tools.py` :61-65:
     add the tool names where those lists enumerate tools (the stop to the
     write-scope list with valid arguments).
   → verify by new tests: the stop and the read over MCP give the same
   payload as over REST; a wrong `repository_id` is `run_not_found` on both;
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

## Deviations

None yet.

## Evidence

## Review triage
