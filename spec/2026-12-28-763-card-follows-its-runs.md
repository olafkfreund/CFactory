---
status: approved
issue: 763
intent: intent/2026-12-28-763-card-follows-its-runs.md
---

# Spec: a card follows the runs of its stages to the end

## Design

**Find the card by the run.** `_plan_holders` (#704) already finds a card by the PFactory
session it sent. The same is done for AIFactory and TFactory: `CardStore.list_by_stage_run`
looks for the event's task id in `upstream_id`, `listed_id` or `ref` of the stage. AIFactory
ids hold the project id and are unique. TFactory ids repeat, so its attempt must also have
the event's project, or, before a project is known, the event's key (below). When the one
holder has another key than the event, its stage settles from its own view
(`_settle_by_session`, now for any stage). When it has the same key, or there is no holder,
the path of today runs unchanged. Two holders settle nothing.

**The test stage takes over AIFactory's run.** AIFactory answers `tfactory_handoff: true`
on intake. The code attempt keeps it as `hands_over`. When that build is done, `_advance`
writes the test stage `dispatched` with `adopted: true` in place of a send. It takes the
spec id from the build's id, the build's key as `ref`, and the build's `dispatched_at`: the
run may have ended before the card learned of the build. The first event or listed row
with that key and spec id fills in the TFactory project.

**Poll.** `awaiting_merge` counts as a completed build. An adopted test with no project yet
is matched on key and spec id.

## Alternatives rejected

- CFactory starts TFactory and AIFactory stops doing it: AIFactory's hand-over has the exact
  commit and contract, and its merge gate reads the record it leaves.
- One shared key for all services: right, and it comes with the signed plan (#764). It
  cannot repair cards already sent, and a join on a changeable column stays fragile.
- Always assume the hand-over: with it switched off no test would ever run.

## Risks

- A second paid run when CFactory with the poll change meets an AIFactory without the new
  answer. So AIFactory is released first, and cards in flight at that time are looked at by
  hand (FCT-185 is the only one).
- A hand-over that AIFactory promised and could not send leaves the test stage dispatched.
  After 15 minutes without a sign of the run the stage says so. It does not send by itself.
  A person can stop it and press Test.

## Verification

- O1, O2, O3, O4, O5, O6: `tests/test_chain_replay.py`, red on the old code.
- The existing card tests stay green unchanged.
