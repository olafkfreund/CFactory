---
status: approved
issue: 724
spec: spec/2026-12-25-724-gitlab-import-pages.md
tiers:
  1: "heavy - security: decides which restricted GitLab content reaches board members"
  2: "light - one guide paragraph"
reviewers:
  - agy (plan)   # second provider checks the GitLab parameters and the confidential choice
  - agy (diff)   # independent check of the paging loop and what reaches a card
files:
  - apps/backend/cfactory/issue_import.py
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/github_sync.py
  - tests/test_gitlab_import.py
  - docs/guides/github-card-sync.md
  - intent/2026-12-25-724-gitlab-import-pages.md
  - spec/2026-12-25-724-gitlab-import-pages.md
  - plan/2026-12-25-724-gitlab-import-pages.md
dependencies: []
---

# Plan: GitLab import creates cards and reads every page

CFactory, branch `fix/724-gitlab-import` off `dev`. The PR says `Closes #724`.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

Both faults in the issue are on `dev` (d36804f).

1. `issue_import.py` `_PR_KEYS` holds `merge_requests_count`. GitLab puts that
   field on every issue, so every GitLab issue is dropped as a merge request.
   The import answers `ok` with nothing imported.
2. The vendored `GitLabProvider.fetch_issues` sends one request with
   `per_page=1000`. GitLab returns at most 100. It also ignores `since`, and
   filters labels after that one page. With fault 1 fixed, 250 issues import as
   100 with `truncated: false`.

Fault 2 is in the vendored provider (`apps/backend/runners/github/`). The hub
canonical has the same code, and Factory#4062 is open for it.

## Proposed outcome

- **O1.** A GitLab import makes one card for each issue, incident and task. A
  second import makes no duplicate.
- **O2.** It reads every page up to `CFACTORY_IMPORT_MAX`, and `truncated` is
  `true` when that limit cut it. A later pass asks only for changes.
- **O3.** A confidential GitLab issue does not become a card. An issue made
  confidential later gets no new title, description, labels or comments. The poll also stops
  following its open/closed state; a card sync still mirrors it. Saving such a
  card's description is refused (`description_conflict`) if the issue body no
  longer matches the card; the refusal stays.
- **O4.** A GitLab internal note is never copied to a card.

## Design

- Remove `merge_requests_count` from `_PR_KEYS`. GitLab's issues list never
  returns merge requests.
- Page GitLab in `cfactory/git_providers.py`, with a module function
  `fetch_issues(provider, filters)`. This is the pattern `update_issue_body`
  already uses. Every other provider is passed through unchanged.
- Same way and limit as GitHub: `per_page=100`, `page=1,2,...`, stop on a short
  page or at `filters.limit`. `truncated` stays `seen >= limit`.
- Send `updated_after` for `since`, `labels` to the server, and no `state` when
  the state is `all`.
- Send `confidential=false`, and also check each returned issue's
  `confidential` field in the page loop: keep only issues that match what was
  asked. A host or proxy that ignores the parameter leaks nothing, and public
  threads are not hidden by it. Card access is by tenant and project, so the
  board cannot keep a confidential issue to the people GitLab allows.
- In `_sync_comments`, first call `confidential_issue_numbers(provider)` (all
  pages of `confidential=true`, empty for other hosts) and drop those cards. If
  it raises (also at 5000 or more issues), read no thread and report `ok: false`
  with an error reference. That answer has the same keys as a successful one
  (`cards`, `comments`, `backfilled`, `refreshed` all 0; `pending` is the cards
  with no stored thread) plus `reason`.
- In the same place, do not store a comment whose `raw_data` has `internal` or
  `confidential` true. The vendored `_fetch_notes` drops only `system` notes.
- `github_sync._mirror`: when `raw_data["confidential"]` is true, do not copy
  title, description or labels. Any card write runs this sync.
- No `issue_type` filter. Incidents and tasks are issues and become cards.
- The page and `cfactory_import_cards` already return or show `truncated`, so no
  code changes there. The page's advice, "raise CFACTORY_IMPORT_MAX", is
  incomplete on both hosts: `full=true` is also needed (follow-up 3). The guide
  says so.

Rejected:

- Wait for the hub fix. Then fixing fault 1 alone puts a silently cut backlog on
  the board.
- Edit the vendored provider. The `factory-github drift` gate forbids it.
- A subclass in `build_provider`. It bypasses `get_provider`, which
  `tests/test_git_mixed_resolution.py` replaces.

`card_intake.py`, `cards.py`, `models.py` and `status_taxonomy.py` are not
touched.

## Done when

| Outcome | Proven by (`tests/test_gitlab_import.py`) | When |
|---|---|---|
| O1 one card per issue, no duplicates | `test_every_issue_type_becomes_one_card_however_often_it_is_imported` | pre-merge |
| O2 all pages, and a cut is reported | `test_all_pages_are_read_and_the_next_pass_asks_for_changes_only`, `test_a_cut_import_says_so`, `test_labels_are_filtered_by_gitlab_not_after_the_page` | pre-merge |
| O3 confidential stays off | `test_a_confidential_issue_never_becomes_a_card`, `test_a_host_that_ignores_the_confidential_parameter_leaks_nothing`, `test_an_issue_made_confidential_sends_nothing_more_to_its_card` (title, description, labels, comments, poll against card sync, refused save), `test_no_thread_is_read_when_the_confidential_list_fails`, `test_no_thread_is_read_when_the_confidential_list_is_too_long` | pre-merge |
| O4 internal notes stay off | `test_an_internal_note_is_never_copied` | pre-merge |

