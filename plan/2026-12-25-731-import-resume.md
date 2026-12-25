---
status: approved
issue: 731
tiers:
  1: "standard - local read and mark logic in two files, with regression tests; the confidential list sends the same requests as #724, pinned by its page-cap tests and by test_the_confidential_list_is_not_reordered"
  2: "light - one notice string and its test"
  3: "light - three guide files"
reviewers:
  - agy (plan)   # second provider checks the read order and the mark for skipped issues
  - agy (diff)   # independent check of the paging loop on both hosts
files:
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/issue_import.py
  - tests/test_import_resume.py
  - apps/frontend-web/src/cards.ts
  - apps/frontend-web/src/cards.test.tsx
  - docs/guides/github-card-sync.md
  - docs/guides/planning-board.md
  - docs/dev/environment-reference.md
  - plan/2026-12-25-731-import-resume.md
dependencies:
  - 2026-12-25-724-gitlab-import-pages
  - 2026-12-25-725-import-repository
---

# Plan: a cut import is read on by the next run

CFactory, branch off `dev` **after #724 and #725 are merged**. The PR says
`Closes #731`. There is no changelog in this repo; the guides are the record.
No API or OpenAPI shape changes.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

The claim holds. `import_issues` sets the mark with `_next_watermark`: the newest
`updated_at` read, minus 60 seconds. Neither host is asked for an order, so both
answer newest created first. A run cut at `CFACTORY_IMPORT_MAX` therefore takes
the mark past issues it never read. The next run asks only for later changes.
Those issues stay off the board until someone runs with `full`, and `full` reads
the same first batch again. #724's guide text tells the operator to raise the
limit for this.

Reproduced on mock hosts, GitHub and GitLab: 250 issues, limit 100, the mark
lands on issue 250 instead of 100.

## Proposed outcome

- **O1.** On GitHub and GitLab, after a cut run the mark stays at the last issue read, and later runs
  bring in the rest, with no `full` run and no new setting.
- **O2.** The new read order adds no loss: an issue edited while the list is
  being read does not hide another, except one of a second that fills a page or
  more (see Risks). Today's newest-created order already has this, so O2 is a
  guard on the change, not a fix.
- **O3.** The import notice says that more issues are waiting.

## Design

- Ask both hosts for **oldest update first** (GitHub `sort=updated&direction=asc`,
  GitLab `order_by=updated_at&sort=asc`). Then "newest read" is where reading
  stopped.
- A cut run (`len(issues) >= filters.limit`) on GitHub or GitLab stores the newest
  `updated_at` without taking off the 60-second overlap. With the overlap, many
  changes inside one minute could put the mark back where the run started, for
  ever. Jira and Azure DevOps are not read oldest first, so they keep the overlap.
- Page numbers are not safe in this order. An issue edited mid-read moves to the
  end, and the next page skips one. So each next request moves `since` /
  `updated_after` up to the last time seen. Page numbers are used only through a
  full page where every issue has the same second. When a counted page reaches a
  later time (even a short page), the read starts again from the next second, at
  page 1: an edit during the count slides a later issue back a page. Results are kept by number; a
  repeated one moves to the end, so the cut at the limit stays correct.
- A counted page does not keep issues later than the second being counted. An
  earlier one may have slid back unread, and a run cut on that page would put the
  mark past it. The read from the next second brings them again, in order.
- Times are compared and sent as whole seconds, UTC (`_stamp` truncates). GitLab
  sends milliseconds; raw values or raw strings would skip or refuse issues.
- The confidential-issue list (`confidential_issue_numbers`) keeps the host's
  default order and page numbers: a missed one would have its comments copied. So
  the order is set in `fetch_issues`, and the cursor runs only on an ordered list.
- Results are no longer counted with repeats, so a host or proxy that ignores
  `page` would be read for ever. A **counted** page (`page > 1`) equal to the
  batch before it raises; the import reports `ok: false` as for any provider
  failure. A page 1 is not compared: it follows a time that moved on, and may
  rightly answer the same issues (a second that fills exact pages). A full first
  page that is older than the time asked for raises too; otherwise the step past
  a shared second could repeat without end.
- #724's page cap in `_gitlab_issue_pages` stays, counted in requests because the
  page number now goes back to 1. The ordered list may make four times as many as
  before: it re-reads some issues, at worst close to three requests for a page of
  new ones (seconds of 100 and 1 issues in turn). The confidential list keeps
  #724's count, page numbers and no repeat check.
