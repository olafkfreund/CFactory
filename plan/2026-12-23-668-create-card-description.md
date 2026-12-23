---
status: approved
issue: 668
coders:
  1: agy # independent: one test in one file, passes its own check alone; agy runs first on the clean tree
tiers:
  1: "light - one regression test in one file, about 30 lines, checked by pytest"
reviewers:
  - codex (plan) # reviewed together with the #667 plan it ships with
  - codex (diff) # Codex does not implement this plan's step
files:
  - plan/2026-12-23-668-create-card-description.md
  - tests/test_mcp_board_tools.py
dependencies: []
---

# Plan: pin the create-card description reply (CFactory#668)

## Why

RFactory #58 creates backlog cards from agreed meeting items with the agreed text
as the description. Its probe of the deployed MCP on 2026-12-23 found no
`description` on `cfactory_create_card`, so it keeps `agreed_card_details_enabled`
off.

The code is already on `dev`: commit ebf1471 (#585, PR #638) put `description`
into `_CARD_FIELDS`, which the create schema splices in
(`apps/backend/cfactory/mcp.py:221-231, 347-370`). `origin/main`, the only branch
that deploys, does not have that commit; `dev` is 20 commits ahead. A probe on
this branch (dev a73242b) returned the description byte for byte, `issue_ref:
null` and key `FCT-1`. So what is missing is the promotion, and a test that pins
the reply RFactory checks.

RFactory's check (`core/src/sinks/cfactory-write.js`, `confirmsDescription` and
the capability check): `inputSchema.properties.description.type` is `string` or a
list containing it; the reply's `card_key` matches `^FCT-[1-9]\d*$`; `issue_ref`
is present and `null`; `description` equals the sent text exactly.

## Proposed outcome

- **O1.** A test fails if `cfactory_create_card` stops advertising a string
  `description`, stops echoing it exactly (whitespace included), or stops
  replying `issue_ref: null` for a backlog create with no issue.
- **O2.** The deployed MCP advertises `description` on `cfactory_create_card` and
  RFactory's probe passes.

## Design

No production code. The existing test
`test_description_is_a_declared_field_and_round_trips_over_mcp`
(`tests/test_mcp_board_tools.py:320-345`) checks the schema and a REST read-back,
but not the create reply itself. Add one test beside it for the reply.

Codex and agy both confirmed the slice needs only this test; both asked for the
exact-whitespace echo, the `FCT-<n>` key, `issue_ref` present and null, and no
issue opened while sync is off, all taken. Codex suggested a separate PR so #668
can ship alone; not taken, because the lead ships both issues in one branch, and
#668 is released by the promotion either way.

Rejected: changing the schema type from `["string", "null"]` to `"string"`.
RFactory accepts the list form, and `null` is how an update clears the field.

Risk: none in production. A backlog create with no `issue_ref` opens no issue
even when issue sync is on (`github_sync.py:733`); only a create straight into
`ready` can open one and reply the framed description. That path is RFactory's
other branch and is already covered by the #585 tests.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 A test pins the create schema and reply RFactory checks | `PYTHONPATH=apps/backend $PY/pytest -q tests/test_mcp_board_tools.py -k create_reply` passes | pre-merge |
| O2 The deployed MCP advertises `description` on create and RFactory's probe passes | the lead's probe after the promotion to main and the deploy | post-merge |

## Steps

Set once: `PY=/mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv/bin`.

1. `tests/test_mcp_board_tools.py` (after line 345): add
   `test_create_reply_echoes_the_description_and_a_null_issue_ref(client, upstream)`.
   It reads `tools/list` and asserts `"string"` is in the create tool's
   `description` type; calls `cfactory_create_card` with a title and a
   description that has leading and trailing whitespace and a newline; asserts on
   the REPLY: `re.fullmatch(r"FCT-[1-9]\d*", reply["card_key"])`,
   `"issue_ref" in reply and reply["issue_ref"] is None`,
   `reply["description"] == sent`, `reply["status"] == "backlog"`; and asserts
   `upstream.calls == []` (nothing was dispatched or opened).
   → verify by `PYTHONPATH=apps/backend $PY/pytest -q tests/test_mcp_board_tools.py -k "create_reply or description_is_a_declared"`
   Deps: none
   Traps: no emojis. Use the module's `payload`, `WRITER` and fixtures; add no new
   fixture. The ratchet counts ruff findings in a changed test file only under
   `apps/backend/cfactory` and `scripts`, but keep the file ruff-clean.
   Skills: none

## Post-merge

1. Lead: promote `dev` to `main` and deploy by the `cfactory-deploy-runbook` skill.
2. Lead: run RFactory's post-merge probe against the deployed MCP: `tools/list`
   shows `description` on `cfactory_create_card`, and a backlog create echoes it
   with `issue_ref: null`. Delete the probe card afterwards (O2).
3. Lead: RFactory may then turn `agreed_card_details_enabled` on (RFactory #58).

## Tests

- `PYTHONPATH=apps/backend $PY/pytest -q tests/test_mcp_board_tools.py`: all pass.

## Rollback

Revert the test. Nothing else changes.

## Deviations

- Step 1: the key assertion uses `FCT-[1-9][0-9]*` and the type assertion is
  exact, not the plan's verbatim `\d*` and `in`, after the Codex diff review
  (see Review triage).

## Evidence

- 1: `PYTHONPATH=apps/backend $PY/pytest -q tests/test_mcp_board_tools.py -k "create_reply or description_is_a_declared"` → 2 passed, 41 deselected
- O1: tests/test_mcp_board_tools.py

## Review triage

- codex-plan r1: 1 finding
- codex-plan r1 F1 the sync caveat needed a status qualifier: a backlog create without an issue skips automatic sync even when sync is on => fixed (Design, Risk paragraph)
- codex-diff r1: 2 findings
- codex-diff r1 F1 the schema assertion `"string" in type` also passes a scalar such as "substring", which RFactory rejects => fixed (tests/test_mcp_board_tools.py: equal to "string", or a list containing it)
- codex-diff r1 F2 Python's `\d` accepts Unicode digits that RFactory's JavaScript regex refuses => fixed (tests/test_mcp_board_tools.py: `[0-9]*`)
