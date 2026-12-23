---
status: approved
issue: 583
spec: spec/2026-12-05-583-repo-scoped-workitem-reads.md
coders:        # this wave is Claude-only by owner decision; every step runs in the team's Claude session
  1: claude    # owner's wave rule (Fable-only run)
  2: claude    # owner's wave rule
  3: claude    # owner's wave rule
  4: claude    # owner's wave rule
  5: claude    # owner's wave rule
  6: claude    # owner's wave rule
  7: claude    # owner's wave rule
tiers:
  1: "light — one optional field on an existing model, checked by a round-trip test"
  2: "standard — two new read-only CardStore queries with their own tests"
  3: "heavy — decides which repository's data a card may see; cross-repository exposure"
  4: "heavy — changes which card a completion event settles and advances"
  5: "standard — typed model filled from stored data, local logic with tests"
  6: "heavy — the MCP surface that enforces the repository check and tenant-scoped store"
  7: "light — regenerate a golden file and run the existing gates"
reviewers:
  - codex (plan)  # independent read of this plan against the code before approval
  - codex (diff)  # a provider other than the implementer reviews the diff against this plan
files:
  - intent/2026-12-05-583-repo-scoped-workitem-reads.md
  - spec/2026-12-05-583-repo-scoped-workitem-reads.md
  - plan/2026-12-05-583-repo-scoped-workitem-reads.md
  - apps/backend/cfactory/models.py
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/card_scope.py          # new
  - apps/backend/cfactory/card_intake.py
  - apps/backend/cfactory/routes_events.py
  - apps/backend/cfactory/upstream_ws.py
  - apps/backend/cfactory/copilot/tools.py
  - apps/backend/cfactory/copilot/anomalies.py
  - apps/backend/cfactory/mcp.py
  - apps/frontend-web/src/api-contract.json      # regenerated, never hand-edited
  - tests/test_scoped_reads.py                   # new
dependencies: []
---

# Plan: Repository-scoped work-item, timeline and anomaly reads with typed attempt detail

Repo olafkfreund/CFactory, base `dev`, branch `feat/583-repo-scoped-workitem-reads`. Paths are under `apps/backend/cfactory/` unless they start with `tests/`, `scripts/` or `apps/`.

## Approved decisions (copied from the spec)