- The mark, its column and the API result stay as they are.

## Decision to see before approving

After a cut first import the mark is the update time of the last issue read, which
can be years old. Catching up asks for `state=all`, so every closed issue updated
since then becomes a `done` card and has its comments copied, even with
`CFACTORY_IMPORT_STATE=open`. This change does not remove cards in bulk.

The cost: during catch-up each closed issue also takes a place in
`CFACTORY_IMPORT_MAX`, so open issues wait more polls, and its comment copy takes
one of the `CFACTORY_IMPORT_COMMENT_BACKFILL_MAX` (25) places per run, lowest
issue number first. In an old repository with mostly closed issues, the comments
of open cards can be many runs late.

Taken here: accept it and say so in the guide. The alternative is to stay on
`state=open` until the first backfill has caught up. That needs a stored flag (a
migration), and closures during the catch-up need care. Choose it instead if old
`done` cards are not acceptable.

Rejected:

- Sort only, keep page numbers: fewer lines, but it adds a new way to lose an
  issue (the new test fails on it).
- Keep the host's default order and hold the mark on a cut run: the next run
  reads the same first batch and never gets further.
- Store a page number or a second mark: needs a migration.

Risks and limits:

- A first import that is cut now brings the **least** recently updated open
  issues first, not the newest created. The rest follow on later runs.
- Closed issues arrive as `done` cards during catch-up (see the decision above).
- More than `CFACTORY_IMPORT_MAX` issues updated in the same second would be read
  again and again. Raise the limit. A limit of 1 never gets past the first issue,
  because `since` is inclusive. Marked with `shortcut:` in the code.
- Within one second pages are still counted. With 100 or more issues in that
  second (a bulk edit) and an edit or a close during the read, one of them can be
  skipped. A `full` run brings it in. Neither host offers a cursor that would avoid this.
- A `full` run that is cut moves the mark back; later runs walk forward again.
  Upserts make this safe.
- Jira and Azure DevOps (vendored providers, order not set here) do not read on,
  and are not changed. Jira lists oldest created first and takes the newest update
  time of the first batch as the mark, so unread issues with older updates are
  never read by later runs. This is the bug of #731 on Jira, and it exists today.
  Azure DevOps lists newest created first and ignores `since`, so each run reads
  the same batch. For both, the limit has to be raised. The issue names GitHub and
  GitLab; Jira should get its own issue.
- With project grants a manual import does not move the mark (unchanged); only the
  background poll does. Where the poll does not cover the repository (poll off,
  import off for it, another tenant), manual imports read the same first batch,
  and the limit has to be raised. So the notice says only "more issues are
  waiting", and the guide states this.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `tests/test_import_resume.py::test_a_cut_import_is_read_on_by_the_next_runs`, both hosts | pre-merge |
| O1 and O2, a run cut on a counted page does not pass an unread issue | `::test_a_cut_on_a_counted_page_does_not_pass_an_unread_issue` (edit and close, both hosts) | pre-merge |
| Jira and Azure DevOps keep the overlap | `::test_a_cut_run_keeps_the_overlap_where_the_host_is_not_read_oldest_first` | pre-merge |
| O1, a repeated issue does not carry the mark past the cut | `::test_an_issue_read_twice_does_not_carry_the_mark_past_the_cut`, both hosts | pre-merge |
| Confidential list unchanged | `::test_the_confidential_list_is_not_reordered` | pre-merge |
| A second that fills exact pages is not a repeated page | `::test_a_shared_second_of_exactly_full_pages_is_not_a_repeated_page`, both hosts | pre-merge |
| GitLab milliseconds | `::test_times_with_milliseconds_are_compared_by_the_second` (guard) | pre-merge |
| The page cap does not stop an honest read | `::test_reading_some_issues_twice_does_not_reach_the_page_cap`; #724's two cap tests in `tests/test_gitlab_import.py` | pre-merge |
| The read always ends | `::test_a_host_that_ignores_the_page_fails_the_run_instead_of_looping`, both hosts; `::test_a_host_that_ignores_the_time_filter_is_refused` | pre-merge |
| O2 (regression guards: they pass on the old code and fail on "sort only") | `tests/test_import_resume.py::test_an_issue_edited_during_the_read_does_not_hide_another` `::test_more_than_a_page_changed_in_one_second_is_still_read` and `::test_an_edit_in_a_shared_second_does_not_hide_the_next_issue` (101 and 250 issues, both hosts) | pre-merge |
| O3 | `cards.test.tsx`, "says that more issues are waiting when the import was cut" | pre-merge |

