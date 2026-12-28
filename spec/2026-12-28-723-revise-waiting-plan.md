---
status: approved
issue: 723
intent: intent/2026-12-28-723-revise-waiting-plan.md
---

# Spec: revise a plan that is waiting for approval

Two changes: a guard in PFactory (PFactory#1316, deployed first), then one read and
one write in CFactory. Facts below were read in code, not run.

## Design

### PFactory (PFactory#1316)

- The session answer (`_session_dict`) gains `plan_hash`: `plan.compute_hash()` of
  the current content, the same hash an approval stores.
- `PlanUpdateBody` of `POST /api/plan/sessions/{id}/process` gains three optional
  fields:
  - `text`: parsed with the intake parser (`ingest/channels.py`). It replaces
    `description`, `criteria` and `raw_text` together. The title, the channel, the
    trust mark and the repository stay. `text` together with `description` or
    `criteria` is a 422.
  - `expected_plan_hash` and `expected_status`. Given without an edit: 422.
- `update_plan` checks both right after it reads the session and before it writes.
  It already runs under `_one_action_at_a_time`, the lock approve uses. For another
  replica the existing conditional save refuses the write (#758, 409).
- A mismatch answers 409 with `{code: "plan_mismatch", message, status, plan_hash}`.
- Without the new fields `/process` behaves as today.

### CFactory: read

`GET /api/cards/{card_key}/plan` and MCP `cfactory_get_card_plan` (scope read, role
viewer), with `repository_id` and `run_id`. The answer:

- the attempt: `run_id`, `revision`, stage status;
- the plan: `status`, `title`, `description`, `criteria`;
- `card_description`, the text a change is made to;
- `version`: a SHA-256 over PFactory's `plan_hash` and the card description. It
  changes when either changes. It is null when PFactory sends no `plan_hash`;
- `revisable`, and a `reason` when it is false.

### CFactory: write

`POST /api/cards/{card_key}/actions/revise-plan` and MCP `cfactory_revise_plan`
(scope write, role member). Input: `repository_id`, `run_id`, `expected_revision`,
`expected_version`, `description` (the whole new card description, not blank).

1. Check the attempt as a stop does: current, same revision, stage `dispatched`,
   PFactory session id known.
2. Read the session. Refuse unless its status is `processed` and the version is the
   expected one. No `plan_hash`: refuse with `pfactory_too_old`.
3. Change the card through `card_ops.update_card`, so the linked-issue rules, roles
   and audit stay the same. A new keyword makes it refuse when the card's description
   is not the one that was read, instead of its usual retry on the changed card.
4. Send `text = _brief(card)` of the **saved** card with `expected_plan_hash` and
   `expected_status: "processed"`.
5. Write an audit entry for the plan call. The card's plan stage stays `dispatched`;
   later events settle it as today.

| Outcome | Meaning | `card_updated` |
|---|---|---|
| `revised` | PFactory planned the new text; the answer has the new `version` | true |
| `refused` | Refused in step 1 or 2, or the card write was refused; `reason` says why | false |
| `card_only` | PFactory answered `plan_mismatch`: the plan was approved or changed during the call and was left as it is | true |
| `unconfirmed` | Time-out, gateway error or any other answer: read the plan again | true |

The one exception to `false`: when the issue body was written and the card then
changed, `update_card` already says so. That sentence is passed on as `detail`.

A caller that gets `card_only` or `unconfirmed` reads the plan again. If it still
waits with the old text, the same description can be sent with the new version: the
card write is then a no-op and only the plan is sent.

Neither call approves, dispatches a stage or changes an approved plan.

## Alternatives rejected

- **Change only the plan session.** The build and the test get the card's text, so
  the change would be missing from the build.
- **Send the plan first, then the card.** If the card write then failed, a person
  could approve a plan the build does not follow. The other way round is visible
  and can be repeated.
- **Send only `description` to PFactory.** The old `raw_text` and criteria would still
  judge the new plan.
- **Discard the session and plan again.** It has no check against an approval in
  between that also covers the text, and it loses the session's history.
- **Check only the text hash.** An approval does not change it.
- **Wait longer than 10 seconds.** It would hold the request open, and a clear
  `unconfirmed` plus a read covers it.

## Risks

- **Changed card, unchanged plan** (`card_only`, `unconfirmed`). If someone approved
  the old plan in that moment, the build gets the new card text. The answer says so
  in words; CFactory cannot undo it safely, because the issue body may be written too.
- **Reconnaissance** may change `plan_hash` when the repository moved. The caller then
  gets a refusal and reads again.
- **Deploy order.** CFactory first is safe: every revise answers `pfactory_too_old`.
- A failed planning run leaves the PFactory session `failed`. It can't be revised;
  the person stops it and plans the card again.
- The changes add fields and routes only. No migration.

## Not included

- A board button. #723 asks for REST and MCP.
- Title, acceptance criteria and rejected plans (owner decision, 2026-12-28).
- PFactory's own `description` edits keep the old `raw_text`, as today.

## Verification

- O1: route and MCP tests against a fake PFactory; the version changes with the plan
  and with the card description.
- O2: a test asserts the text sent equals `_brief` of the saved card, also when the
  git host normalised the body. A PFactory test asserts description, criteria and
  `raw_text` are all replaced.
- O3: a PFactory test asserts no approval is left after a revise; a CFactory test
  asserts no approve call and no stage dispatch, also for a `ready` card with a tier.
- O4: PFactory tests for approve, edit and emit between read and write, with one
  service and with two replicas on a shared store. CFactory tests for a mismatch in
  step 2 and during step 4.
- O5: CFactory tests for time-out, 5xx, plain 409 and an unreadable answer: never
  `revised`.
- O6: a CFactory test with a session answer without `plan_hash`: nothing is written.
- After the deploy: revise a disposable card's waiting plan in production, read it
  back, then approve a second one during the test and see it refused.