## Steps

A tried patch exists (`wave4/cf724.patch` in the manager's scratchpad). The text
below is enough without it.

1. Tests first, then the code.
   - `tests/test_gitlab_import.py` (new): the ten tests above. A mock GitLab
     caps `per_page` at 100, honours `confidential` (and can be told to ignore
     it), serves notes and one issue, and returns payloads
     that carry `merge_requests_count`. Patch `GitLabProvider._client`, as
     `tests/test_git_providers.py` does.
   - `apps/backend/cfactory/issue_import.py`:
     `_PR_KEYS = ("pull_request", "merge_request")`; import `fetch_issues` from
     `.git_providers`; call `run_sync(fetch_issues(provider, filters))`; make the
     two `_sync_comments` changes in Design.
   - `apps/backend/cfactory/github_sync.py`: the `_mirror` guard.
   - `apps/backend/cfactory/git_providers.py`: add `_GITLAB_PAGE_SIZE = 100` and,
     above `build_provider`, `fetch_issues`, `confidential_issue_numbers` and a
     shared page loop `_gitlab_issue_pages`. It uses
     `provider._client()`, `provider._project_id` and
     `provider._parse_issue_data`. `open` is sent as `opened`. The page loop
     keeps only items whose `confidential` matches the parameter. Mark it
     `shortcut:` naming Factory#4062. In the `HttpGitHubProvider.fetch_issues`
     docstring, drop the claim that no other provider is paged.
   → verify by `pytest -o "pythonpath=apps/backend tests" tests/test_gitlab_import.py tests/test_issue_import.py tests/test_git_providers.py tests/test_git_mixed_resolution.py tests/test_card_comments.py tests/test_github_sync.py`
   Deps: none
   Traps: do not edit `apps/backend/runners/github/`; no changelog in this repo;
   run tests with a temporary `HOME`
   Skills: none
2. `docs/guides/github-card-sync.md`, "Importing a repo's existing issues": the
   GitLab issue types; no merge requests, confidential issues or internal notes;
   what a later-confidential card keeps and no longer
   follows, and the refused description save; pages of 100 and `truncated`; after a
   cut run, raise the limit and use `full=true`; the per-card comment cost, the
   confidential list requests and `CFACTORY_IMPORT_COMMENTS=false`.
   → verify by reading the section
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. No deploy step by hand. A GitLab board fills on the first poll, up to
   `CFACTORY_IMPORT_MAX`, and comments backfill over later passes. If that is
   not wanted, set `CFACTORY_IMPORT_POLL=false` or a lower limit first.
2. Cards hand-linked to GitLab before this change may hold internal notes.
   Delete such a card if that matters.
3. Follow-ups for the manager to file (not filed): the watermark moving on a cut
   run and the page text "raise CFACTORY_IMPORT_MAX" (both hosts); per-card
   comment cost and one failed read failing the group; internal notes in the hub
   provider (note on Factory#4062).
4. After Factory#4062 is re-vendored, remove the local paging only if the hub
   also honours `since`, labels and confidential issues.

## Tests

`ruff check` and `ruff format --check` on the changed Python files.

`pytest -o "pythonpath=apps/backend tests" tests`: all pass, except
`test_run_refuses_cfactory_from_outside_the_snapshot`, which also fails on the
unchanged tree on the planning machine.

## Rollback

Set `CFACTORY_IMPORT_COMMENTS=false` first: the old code copies internal notes
to the imported cards on its comment refresh. Then revert the commit. No stored
data changes shape. Imported cards stay; delete them by hand if not wanted.
The old card sync copies the title, description and labels of a now-confidential
issue again, so after a revert do not edit or sync such cards, or delete them
first.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_gitlab_import.py` on dev → 10 failed
- 1: `pytest tests/test_gitlab_import.py` → 10 passed
- 1: `pytest tests` in four parts → 2664 passed, 1 skipped, 1 failed (test_run_refuses_cfactory_from_outside_the_snapshot, which fails on dev here too)
- 1: `ratchet_lint.py --base origin/dev` for ruff and mypy → no changed file regressed
- 2: docs/guides/github-card-sync.md
- O1: `pytest tests/test_gitlab_import.py` → 10 passed
- O2: `pytest tests/test_gitlab_import.py` → 10 passed
- O3: `pytest tests/test_gitlab_import.py` → 10 passed
- O4: `pytest tests/test_gitlab_import.py` → 10 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] O3 test missed labels, poll vs card sync, description_conflict and the 5000 cap => fixed (tests/test_gitlab_import.py)
- agy-plan r1 F2 confidential checked only by query parameter => fixed (apps/backend/cfactory/git_providers.py)
- agy-plan r1 F3 comment-sync failure answer lacked keys; 'past 5000' wording => fixed (apps/backend/cfactory/issue_import.py)
- agy-plan r1 F4 intent lacked '## Proposed outcome' with O1-O4 => fixed (intent/2026-12-25-724-gitlab-import-pages.md)
- agy-diff r1: 2 findings
- agy-diff r1 F1 the page loop has no cap when a host does not filter => fixed (tests/test_gitlab_import.py)
- agy-diff r1 F2 two used functions are missing in __all__ => fixed (apps/backend/cfactory/git_providers.py)
