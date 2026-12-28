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

Its own spec has the details. The session answer gains `plan_version`, which changes with
any edit, approval or new review. `/process` takes `text` with `expected_version`, and
checks the version and replaces the whole text inside the admitted run. Another version
answers 409 `plan_mismatch` and changes nothing.

### CFactory: read

`GET /api/cards/{card_key}/plan` and MCP `cfactory_get_card_plan` (scope read, role
viewer), with `repository_id` and `run_id`. The answer:

- the attempt: `run_id`, `revision`, stage status;
- the plan: `status`, `title`, `description`, `criteria`;
- `card_description`, the text a change is made to;
- `version`: a SHA-256 over PFactory's `plan_version` and the card description. It
  changes when either changes. It is null when PFactory sends no `plan_version`;
- `revisable`, and a `reason` when it is false.

### CFactory: write

`POST /api/cards/{card_key}/actions/revise-plan` and MCP `cfactory_revise_plan`
(scope write, role member). Input: `repository_id`, `run_id`, `expected_revision`,
`expected_version`, `description` (the whole new card description, not blank).

1. **Reserve the attempt** in one locked write, as a stop does: current, same revision,
   stage `dispatched`, session id known, no other revise running. It raises the revision and
   leaves a marker that ends after 2 minutes. While it stands, a stop or a second revise is
   refused with `revise_in_progress`. A stop that came first wins, because the stage is then
   no longer `dispatched`.
2. Read the session. Refuse unless its status is `processed` and the version is the
   expected one. No `plan_version`: refuse with `pfactory_too_old`.
3. Write the description only, not through `update_card`: that also syncs the issue and can
   start a build of a `ready` card. The role checks and the linked-issue write are the same
   functions `update_card` uses. The card is written only if its description, issue and
   repository are still the ones read and the marker is still ours. An equal description
   writes nothing.
4. Send `text = _brief(card)` of the **saved** card with the `plan_version` that was read,
   only while the marker is still ours.
5. Remove the marker and write an audit entry. The plan stage stays `dispatched`; later
   events settle it as today.

| Outcome | Meaning | `card_updated` |
|---|---|---|
| `revised` | PFactory planned the new text; the answer has the new `version` and `revision` | true |
| `refused` | Refused before anything was written; `reason` says why | false |
| `card_only` | PFactory answered `plan_mismatch`: the plan was approved or changed during the call and was left as it is | true |
| `unconfirmed` | Time-out, gateway error or any other answer: read the plan again | true, or null when the card or issue write itself was unclear |

When the issue body was written and the card then changed, the outcome is `unconfirmed` with
`card_updated: null` and a `detail` that says the issue was written.

A caller that gets `card_only` or `unconfirmed` reads the plan again. If it still waits with
the old text, the same description can be sent with the new version and revision; only the
plan is then sent.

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
- **Write the card through `update_card`** (the first version of this spec). It always
  writes, and its hooks can create an issue or start a build.
- **No reservation** (the first version). A stop could win and the card still change, and two
  revises could leave the card and the plan with different texts.
- **Wait longer than 10 seconds.** It would hold the request open, and a clear
  `unconfirmed` plus a read covers it.

## Risks

- **Changed card, unchanged plan** (`card_only`, `unconfirmed`). If someone approved
  the old plan in that moment, the build gets the new card text. The answer says so
  in words; CFactory cannot undo it safely, because the issue body may be written too.
- **An ordinary card edit** during the call is caught before the card write, not after it.
  The card and the plan then differ, as after any card edit today. The next read shows both.
- **A killed CFactory** leaves the marker. It ends after 2 minutes.
- **Deploy order.** CFactory first is safe: every revise answers `pfactory_too_old`.
- A failed planning run leaves the PFactory session `failed`. It can't be revised;
  the person stops it and plans the card again.
- The changes add fields and routes only. No migration.

## Not included

- A board button. #723 asks for REST and MCP.
- Title, acceptance criteria and rejected plans (owner decision, 2026-12-28).
- PFactory's own `description` edits keep the old `raw_text`, as today.

## Verification

- O1: route and MCP tests against a fake PFactory; the version changes with the plan and
  with the card description.
- O2: the text sent equals `_brief` of the saved card, also when the git host normalised the
  body. PFactory#1316 proves the whole text is replaced.
- O3: PFactory#1316 proves no approval is left. CFactory tests assert no approve call and no
  dispatch, also for a `ready` card of a low tier, and that events and polls during a revise
  move the stage only on a real end.
- O4: a mismatch in step 2 and in step 4; a stop before and during a revise; two revises with
  each order of their sends.
- O5: time-out, 5xx, plain 409, 200 with `success: false`, an unreadable answer, and an issue
  write with a lost answer: never `revised`.
- O6: a session answer without `plan_version`: nothing is written.
- After the deploy: revise a disposable card's waiting plan in production and read it back,
  then approve a second one after the read and see the revise refused.
