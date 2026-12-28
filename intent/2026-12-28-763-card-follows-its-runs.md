---
status: approved
issue: 763
author: olafkfreund
---

# Intent: a card follows the runs of its stages to the end

## Problem

In the proof run of 2026-12-28 (FCT-185) the build finished, its pull request was open and
TFactory had judged it, while the card kept reading plan done, code dispatched, test queued.

- The completion event reached CFactory and was dropped: a card is found only by its one
  `correlation_key`, and every service names the run by its own key.
- The poll, there for lost events, did not help: `human_review` with `awaiting_merge` is no
  result to it.
- AIFactory starts TFactory itself. The card knows nothing of that run and would start a
  second one, about 15 USD, as soon as its code stage settled.

## Proposed outcome

- **O1.** A build that finished settles the card's code stage, also when its event carries
  another key than the card.
- **O2.** The test stage follows the TFactory run AIFactory started. One build gets one
  paid verification.
- **O3.** The verdict of that run ends the card: done, or blocked with the reason.
- **O4.** With every event of build and test lost, polling alone brings the card to the
  same end.
- **O5.** A run of another card, project or tenant never moves this card.
- **O6.** One automated test replays the whole chain with the recorded message shapes,
  without a model or network, on every pull request.

## Affected users and systems

People who read the board; CFactory; AIFactory, whose intake answer must say that it hands
over (AIFactory issue of the same day), deployed first.

## Constraints

- A person still approves the plan and merges.
- The guards of #672, #684, #700, #704, #715, #716 and #737 stay.
- An AIFactory that does not say it hands over keeps today's behaviour.

## Open questions

None.
