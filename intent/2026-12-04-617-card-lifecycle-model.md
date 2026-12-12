---
status: approved
approved_digest: 1345a09d0244bc38
issue: 617
author: olafkfreund
---

# Intent for checking CFactory card stage decisions

## Problem

The card board combines manual planning with status from PFactory, AIFactory,
and TFactory. Card stage admission and board status projection depend on the
order of events and on which stages remain. Example tests cover selected paths,
leaving room for a regression that sends a test before its build, repeats an
in-flight dispatch, or shows a verdict before the card's work has settled.

## Proposed outcome

- A contributor can run the Factory model checker against a finite model of
  CFactory's card admission and board status decisions in a trusted local
  checkout.
- A planted regression produces a shortest trace using the actual CFactory
  decision functions. A complete green run states the explored bounds and the
  completion assumptions behind its progress result.
- The CFactory ledger records a real red control and a compatible exhaustive
  green run. Backend CI checks that committed evidence as data.

## Affected users and systems

CFactory contributors, Factory CLI and MCP users, and reviewers reading
verification evidence for the planning board. This is the CFactory companion
to [Factory #3984](https://github.com/olafkfreund/Factory/issues/3984).

## Constraints

- Use the shared checker merged in Factory #3998 at
  `c18105585ecaf0064d3632082cf9fbb6ea41aa0a`. Bind the engine and production
  policy tested to identifiable committed source.
- Scope the first model to stage admission and board status projection.
  Dispatch and completion are model inputs. The check uses no live services,
  database writes, network retries or deployment.
- Keep model execution in a trusted local snapshot. Record progress as
  undecided when exploration stops at a limit.
- Land through CFactory's development branch and required backend and frontend
  checks.

## Open questions

None for intent. The spec will define the finite card states, completion
assumptions, and pinned runtime check.