## Steps

Line numbers are those of `dev` with #724 and #725 merged; find by name if they
moved. Merge #724 and #725 first (they conflict only in `github-card-sync.md`:
keep both new blocks), then branch or rebase, then apply.

1. Backend, with `tests/test_import_resume.py` (written first; the cut test fails).
   - `git_providers.py:114`: add `_stamp(when)` (UTC, `%Y-%m-%dT%H:%M:%SZ`),
     `_check_new_page(batch, previous)` (raise `RuntimeError` when the two are
     equal; call it in both loops as `previous if page > 1 else None`) and `_next_page(params, key, batch, page,
     size) -> int | None` (`None` ends the read). In order: no times, count pages
     while the page is full. Page above 1 and the page ends after `params[key]`:
     set `params[key]` one second later, return 1. Page not full: `None`. Page 1:
     raise if the first item is older than `params[key]`; if the last item is
     later than both `params[key]` and the first item, set `params[key]` to it and
     return 1. Else keep the later of `params[key]` and the first item, and return
     `page + 1`.
   - `HttpGitHubProvider.fetch_issues` (`:453`): add `sort`/`direction`; use
     `_stamp` for `since`; collect in a dict by number (`pop`, then set); next page
     from `_next_page(params, "since", batch, page, _GITHUB_PAGE_SIZE)`, which
     replaces the short-page `break`; loop `while page and ...`; return
     `list(issues.values())[: filters.limit]`.
   - Add `_past_the_count(item, since, page)`: true when `page > 1`, `since` is
     set and the item's `updated_at`, by whole second, is later than it. Both
     loops skip such an item; `since` is `params.get("since")` on GitHub and
     `params.get("updated_after")` on GitLab, so the confidential list keeps all.
   - `fetch_issues` (module function, GitLab): add `order_by`/`sort` to its
     `params` and use `_stamp` for `updated_after`.
   - `_gitlab_issue_pages`: same dict; `ordered = "order_by" in params`. Count
     requests and raise #724's error above
     `max(_ISSUE_RECOVERY_MAX_PAGES, limit // _GITLAB_PAGE_SIZE)`, times 4 when
     ordered. Not ordered: `page + 1` while the page is full, nothing else.
     Ordered: the repeat check, then `_next_page(..., "updated_after", ...)`.
     `confidential_issue_numbers` is not changed.
   - `issue_import.py:259` `_next_watermark`: keywords `cut: bool` and
     `host: str`; return `newest` only when `cut` and the host is `github` (also
     the empty default) or `gitlab`, else `newest - _OVERLAP`. At `:656` pass
     `cut=len(issues) >= filters.limit, host=side.provider`. Keep it to one
     statement: `import_issues` is at the ruff statement limit. Fix the comment at
     `:663`.
   → verify by `pytest tests/test_import_resume.py tests/test_issue_import.py tests/test_gitlab_import.py tests/test_git_providers.py`
   Deps: none
   Traps: do not edit `apps/backend/runners/github` (vendored); mock hosts only;
   pytest needs `-o "pythonpath=apps/backend tests"` and a temporary `HOME`. #724's
   test expects page numbers 1, 2, 3 for 250 issues with one stamp: it stays green
   only because a one-second page counts pages.
   Skills: none
2. `apps/frontend-web/src/cards.ts` `importNotice`: replace
   " (truncated — raise CFACTORY_IMPORT_MAX)" with
   " (more issues are waiting; if this repeats, raise CFACTORY_IMPORT_MAX)" and
   reword its comment. Add the
   test to `cards.test.tsx`.
   → verify by `vitest run src/cards.test.tsx` and `tsc --noEmit`
   Deps: none
   Traps: the main clone's `node_modules` is stale (old zod); run `npm ci` first.
   Skills: none
