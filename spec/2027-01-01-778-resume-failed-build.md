---
status: approved
issue: 778
intent: intent/2027-01-01-778-resume-failed-build.md
---

# Spec: resume the failed build

## Design

All sends go through `card_intake._send`, so the rule lives there, for the code
stage only.

**Which attempt is resumed.** The newest code attempt, in the entry or its
`history`, that has an `upstream_id` (AIFactory's `project:spec`). It is resumed
when all of these hold:

- it ended `failed` or `stopped`;
- same repository, and its project is still the card's AIFactory project;
- the person did not ask for another agent;
- the card was not planned again after it (`plan.dispatched_at` is not newer).

Otherwise the card is sent as today: `from-issue`, with the approved plan's
signed contract (`_with_contract`), which already refuses rather than build a
planned card from its text.

**Lookup, before the claim.** `GET /api/tasks/{task_id}` on AIFactory.
200 → resume. 404 → send again. Anything else → refuse, send nothing.

**Resume, after the claim.** One call:
`POST /api/tasks/{task_id}/recover` with
`{"targetStatus": "backlog", "autoRestart": true}` (`execution.py:1370` on dev).

| Answer | Card |
|---|---|
| `autoRestarted` true, or `newStatus` `queued` | code `dispatched` |
| 409 and `GET .../running` says running | code `dispatched` (follow that build) |
| other refusal, error, `autoRestartError`, not restarted | code `failed`, the reason shown |

The resumed record keeps `upstream_id`, `listed_id`, `ref` and `hands_over`,
gets a new `dispatched_at` and `resumed: true`. `resumed` is read like `reran` in
`_stale` and `_settle_by_run`: the old failure still on the work item does not
fail the new attempt; only a report made after the resume settles it.

**One build.** The existing claim (`_claim`, one locked row write) already lets
one send through: the second press is refused as "being sent" or "already
running". Behind it, AIFactory's recover answers 409 while the task runs, also
after a lost answer.

## Alternatives rejected

- `recover` then `start` (two calls): a failure between them leaves a reset task,
  and the claim gives time for one request. `autoRestart` does both in AIFactory.
- `start` only: refuses a task whose record still says running or done.
- A "Resume" button: Run already promises to resume.
- AIFactory finding the old task inside `from-issue`: card-only tasks have no
  issue number to match on, and it would change two repositories.

## Risks

- `autoRestart` does not pass the start route's `parallel`/`mode` parameters; the
  task's `task_metadata.json` keeps the execution profile. Not verified live.
- A card edited after the failure is resumed with the old text.
- A task built before its card was planned is caught by the plan-is-newer rule.
  A task that was sent without the contract for an older reason is resumed as it
  is; CFactory does not record whether a contract went with it.
- A recover slower than the 10 s request timeout shows as failed; the next press
  gets 409 and follows the running build.

## Verification

Tests with a mock AIFactory transport, in `tests/test_card_stage_resume.py`:

- O1: failed code, task exists → one `recover`, no `from-issue`; a later event
  settles the card; the old failure on the work item does not.
- O2: 404 → one `from-issue` carrying the contract.
- O3: 404 and no contract available → nothing sent.
- O4: two sends from the same card snapshot → one upstream write; 409 running →
  followed, not re-sent.
- O5: 500 and timeout on the lookup → nothing sent.
