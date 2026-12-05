---
status: approved
issue: 583
intent: intent/2026-12-05-583-repo-scoped-workitem-reads.md
---

# Spec: Repository-scoped work-item, timeline and anomaly reads with typed attempt detail

All paths are under `apps/backend/cfactory/` unless noted.

## Design

### The fact that shapes the design

`work_items.correlation_key` is globally unique (`store.py:372`). Two cards in different repositories that carry key `"5"` do not have two work items: they share one, with merged stage slices and one merged timeline. Checking `card.repository_id` and then returning the item by key would still return the other repository's stages. So a scoped read needs two things: an identity check on the card, and a per-card view of a shared item.

### D1. One attribution rule, used by reads and by write-back

New module `card_scope.py`. Terms:

- *Claimants* of a key: every card with that correlation key, soft-deleted ones included (a deleted card's runs are still in the work item).
- *Effective repository* of a card: `card.repository_id`, or the tenant default's id when it is NULL (`CardStore.default_repository()`, `cards.py:1627`).
- A card *matches* a task id when one of its `stage_runs` entries has a `ref` equal to the task id or to `af-<task_id>` (the two forms `card_intake._upstream_key` writes, `card_intake.py:508-540`).
- A key is *exclusive* to a card when every claimant has the card's effective repository AND the card has a `ref` equal to the key or matching at least one event in the item. A card that never dispatched under the key (for example one whose `correlation_key` was typed in) is not exclusive.

A card *owns* a task id when it matches it and no claimant in a different effective repository matches it too. A match on both sides is ambiguous and nobody owns it.

`scoped_item(cards, card, item) -> tuple[WorkItem, bool]` returns the item as this card may see it and whether the view was filtered:

- Exclusive key: the item unchanged, `False`.
- Otherwise, `True`, and:
  - the timeline keeps only events whose `task_id` the card owns;
  - each stage slice is REBUILT from the newest owned non-worker event of that service (`task_id`, `status`, `phase`, that event's own `usage`, and its annotation blocks under `extra`), or is an empty `ServiceState` when there is none. The stored slice is never returned in a filtered view, because it merges workers, cost and roll-ups across runs (`store.py:285-325`);
  - `title` is the card's title.

### D2. Scoped reads (MCP)

`cfactory_get_workitem` and `cfactory_get_timeline` gain optional `repository_id` and `card_key` (the existing `_REPOSITORY_ID_PROP` and `_CARD_KEY_PROP`). `correlation_key` is no longer `required` in the schema; the handler requires either `correlation_key`, or both `repository_id` and `card_key`. When both forms are sent, the scoped form wins.

Scoped path:

1. `card = ctx.cards.get(card_key)` (tenant-scoped store).
2. Not found when: no card, the card is an investigation, `effective_repository_id != repository_id`, the card has no `correlation_key`, or no work item exists. All give the same answer: `{"error": "no work item for card '<card_key>' in repository <id>"}`.
3. The work item is read from the store scoped as REST does it (`api_deps.store_dep`): `get_store().scoped(ctx.cards.tenant)` when `multi_tenant` is on, else `get_store()`.
4. The answer is the `scoped_item` view, plus `repository_id`, `card_key`, `filtered` (bool: the view left data out or rebuilt slices) and `attempts`.

The work-item answer is `WorkItem.model_dump(mode="json")` plus those four keys. The timeline answer is today's summary shape plus the same four keys. `summarize_timeline` is split so the summary can be built from an item (`summarize_item(wi)`), with the store-and-key form calling it.

`cfactory_get_anomalies` and `cfactory_get_rollups` gain optional `repository_id`. With it, they run over the `scoped_item` views of that repository's cards that have a correlation key (one new `CardStore` query), instead of `store.list()`. `detect_anomalies` and `rollups` gain an optional `items` argument for this. An unknown repository id gives an empty result, the same as a repository with no cards.

Without the new arguments all four tools take today's code path, including the unscoped store. The one visible change is additive: every serialized timeline event gains a `correlation` key (null when the producer sent none), see D3.

### D3. Typed attempt detail

`card_scope.AttemptDetail` (Pydantic):

| Field | Type | Source |
| ----- | ---- | ------ |
| `task_id` | `str` | event `task_id` (or the slice's) |
| `status` | `str \| None` | latest event of the attempt (or the slice) |
| `observed_at` | `datetime \| None` | latest event `time`; null for a slice with no event |
| `branch` | `str \| None` | event `correlation.branch` |
| `pr_ref` | `str \| None` | event `correlation.pr_number`, as a string |
| `tests_passed` | `int \| None` | distinct test names in `verification.traceability[]` rows with `status == "passed"` |
| `tests_failed` | `int \| None` | the same for `status == "failed"` |
| `failing_tests` | `list[str]` | those failed names, sorted |
| `plan_findings` | `list[dict]` | `review.lenses[].findings[]`, flattened, each with its `lens` |
| `approval_pending` | `bool` | the attempt is the stage's current one (`slice.task_id == task_id`) and `is_review(slice.status)` |

`attempts` is `{"plan": [...], "code": [...], "test": [...]}`. Within a stage, an attempt is the group of non-worker timeline events with the same `task_id`, in first-seen order. `verification` and `review` come from the newest event in the group that carries one, else from the slice's `extra` when the group is the current attempt. A stage whose slice has a `task_id` with no timeline event (polled only) gets one attempt built from the slice, `observed_at` null. `tests_passed`/`tests_failed` are null when there is no `traceability` list.

To give `branch` and `pr_ref` a source, `models.CompletionEvent` gains `correlation: dict[str, Any] | None = None`. It is the RFC-0001 chain block TFactory already sends (`{issue_number, spec_id, branch, pr_number}`) and CFactory drops today. It is a free dict, like `verification` and `review`, and a `mode="before"` validator turns any non-dict value into None, so a malformed block is dropped as it is today and can never reject an event. It is stored on the timeline by the existing `model_dump`. Only the `POST /api/events` ingress carries it; the WebSocket relay parser (`upstream_ws.py:101-109`) builds its own event and is not extended here.

### D4. Stage write-back

`apply_status` (`card_intake.py:851`) gains `task_id: str | None = None`; both ingresses pass `event.task_id` (`routes_events.py:59-66`, `upstream_ws.py:144-151`). New `CardStore.list_by_correlation_key(key, include_deleted=False)` returns all matches, oldest first. Selection among the live candidates:

1. No live card: no-op.
2. Live cards that match `task_id`: if they span more than one effective repository, no write-back and one warning; otherwise the oldest of them.
3. No live card matches: if every claimant (deleted ones included) has one effective repository, the oldest live card (today's behaviour, which also covers the ordinary single-card case); otherwise no write-back and one warning.

The chosen card is then settled and mapped against its `scoped_item` view, so a stage slice written by another repository's run cannot settle this card's other stages. `get_by_correlation_key` stays for existing callers.

### D5. REST

The parity gate (`tests/test_board_parity.py`) covers tools whose names contain `card`, `git_`, `investigation` or `project` and routes under `/api/cards`, `/api/tenants`, `/api/investigations`. The four read tools are outside it. So this is MCP only; `/api/anomalies` and `/api/workitems` do not change.

## Alternatives rejected

- **Check the repository, then read by correlation key** (the scout's outline). Returns the other repository's stages when the key is shared, because there is one work item per key.
- **Composite `(repository, correlation_key)` work items.** The right long-term shape, but a migration and a change to every ingress. Out of scope; #584 (`run_id`) is the planned step towards exact attempts.
- **Attribute by repository slug on the event (`repo`).** CFactory drops that field today, so no stored event has it. Ref matching works on stored data.
- **Type `correlation` with the vendored `CorrelationBlock`.** A non-numeric `pr_number` would then 422 an event that is accepted today.
- **`needs_you.needs_human()` for `approval_pending`.** It is also true for a stalled stage, which is not an approval.
- **Add `repository_id` to the REST routes.** Not required by the parity gate; a wider surface for no caller.
- **Make the unscoped forms tenant- or repository-safe.** Changes behaviour for existing callers; separate issue.

## Risks

- **Shared key where the upstream answered with the shared key itself.** Then both cards' `ref` equals the key, no task id is owned, the scoped view is empty and write-back is skipped. This is fail-closed: less data, never another repository's. Exact attribution needs #584.
- **A filtered view is thinner than the stored item.** Rebuilt slices have no per-worker map, no provider or model roll-up and no progress series. Cost in a filtered view is the owned events' own usage only.
- **A card whose key was typed in and that never dispatched sees an empty item** through the scoped read, even when it is the only card. The unscoped read still shows it.
- **Same `task_id` re-run after a handback** is one attempt, not two. Also #584.
- **Write-back now skips a card that today is settled by luck.** Only when claimants span two repositories and the event's task cannot be pinned to one of them; the warning names the key.
- **`correlation` on the event** adds a null key to every serialized timeline event, in the unscoped reads and the REST work-item routes too. `apps/frontend-web/src/api-contract.json` must be regenerated; the cockpit's zod `TimelineEventSchema` is a plain `z.object`, which ignores unknown keys.
- **Tests counts are derived from traceability rows**, which map acceptance criteria to tests. A test that covers a passed and a failed criterion counts in both.
- No host, cluster or deployment risk: backend code only.

## Verification

New `tests/test_scoped_reads.py`, using the stores and MCP client pattern of `tests/test_card_stage_actions.py`:

- two cards in different repositories sharing correlation key `"5"`, each with its own `ref`: a scoped work-item and timeline read returns only its own events and rebuilt slices, with `filtered: true`; when both runs wrote the SAME service slice, the view carries neither the other run's workers nor its cost;
- both cards with `ref` equal to the key and an event whose `task_id` is the key: neither scoped read shows the event and neither card is settled;
- after the other repository's card is soft-deleted, the survivor's view is still filtered; a lone card with a typed-in key and no dispatch sees an empty item;
- with `multi_tenant` on, a card whose key names a work item stored under another tenant gets not-found from both detail tools and contributes nothing to anomalies or roll-ups;
- an event with `correlation: []` is accepted and stored with `correlation` null;
- wrong `repository_id`, unknown `card_key` and a card with no work item give the identical not-found error;
- a card with `repository_id` NULL is readable under the tenant default repository's id;
- anomalies and roll-ups with `repository_id` exclude the other repository's item;
- write-back settles the card whose `ref` matches the event's `task_id`, not the oldest; with no match across repositories nothing is settled; same-repository duplicates still settle the oldest;
- attempts: `branch`/`pr_ref` from `correlation`, counts and names from `traceability`, findings from `review`, `approval_pending` on a review status, nulls when there is no source;
- a `correlation_key`-only call returns today's keys plus the null `correlation` on each event, and none of the scoped keys.

Then the whole backend suite (`just test`), `tests/test_board_parity.py`, `tests/test_mcp.py`, `tests/test_well_known.py`, `python scripts/dump_api_contract.py --check` after regenerating, and the ruff and ratchet lint commands CI runs.
