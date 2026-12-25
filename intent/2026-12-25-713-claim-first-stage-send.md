---
status: approved
issue: 713
author: Olaf Krasicki-Freund
---

# Intent: a stage is sent once

## Problem

Pressing Plan, Code or Test twice before the first request answers sends two
builds or two test runs. So do two operators, an agent over MCP, or two
replicas. Each one costs money.

The send takes a claim on the card only when a sequence has already queued the
stage (`card_intake._claim`). A first send writes nothing before the upstream
call, so every caller sees an idle stage. The board's stage buttons also stay
enabled while the request runs.

Reproduced on this branch with a mocked upstream: a second press made while the
first POST was unanswered sent a second POST for `plan`, `code` and `test`. The
`run` action was already refused.

## Proposed outcome

- **O1.** While a stage's send is unanswered, any further request for it is
  refused with a clear reason and nothing is sent.
- **O2.** A process that dies between the claim and the answer does not block
  the stage: after 15 s a press sends it again.
- **O3.** A single press that got no answer is not sent again by a completion
  event. A stage that `run` had queued keeps its old behaviour.
- **O4.** The stage buttons show that a request is running and take no second
  press.
- **O5.** A press that got no answer does not hold the card back: its status
  follows the stages that answered.

## Affected users and systems

CFactory: the planning board, the backlog, `/api/cards/*/actions/*`, the MCP
stage tools, and every upstream stage send.

## Constraints

- No new table, column, setting or dependency.
- Reuse the claim and expiry that queued attempts have.
- #715, #716 and #717 change the same file. They are not solved here.

## Open questions

None. Settled by recommendation, decided by the manager on the owner's
pre-approval of 2026-12-23: see the spec's design.