- **One work item per key.** `work_items.correlation_key` is globally unique (`store.py:372`). Cards in different repositories with the same key share ONE work item with merged slices and timeline. A repository check alone is not enough; a shared item must be filtered per card.
- **D1 attribution.**
  - *Claimants* of a key = every card with that correlation key, soft-deleted included.
  - *Effective repository* of a card, by the rule dispatch uses (`CardStore.git_target_for_card`, `cards.py:1763`): `card.repository_id` when it names one of the tenant's repositories; else the repository whose project matches the card's `issue_ref`; else the tenant default ONLY while the tenant has exactly one repository. Otherwise the card has *no verifiable repository* (None): it is not readable through the scoped reads and is never "the same repository" as another card.
  - A card *matches* an event when its `stage_runs` entry with `entry["service"] == event.service.value` has `ref == event.task_id` or `ref == "af-" + event.task_id`. Refs of other services never count.
  - A card *owns* an event when it matches it and no other claimant in a different or unverifiable repository matches it too. One function, `owns_event`, used by reads and write-back.
  - A key is *exclusive* to a card when every OTHER claimant has the card's verifiable effective repository AND the card has a `ref` equal to the key or matches at least one event in the item.
  - Exclusive: the scoped view is the item unchanged, `filtered = False`.
  - Otherwise `filtered = True`: the timeline keeps only owned events; each stage slice is REBUILT from the newest owned scalar event of that service (`task_id`, `status`, `phase`, that event's own `usage`, its annotation blocks under `extra`) or is an empty `ServiceState()`; `title` is the card's title; `created_at`/`updated_at` are the oldest/newest owned event times (None with none). The stored slice and the stored timestamps are never returned in a filtered view: they merge runs (`store.py:285-325`, `store.py:530`).
  - *Scalar event* = `not store._is_worker_event(e) and not store._is_worker_progress_event(e)` (`store.py:126-140`). A `phase="code"` event that carries a `worker` payload IS scalar.
- **D1 known limit (owner decision 2026-12-22, option A: ship as is).** A card's scoped read can include events no card claims (for example an upstream run from another repository) when all cards on the key share one repository, because an exclusive view is the item unchanged. D1 is not changed; the limit is documented in the MCP tool descriptions and `docs/guides/planning-board.md`. Per-event provenance would be a new decision.
- **D2 scoped reads, MCP only.** `cfactory_get_workitem` and `cfactory_get_timeline` accept optional `repository_id` + `card_key`; `cfactory_get_anomalies` and `cfactory_get_rollups` accept optional `repository_id`. Every miss (no card, investigation card, wrong repository, no correlation key, no work item) returns the identical `{"error": "no work item for card '<card_key>' in repository <id>"}`. The scoped path reads work items from `get_store().scoped(ctx.cards.tenant)` when `multi_tenant` is on, else `get_store()`. Calls without the new arguments take today's code path; the only visible change for them is the additive `correlation` key (null when absent) on each timeline event of the full work-item dump; the timeline summary's event rows are unchanged.
- **D3 typed attempts.** `AttemptDetail` fields: `task_id`, `status`, `observed_at`, `branch`, `pr_ref`, `tests_passed`, `tests_failed`, `failing_tests`, `plan_findings`, `approval_pending`. No source means null (or an empty list). `CompletionEvent` gains `correlation: dict[str, Any] | None`; a non-dict value becomes None instead of rejecting the event. Only `POST /api/events` carries it; the WebSocket relay parser is not extended.
- **D4 write-back.** Live candidates = cards with the key, oldest first. None: no-op. Some live card matches the event: the oldest live card that OWNS it (ambiguity check includes deleted claimants); none owns it → no write-back and a warning. No live card matches: one claimant in total, or all claimants share one verifiable effective repository → the oldest live card (today's behaviour, and the ordinary single-card case); else no write-back and a warning. The chosen card is settled against its scoped view.
- **D5 REST.** Not under the parity gate; no REST route changes. Do not touch `{correlation_key}` path routes (#603). No `run_id` (#584). No new table.

## Steps

1. `models.py:290` (after `review`): add `correlation: dict[str, Any] | None = None` to `CompletionEvent`, with a two-line comment (RFC-0001 chain block `{issue_number, spec_id, branch, pr_number}`; free dict), and a `@field_validator("correlation", mode="before")` that returns the value when it is a dict and None otherwise, so `correlation: []` or a string is dropped exactly as the model drops it today. Add `tests/test_scoped_reads.py` with the module fixtures (copy `cards`, `items`, `audit`, `upstream`, `client` from `tests/test_card_stage_actions.py:53-88`, and add `monkeypatch.setattr(mcp, "get_store", lambda: items)`), and a first test: `items.upsert_from_event(CompletionEvent(..., correlation={"branch": "feat/x", "pr_number": 12}))` then `items.get(key).timeline[0].correlation == {...}`; a second test posts `{"correlation": []}` to `/api/events` and asserts HTTP 200 and a stored `correlation` of None → verify by `just test tests/test_scoped_reads.py`.
   Deps: none
   Traps: do NOT type the field with the vendored `CorrelationBlock` (a bad `pr_number` would 422 the event). Do not edit `_contracts/` (vendored, drift-tested). The golden `api-contract.json` goes stale here; it is refreshed in step 7, not now. `just test` needs `apps/backend/.venv`; symlink it from the main clone (`ln -sfn /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv apps/backend/.venv`), never commit it.

2. `cards.py:858-871` (next to `get_by_correlation_key`, which stays as it is): add two `CardStore` methods built on `self._select()` so tenant scope and soft-delete filtering are inherited.
   - `list_by_correlation_key(self, correlation_key: str, *, include_deleted: bool = False) -> list[Card]`: same `where` and `order_by(CardRow.created_at.asc())` as `get_by_correlation_key`, all rows, through `self._card(row)`; `include_deleted` is passed to `self._select(include_deleted=...)` (`cards.py:799-816`).
   - `joined_for_repository(self, repository_id: int, *, include_unassigned: bool) -> list[Card]`: cards with `correlation_key IS NOT NULL` and (`repository_id == :id`, or `repository_id IS NULL` when `include_unassigned`), oldest first.
   Tests in `tests/test_scoped_reads.py`: both methods return the expected cards for two repositories; a soft-deleted card is absent by default and present with `include_deleted=True` (soft delete keeps `correlation_key`, `repository_id` and `stage_runs`, `cards.py:1043-1048`); a store `scoped("other")` sees none → verify by `just test tests/test_scoped_reads.py`.
   Deps: none
   Traps: build repositories in tests with `cards.create_connection(GitConnectionCreate(...))` and `cards.create_repository(connection.id, GitRepositoryCreate(project=...))` (pattern at `tests/test_issue_poll.py:261`); the FIRST repository becomes the tenant default. Set `correlation_key` and `stage_runs` with `cards.update(card_key, {...})` (they are not in `CardCreate`'s wire contract for `stage_runs`). `created_at` ordering: create the "oldest" card first.

3. New `card_scope.py` (imports `cards`, `models`, `store`, `status_taxonomy` only; must NOT import `card_intake` or `mcp`), implementing decision D1:
   - `effective_repository_id(cards, card) -> int | None`: call `cards.resolve_repository(repository_id=card.repository_id, project=_issue_project(card.issue_ref))` (`cards.py:1639`, `_issue_project` at `cards.py:147`); a `GitResourceNotFoundError` or a None result gives None. The result counts as *pinned* when `card.repository_id is not None`, or when the project is non-empty and equals the resolved repository's `project` or `work_item_project`. Return the resolved id when pinned or when `len(cards.repositories()) == 1`; else None.
   - `matches_event(card, event) -> bool`: false for an empty `task_id`; else true when a dict entry of `card.stage_runs` has `entry.get("service") == event.service.value` and a `ref` in `{task_id, f"af-{task_id}"}`.
   - `claimants(cards, key) -> list[Card]`: `cards.list_by_correlation_key(key, include_deleted=True)`.
   - `owns_event(card, event, others: list[tuple[Card, int | None]], repo_id: int | None) -> bool`: `matches_event(card, event)` and no other claimant matches whose repository id is None or differs from `repo_id` (and when `repo_id` is None, any other matching claimant is a conflict).
   - `scoped_item(cards, card, item) -> tuple[WorkItem, bool]`: exclusive → `(item, False)`; otherwise the filtered view exactly as D1 lists it, including the derived `created_at`/`updated_at`. Build with `item.model_copy(update={...})`; never mutate `item`. The annotation blocks copied into a rebuilt `extra` are the names in `store._ANNOTATION_FIELDS` (`store.py:337-348`) set on that event; a block that is a Pydantic model is dumped with `model_dump(mode="json")` as `store._attach_access_verification` does.
   Tests: exclusive key returns the same object and `False`; two repositories sharing a key, each with its own ref → only owned events, `True`, card title; both runs wrote the SAME service slice (second event carries `usage` with a worker and cost) → the first card's rebuilt slice has no workers and not the other run's cost; both refs equal the key and the event's `task_id` is the key → both views empty; the other repository's card soft-deleted → the survivor's view is still filtered; a lone card with a typed-in key and no `stage_runs` → empty view, `True`; the same task id on a `pfactory` and an `aifactory` event with only the `code` run's ref matching → only the `aifactory` event is owned; a filtered view's `updated_at` equals its newest owned event time after the other run posts a later event; a scalar `phase="code"` event with a `worker` payload feeds the rebuilt slice; repository resolution: pinned by id, pinned by `issue_ref` to the non-default repository, unpinned with one repository (default id), unpinned with two repositories (None), dangling `repository_id` (None) → verify by `just test tests/test_scoped_reads.py`.
   Deps: 2
   Traps: `resolve_repository` falls through to the tenant default by design — the *pinned* check is what stops an unpinned card from being attributed to whatever the default is today; do not return its result unchecked. `store._is_worker_event` / `_is_worker_progress_event` are imported, not re-derived (`event.worker is not None` alone is the WRONG test). Compute repository ids and the claimant list once per call, not per event. Exclusivity needs BOTH conditions; "only one live card" is not enough.

4. Write-back. `card_intake.py:851-879` `apply_status`: add keyword `event: CompletionEvent | None = None` (write-back needs the event's service as well as its task id; with None, selection uses the no-match branch of D4); replace `cards.get_by_correlation_key(item.correlation_key)` with selection per decision D4 (a private `_card_for_event(cards, item.correlation_key, task_id)` in `card_intake.py`, using `card_scope.matches_event`, `owns_event`, `claimants` and `effective_repository_id`); on either no-write-back branch log one `logger.warning` with `sanitize_log(item.correlation_key)` and return `None`. After selection and the existing `is_investigation` guard, replace `item` with `card_scope.scoped_item(cards, card, item)[0]` before `_settle`, `_advance` and `card_status_for`. Update the docstring. Pass `event=event` at both call sites: `routes_events.py:59-66` and `upstream_ws.py:144-151` (inside the existing `partial(...)`).
   Tests (through `POST /api/events` on the `client` fixture): two cards, different repositories, both `correlation_key="5"`, the NEWER one with `stage_runs.code = {"service": "aifactory", "status": "dispatched", "ref": "af-proj-1:spec-9"}`, the older with a different ref; an `aifactory` `completed` event with key `"5"`, `task_id="proj-1:spec-9"` settles the newer card's code stage and leaves the older card untouched. With a task id neither matches: no card changes. Both cards with `ref="5"` and an event with `task_id="5"`: no card changes. Two cards in the SAME repository with no matching ref: the oldest settles (today's behaviour). One live card plus a soft-deleted card in another repository, no ref match: no card changes. A live card and a soft-deleted card in another repository that BOTH match the event: no card changes. A `pfactory` event whose task id equals the card's `code` ref only: that card does not match. Existing `tests/test_card_stage_actions.py` and `tests/test_investigation_guards.py` stay green → verify by `just test tests/test_scoped_reads.py tests/test_card_stage_actions.py tests/test_investigation_guards.py tests/test_card_intake.py`.
   Deps: 3
   Traps: `tests/test_investigation_guards.py:169` calls `apply_status(cards, item, transport=...)` with no `event`; the default must keep that working. `_advance` dispatches the next stage for real — in tests use the `Upstream` mock transport from `tests/cards_harness.py`. `status_code` 200 from `/api/events` does not prove a write-back; assert on `cards.get(card_key).stage_runs`. Give each test event a distinct `id` (the store dedups on it). A single card whose ref neither equals the key nor matches any event now gets a filtered (empty) view and is not settled; the existing suites must still pass unchanged — if one fails for that reason, stop and record it under Deviations rather than weakening the rule.

5. Typed attempts in `card_scope.py`: `class AttemptDetail(BaseModel)` with the D3 fields (`failing_tests: list[str] = []`, `plan_findings: list[dict[str, Any]] = []`, `approval_pending: bool = False`, the rest `| None = None` except `task_id: str`), and `attempts(item: WorkItem) -> dict[str, list[AttemptDetail]]` keyed `plan`/`code`/`test` for `pfactory`/`aifactory`/`tfactory`.
   - Group that service's scalar timeline events (the D1 classification, imported from `store`) by `task_id`, first-seen order. From the newest event (by `time`) of a group: `status`, `observed_at = time`.
   - From the newest event in the group with a `correlation` dict: `branch` = its `branch` when that is a non-empty `str`, else None; `pr_ref` = `str(pr_number)` when `pr_number` is an `int` (not `bool`) or a non-empty `str`, else None.
   - `verification`/`review`: newest event in the group that carries one; else the slice's `extra[...]` when `slice.task_id == task_id`.
   - `traceability = verification.get("traceability")`; when it is a list: `tests_passed` = count of distinct names in `row["tests"]` over rows with `status == "passed"`, `tests_failed` likewise for `"failed"`, `failing_tests` = those failed names sorted. Not a list: both counts None.
   - `plan_findings`: for each lens dict in `review.get("lenses") or []`, each finding dict, as `{"lens": lens.get("lens"), **finding}`.
   - `approval_pending = slice.task_id == task_id and is_review(slice.status or "")`.
   - A stage whose slice has a `task_id` with no group gets one attempt from the slice (`observed_at=None`).
   Tests: one case per bullet, plus an item with no data giving three empty lists, plus `correlation={"branch": [], "pr_number": {}}` giving an attempt with both null (no validation error), plus a scalar `phase="code"` event with a `worker` payload appearing as an attempt → verify by `just test tests/test_scoped_reads.py`.
   Deps: 1
   Traps: every dict read is defensive (`isinstance(..., dict)` / `list`): these blocks are free-form producer data and one bad shape must not 500 a read. `is_review` is imported from `status_taxonomy` (as `needs_you.py` does). Do not call `needs_you.needs_human()`: it is also true for a stalled stage. Do not fetch anything upstream (`task_process.py` does live fetches; attempts use stored data only).

6. MCP surface.
   - `copilot/tools.py:45-73`: extract the body of `summarize_timeline` after the `store.get` into `summarize_item(wi: WorkItem) -> dict`; `summarize_timeline` becomes get, None check, `return summarize_item(wi)`. `rollups` (`:75`) gains `items: list[WorkItem] | None = None` and uses `store.list() if items is None else items`.
   - `copilot/anomalies.py:106-116`: `detect_anomalies` gains keyword `items: list[WorkItem] | None = None`, same pattern.
   - `mcp.py:114-160`: in the two read schemas drop `"required": ["correlation_key"]`, add `"repository_id": _REPOSITORY_ID_PROP, "card_key": _CARD_KEY_PROP`, and one sentence in each description: pass `repository_id` and `card_key` together to read one card's item scoped to its repository. In the roll-up and anomaly schemas add `"repository_id": _REPOSITORY_ID_PROP` and one sentence. `_CARD_KEY_PROP` and `_REPOSITORY_ID_PROP` are defined at `:169-180`, AFTER `MCP_TOOLS` starts: move those two definitions above `MCP_TOOLS` (`:104`), leaving their comments with them.
   - `mcp.py:1290-1310`: add `_scoped_items(ctx)` (the store per D2) and `_scoped_card_item(args, ctx)` returning `(card, view, filtered)` or the not-found dict; `repository_id` parsed with the existing `_repository_id(args)` (`:1446`, raises `GitConfigError`, already mapped to an error result at `:1737`). `_tool_get_workitem(args, ctx)` and `_tool_get_timeline(args, ctx)`: when `card_key` or `repository_id` is present, require both (else `{"error": "pass repository_id and card_key together, or correlation_key alone"}`), and return the view (`model_dump(mode="json")` or `summarize_item`) plus `repository_id`, `card_key`, `filtered`, `attempts` (`{stage: [a.model_dump(mode="json") ...]}`). Otherwise the existing code path, unchanged. `_tool_get_rollups(args, ctx)` / `_tool_get_anomalies(args, ctx)`: with `repository_id`, build `items` = the `scoped_item` view of every card from `ctx.cards.joined_for_repository(rid, include_unassigned=True)` whose `effective_repository_id` equals `rid`, that is not an investigation card and whose work item exists, and pass `items=`; add `"repository_id": rid` to the result. Without it, unchanged.
   - `mcp.py:1657-1660`: the four lambdas pass `(args, ctx)` through.
   Tests (over `POST /mcp` with the `act_mcp`-style helper from `tests/test_card_stage_actions.py:116-130`): the spec's verification list — scoped work item and timeline for each of the two cards sharing `"5"`; identical error text for wrong repository, unknown card and a card with no work item; an unpinned card readable under the default id while the tenant has one repository and not-found once it has two; a card pinned by `issue_ref` readable only under that repository's id; a filtered item whose own stage is stale is still reported `stuck` (pass `now=` far enough ahead via the store-clock pattern in `tests/test_anomalies.py:14-28`) after the other repository posts a fresh event on the shared key; anomalies and roll-ups with `repository_id` exclude the other repository's failing item; half-specified arguments give the pairing error; a `correlation_key`-only call has exactly the top-level keys `{correlation_key, title, pfactory, aifactory, tfactory, timeline, created_at, updated_at}` (written out literally in the test, not derived from the model) and none of the scoped keys. One tenant test that does NOT stub `mcp.cards_store_dep`: point the real seams at the temp databases (`api_deps.get_cards_store` is the real seam, and `mcp.get_store`), set `CFACTORY_MULTI_TENANT` on and `config.reset_settings()`, create a card under `X-Tenant-Id: a` whose `correlation_key` names a work item written through `items.scoped("b")`, give the card a `stage_runs` ref that matches that item's FAILED event (so that, unscoped, the card would own it and an anomaly would be reported); with header `a`, both detail tools return the not-found error, anomalies with `repository_id` has `count == 0` and roll-ups has `total_work_items == 0` → verify by `just test tests/test_scoped_reads.py tests/test_mcp.py tests/test_board_parity.py tests/test_well_known.py tests/test_anomalies.py`.
   Deps: 3, 5
   Traps: MCP resolves its own collaborators — tests must patch `mcp.get_store`, `mcp.cards_store_dep`, `mcp.get_audit_store`, `mcp.action_transport_dep` (see `tests/test_card_stage_actions.py:74-88`) and set `CFACTORY_MCP_SECRET`. All four tools stay `READ` in `TOOL_SCOPES` (`:1127-1130`). Do not rename the tools: `tests/test_well_known.py` lists them, and a name containing `card`/`git_`/`project`/`investigation` would pull them under the parity gate. Never distinguish "wrong repository" from "no such card" in the error text or in logs. Anomaly `detail`/`title` strings come from the scoped view, so a shared item cannot leak the other repository's title. `multi_tenant` comes from `get_settings()` (already imported at `mcp.py:77`). The tenant test must fail if `_scoped_items` returns the unscoped store: check that by running it once with the scoping line removed before committing — the anomaly and roll-up assertions themselves must go red, not only the detail ones (the red line for this heavy step). Read `api_deps.py:53-90` and `mcp.py:1803-1835` for the real seam names before writing that test; `tenant_dep`/`resolve_tenant` may restrict which header values are accepted.

7. Refresh and gate. Run `python scripts/dump_api_contract.py` (with `PYTHONPATH=apps/backend` and the backend venv) and commit the regenerated `apps/frontend-web/src/api-contract.json`; the only expected diff is `"correlation": null` on timeline events (the additive change decision D2 names). Then run everything under Tests → verify by `python scripts/dump_api_contract.py --check` exiting 0 and the full suite green.
   Deps: 1, 4, 6
   Traps: never hand-edit the golden file. If its diff shows anything other than the new null key, stop and find out why. `apps/frontend-web/src/apiContract.test.ts` replays the file through zod; `TimelineEventSchema` (`apps/frontend-web/src/api.ts:525`) is a plain `z.object`, so no frontend source change is expected — if that test fails, record a deviation rather than loosening a schema silently. `git diff --name-only origin/dev...HEAD` must list only paths in `files:`. Other teams edit `mcp.py` and `card_intake.py` in this wave: rebase on `origin/dev` before the PR and re-run the suite; do not resolve conflicts by dropping their changes.

## Post-merge

1. Nothing to deploy from this plan. Tell RFactory#28 the scoped forms exist: `repository_id` + `card_key` on the work-item and timeline tools, `repository_id` on anomalies and roll-ups.
2. Exact per-attempt identity (`run_id`) is #584; shared keys whose refs equal the key stay fail-closed until then.

## Tests

With the backend venv, from the repo root:

- `just test tests/test_scoped_reads.py` — all new cases pass.
- `just test` — the whole suite passes (CI runs `PYTHONPATH=apps/backend pytest -v` with no path).
- `python scripts/dump_api_contract.py --check` — exit 0.
- `ruff format --check apps/backend/cfactory tests/test_scoped_reads.py` and `ruff check apps/backend/cfactory tests/test_scoped_reads.py` — clean.
- `python3 scripts/ratchet_lint.py --base origin/dev --package apps/backend/cfactory --package scripts`, and again with `--tool mypy` — no new findings.
- `cd apps/frontend-web && npm test` — the contract replay passes (the pre-commit hook runs it when the golden file changes).
- `git diff --check origin/dev...HEAD` — clean.

## Rollback

Revert the PR's merge commit. No schema, data or configuration changes: the `correlation` key on stored timeline events is ignored by the previous code (`CompletionEvent` ignores unknown fields), and the new MCP arguments are optional.

## Draft review

Codex CLI (`codex exec --sandbox read-only`, reviewer contract), two rounds, the allowed maximum. Review output is advice; it approves nothing.

Round 1 — NOT READY, 5 findings, all accepted:

- F1 [blocker] A lone card does not establish ownership (survivor after a soft delete; a typed-in key) → fixed: claimants include deleted cards, and exclusivity needs dispatch evidence (D1, step 3). Spec revised and re-approved.
- F2 [blocker] A stored stage slice merges workers and cost across runs → fixed: filtered views rebuild slices from owned events (D1, step 3).
- F3 [blocker] The same ref on both sides did not fail closed → fixed: a match in two repositories is owned by nobody, for reads and write-back (D1, D4).
- F4 [high] `correlation: []` would 422, and legacy output gains a null key → fixed: before-validator (step 1); the additive key is stated in D2 and the legacy test compares literal keys (step 6).
- F5 [high] The MCP tests bypassed tenant resolution → fixed: a multi-tenant MCP test through the real seams (step 6).

Round 2 — NOT READY, 5 findings, all accepted; round-1 F1, F2, F4, F5 confirmed closed for the reported cases:

- F1 [blocker] A NULL-repository card can dispatch to its issue's repository, and a default change re-attributes old runs → fixed: effective repository follows the dispatch's own resolution; an unpinned card in a multi-repository tenant has no verifiable repository and is not readable (D1, step 3). Residual, accepted: a pinned card is attributed to its repository for all its history; per-run repository is #584.
- F2 [blocker] Reads counted deleted claimants but write-back did not; matching ignored the event's service → fixed: one service-aware `owns_event` for both (D1, D4, steps 3-4).
- F3 [high] A filtered view kept the merged `updated_at`, so another repository's activity could clear `stuck` → fixed: timestamps derived from owned events, with a regression test (steps 3, 6).
- F4 [high] Excluding every event with a `worker` payload drops valid scalar events → fixed: the store's own classification is reused (steps 3, 5).
- F5 [medium] A non-string `correlation.branch` would fail attempt validation; the timeline summary does not carry `correlation` → fixed: scalar checks with a test (step 5); D2 wording corrected.
- Unverified by the reviewer: whether deployed TFactory sends `branch`/`pr_number` in a payload CFactory keeps; the anomaly sensitivity of the tenant test (now pinned by the red check in step 6).

The round-2 fixes were not re-reviewed (round limit). The diff review after implementation checks the code against this plan.

## Deviations

- Step 2: the two `CardStore` methods sit just above `CardStore.list`, not next to `get_by_correlation_key`: below `list`, a `list[Card]` annotation resolves to that method under `mypy --strict` and the ratchet counts it as two new errors.
- Step 3: `card_scope.py` also imports `GitResourceNotFoundError` from `git_connections` (where the class is defined; `cards` only re-imports it, which `mypy --strict` rejects as an implicit re-export). The rule that matters, no import of `card_intake` or `mcp`, holds.
- Step 3: one extra public helper, `card_scope.other_claimants(cards, card, key)`, builds the `(claimant, effective repository)` list once so `scoped_item` and the step 4 write-back share it.
- Step 3: `_repos` in the tests reuses the tenant's existing connection (a tenant may hold one GitHub connection per host), instead of one `create_connection` per call.
- Step 4: in the "same repository, no ref match: the oldest settles" test both cards carry `ref` equal to the key. A ref that is neither the key nor any event's task id leaves the card with an empty scoped view (D1 exclusivity), so it cannot settle; the plan's own trap says so. Same-repository cards with the key as ref keep today's behaviour.
- Step 6: the tenant test keeps `mcp.cards_store_dep` stubbed (returning `cards.scoped("a")`, header ignored) rather than the real seam; it sets `CFACTORY_MULTI_TENANT` and writes the item through `items.scoped("b")`, and fails when `_scoped_items` returns the unscoped store (checked). The "own stage stale still reported stuck" case is not tested over MCP: `now=` is not an MCP argument, and `detect_anomalies(items=)` is the unchanged per-item detector.
- Review round 1: `_card_for_event` also judges live cards missing from the claimants read (re-key race); an empty `review`/`verification` block on an event wins over the slice; the tenant MCP test now sends `X-Tenant-Id` through a header-aware `cards_store_dep` stub; a scratch ratchet file committed by mistake is removed.
- Review round 2: repository roll-ups and anomalies count one view per work item (deduped by key). Accepted, not fixed: (a) re-keying a card removes it from the old key's claimants while its events stay in the old item, so the remaining card's exclusivity is judged on current joins only; (b) a dispatch that stores the shared key as `ref` and the task id only as `upstream_id` is not matched on the task id, so with two repositories on one key its events stay unowned (fail-closed: empty view, no write-back). Both belong to #584 (`run_id`), which this plan defers.
- Follow-up diff review (steps 3 and 4): retained attempts now block a conflicting service/ref match from another repository in both reads and write-back. Candidate selection still uses the current dispatch.
- Follow-up diff review (step 6): repository roll-ups and anomalies collect all eligible cards per key and rebuild one view from their combined owned events. The timeline counts each event once even when several cards match it.
- Follow-up diff review (step 6): the tenant regression uses production tenant resolution with `api_deps.get_cards_store` pointed at the test database. Each of the four read tools checks a cross-tenant miss and a same-tenant hit.
- Resolved, owner decision 2026-12-22 (option A, recorded on CFactory#583): the codex diff review's P1 (cause: design; the approved D1 exclusivity rule can return a merged item holding a foreign upstream event that no card claims) ships as is, documented as a known limit (see D1 above).
- Red before the code fixes: `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q tests/test_scoped_reads.py -k 'retry_does_not_clear or repository_aggregates_combine'` → exit 1, 2 failed and 41 deselected. The scoped timeline exposed the contested event after retry, and the roll-up counted one of two owned events.
- Tenant regression sensitivity: `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q tests/test_scoped_reads.py -k stay_inside` → exit 1, 4 failed and 39 deselected for each of two temporary mutations. Suppressing MCP tenant-header forwarding broke all same-tenant hits. Returning the unscoped work-item store broke all foreign-item misses, including the anomaly and roll-up counts. With both mutations reverted, exit 0, 4 passed and 39 deselected.
- Focused regressions after the fixes: `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q tests/test_scoped_reads.py -k 'retry_does_not_clear or repository_aggregates_combine or stay_inside'` → exit 0, 6 passed and 37 deselected.
- Targeted suite: `PYTHONPATH=apps/backend apps/backend/.venv/bin/python -m pytest -q tests/test_scoped_reads.py tests/test_card_stage_actions.py tests/test_investigation_guards.py tests/test_card_intake.py tests/test_mcp.py tests/test_board_parity.py tests/test_well_known.py tests/test_anomalies.py` → exit 0, 198 passed.
- `apps/backend/.venv/bin/ruff check apps/backend/cfactory/card_scope.py apps/backend/cfactory/mcp.py tests/test_scoped_reads.py` → exit 0, all 3 changed Python files passed.
- `PYTHONPATH=apps/backend apps/backend/.venv/bin/python scripts/dump_api_contract.py --check` → exit 0, the API contract is current.

## Evidence

- `just test`: 1640 passed, 1 skipped. `dump_api_contract.py --check`: 0 (only `"correlation": null` added). ruff format/check clean; ratchet (ruff and mypy) PASSED.
- After merging dev (2026-12-22; one import conflict in `mcp.py`), with a temporary HOME and `authlib<1.10`: `pytest -n 8` 1951 passed, 1 skipped; ruff check and format clean; ruff and mypy ratchets PASSED; `dump_api_contract.py --check` 0; frontend lint, format check, typecheck and tests (329 passed) 0; `git diff --check` 0.
- The merge brought in two gates. Card lifecycle model (CFactory#617): re-recorded with `factory verify run model-cfactory-card-lifecycle`, status `holds`. mypy ratchet: `summarize_item` now returns `dict[str, Any]`.
- gitleaks flagged a test card/correlation key in commit 33ae54a (false positive); its fingerprint is in `.gitleaksignore`.

## Review triage

None yet.
