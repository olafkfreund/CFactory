---
status: draft
issue: 648
intent: intent/2026-12-22-648-deleted-work-item-connection.md
---

# Spec: free a card whose pinned work-item connection was deleted

Owner choices: intent question 1 is **a** (a deleted work-item connection is a
deleted target), question 2 is **a** (no re-pin without leaving the card's
repository).

## Design

- **D1 One check, for every pin.** `CardStore.git_target_for_issue_create`
  (`apps/backend/cfactory/cards.py`) looks up `pinned.connection_id` today only
  when the pin has no repository. The same two lines move above the branch, so
  a pin with a repository also raises `GitResourceNotFoundError` when its
  connection row is gone, not `GitConfigError` ("issue create target changed").
  The pin's `connection_id` is the connection of the work-item side
  (`IssueCreateTarget.from_target`), so on a mixed connection this is the
  work-item connection. On a single-provider connection, deleting it already
  deletes its repositories, so nothing changes there.
- **D2 The #646 release then applies unchanged.** `_pinned_target_gone`
  (`apps/backend/cfactory/card_ops.py`) already treats not-found as gone. A
  REST `PATCH` that sets `repository_id` to another repository re-pins (same
  work-item project on the same host, and no `issue_ref` in the write) or
  clears the attempt. Only its comment that names #648 changes.
- **D3 What stays refused.** While the pinned connection row exists, detached or
  changed, the lookup still raises "changed" and the card answers
  `409 target_locked`. After the delete, these also still answer
  `target_locked`: MCP `cfactory_update_card`, REST `issue_ref` without a new
  `repository_id`, and `repository_id: null`. A `PATCH` naming the card's
  current repository is not a move: it answers 200 and keeps the attempt
  (2a: there is no in-place re-pin).
- **D4 Other callers of the lookup keep their outcome.** `issue_create_recoverable`
  and `_adopt_pending_issue` catch both error types. The sync resume path
  catches every exception, records the same "provider call failed" text, and
  keeps the attempt. So sync never clears it and never opens a second issue.
- **D5 No new permission.** The release path is the one #646 added: the caller
  must be a member on the card's project and on the destination, and in grants
  mode `store.git_target_for_card` checks the destination target. No grant
  check changes. In grants mode a card member who got `409 target_locked` for
  this case can now move the card, under those same checks.
- **D6 Card model evidence.** `cards.py` is covered by the recorded card model
  (`verify/ledger.tsv`, `model-cfactory-card-lifecycle`), so the model is run
  again and the result committed. The model, its runner and its rule are not
  changed.
- **D7 Guide.** `docs/guides/github-card-sync.md`, "When opening an issue loses
  its answer": the deleted connection includes the work-item connection of a
  mixed connection; while it still exists the card stays locked; before moving,
  check the tracker and, if the issue exists, send `issue_ref` in the same
  write; a re-created connection counts as the same host only when its URL is
  spelled the same, letter case included.

## Alternatives rejected

- Check in `card_ops.py` instead of `cards.py`: it would avoid the model run of
  D6, but leave the shared lookup calling a deleted target "changed" for its
  other callers.
- Treat every `GitConfigError` as gone: a changed target can be changed back,
  so a later recovery could still find the issue (#646).
- Re-pin on a `PATCH` naming the current repository (2b): a second release rule
  and more code.
- Refuse to detach while an attempt is pending (1c): frees no stuck card and
  blocks admin work on a lost response.

## Risks

- **Duplicate issue.** Only an explicit REST write clears or re-pins. A move to
  another host or project clears the attempt: the first issue may exist in the
  old tracker, which the card no longer uses. The user is told to check it (D7).
- A card with no `repository_id` of its own, pinned to the default repository,
  counts a `PATCH` that names that repository as a move. After the work-item
  connection is deleted the repository tracks on the code host, so the attempt
  is cleared. That is the #646 rule.
- SQLite can give a deleted row's id to the next insert. A re-created
  connection with the reused id is then treated as the pinned one: it recovers
  if host and project match, and stays `target_locked` if not. Never a release.
- **Host spelling.** "Same host" is the #646 rule the approved intent names:
  the pin's fingerprint of provider and base URL, which keeps letter case. A
  connection re-created with the host typed in another case counts as another
  host: the move clears the attempt although the first issue is in that
  tracker, so a duplicate is possible. The #646 spec (D6) records this as
  known and accepted. Changing it would change the identity rule and the
  stored pin, which this task does not do. The guide tells the user (D7).

## Verification

- O1: new tests for the release and the re-pin on a mixed connection; both fail
  with `409 target_locked` before the change.
- O2: the release test first asserts `target_locked` while the connection is
  only detached; `test_retarget_stays_locked_when_pinned_target_changed` stays
  green.
- O3: the release test asserts, after the delete, that a sync makes no `POST`
  and keeps the attempt, and that MCP and `issue_ref` alone are refused.