3. Guides. `github-card-sync.md`: replace #724's "raise the limit and then run
   full" sentence (near `:252`) with the new behaviour: closed issues updated
   since the mark arrive as `done` cards and use up the run limit and the comment
   backfill places, who reads on under project grants, and
   the one-time `full` run for repositories cut before this change. Note "no
   overlap after a cut run" in the poll bullets (near `:481`); extend the
   `CFACTORY_IMPORT_MAX` row. Say that only GitHub and GitLab read on; Jira and
   Azure DevOps need a higher limit and a full run. `planning-board.md`: the
   truncation row (near `:1460`). `docs/dev/environment-reference.md`: the
   `CFACTORY_IMPORT_MAX` row.
   → verify by reading the diff
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

- `pytest tests/test_import_resume.py`: 33 passed. Without step 1, 11 fail (cut, counted-page,
  read-twice and page-ignoring tests on both hosts, and the time-filter test). The
  others pass on the old code; they guard the new read order. The 4 counted-page
  cut cases also fail on the new read order without `_past_the_count`.
- `pytest tests`: all pass, except 4 tests of `test_card_lifecycle_model.py` that
  also fail without this change (stale model evidence).
- `vitest run src/cards.test.tsx src/projectMounted.test.tsx`, `tsc --noEmit`.
- `ruff check` and `ruff format --check` on the three Python files.
- CI's blocking ratchet (ruff and `mypy --strict` on changed files,
  `.github/workflows/code-quality.yml`) must pass.

## After merge

For each repository whose import reported `truncated` before this release, run
`POST /api/cards/import?full=true` once. With project grants, raise
`CFACTORY_IMPORT_MAX` above the repository's size for that run. The new code only
reads forward from the stored mark, which is already past the unread issues.

## Rollback

Revert the merge commit. No data or schema change. A mark set by the new code is
an ordinary time and the old code reads it. But old code taking over part way
through a catch-up (a revert, or an old replica during a rolling update) reads
newest first and skips what is left. Afterwards, run `full` for any repository
that last reported `truncated`.

## Deviations

## Evidence

- 1 red: `pytest tests/test_import_resume.py` on dev → 11 failed, 22 passed
- 1: `pytest tests` in four parts → 2842 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, fails here on dev too)
- 1: `python scripts/ratchet_lint.py --base origin/dev`, with and without `--tool mypy` → no changed file regressed
- 2 red: `npx vitest run cards.test.tsx` on dev → 1 failed, 85 passed
- 2: `npm test`, `npm run typecheck`, `npm run lint` and `npm run build` in apps/frontend-web → 391 passed, 0 errors
- 3: docs/guides/github-card-sync.md
- 3: docs/guides/planning-board.md
- 3: docs/dev/environment-reference.md
- O1: `pytest tests/test_import_resume.py` → passed within the 2842
- O2: `pytest tests/test_import_resume.py` → passed within the 2842
- O3: `npx vitest run cards.test.tsx` → passed within the 391

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] a second filling exact pages raises a false repeated-page error => fixed (apps/backend/cfactory/git_providers.py: the check runs only for a counted page, page > 1; tests/test_import_resume.py::test_a_shared_second_of_exactly_full_pages_is_not_a_repeated_page)
- agy-plan r1 F2 [blocker] GitLab millisecond times not normalised to whole seconds => fixed (plan/2026-12-25-731-import-resume.md Design says so; the tried code truncates through _stamp; guard test tests/test_import_resume.py::test_times_with_milliseconds_are_compared_by_the_second)
- agy-plan r1 F3 closed issues use up the run limit and comment backfill places => fixed (plan/2026-12-25-731-import-resume.md 'Decision to see before approving'; docs/guides/github-card-sync.md)
- agy-plan r1 F4 step 1 touches the confidential-list helper but is graded standard => fixed (plan/2026-12-25-731-import-resume.md tiers: states why; the confidential list sends the same requests as #724, with no order, no repeat check and the same page cap, and the new skip keeps all of it because it has no updated_after)
- agy-plan r1 F5 no O2 test fails on the old code => fixed (plan/2026-12-25-731-import-resume.md: O2 is worded as a guard on the new read order, and Done when says these tests pass on the old code and fail on 'sort only')
- agy-plan r1 F6 dependencies: [] contradicts #724 and #725 merging first => fixed (plan/2026-12-25-731-import-resume.md frontmatter lists both)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the millisecond test does not show that whole seconds are sent => fixed (tests/test_import_resume.py, the stand-in host refuses anything else)
- agy-diff r1 F2 an issue closed between two full pages of one second delays the next ones by a run => rejected: nothing is lost, the mark stays before them and the next run reads them
