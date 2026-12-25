---
status: approved
issue: 724
intent: intent/2026-12-25-724-gitlab-import-pages.md
---

# Spec: GitLab import paging and restricted content

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- `_PR_KEYS` drops `merge_requests_count`.
- `cfactory/git_providers.py` pages GitLab itself: `per_page=100`, up to
  `filters.limit`, with `state`, `labels` and `updated_after`. Same way and limit
  as GitHub. `truncated` stays `seen >= limit`.
- Import sends `confidential=false`, and also drops any returned issue whose
  `confidential` is true. A host or proxy that ignores the parameter leaks
  nothing. The confidential list is filtered the same way.
- Before reading comment threads, list every `confidential=true` issue and leave
  those cards out. If that list fails, or reaches 5000 issues, read no thread
  and report it, with the same keys as a successful comment sync plus `reason`.
- Comments with `internal` or `confidential` true are not stored.
- A card sync of a now-confidential issue copies no title, description or
  labels. A card sync still mirrors open or closed state. The poll does not,
  because it never lists a confidential issue.
- Saving such a card's description stays refused if the issue body no longer
  matches the card.

## Alternatives rejected

- Wait for the hub. Fixing the filter alone puts a silently cut backlog on the
  board.
- Edit the vendored provider. The `factory-github drift` gate forbids it.
- A subclass in `build_provider`. It bypasses `get_provider`.
- Turn GitLab comment import off. It removes a working feature.
- Ask GitLab about each card before reading its thread. One request per card.

## Risks

- Internal notes or confidential text copied before this change stay on the card.
  Delete the card.
- An issue made confidential between the list and the note read in one pass is
  read once more.
- With more than 100 confidential issues, one made public or deleted while the
  list is paged can shift a still-confidential issue past a page boundary. Its
  thread is then read, and the comments stay on the card.
- One extra request per 100 confidential issues on every pass.
- On GitLab, comments cost one request per card on every pass, and one failed
  read fails the group. This was so before; the import makes it matter.
- A cut run still moves the watermark, as on GitHub. The rest needs `full=true`.

## Verification

`tests/test_gitlab_import.py`, against a mock GitLab. No live GitLab was used.
The `confidential` list filter and the note fields `internal` and `confidential`
are from GitLab's API docs.
