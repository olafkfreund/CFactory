---
status: approved
issue: 736
tiers:
  1: "standard - local read and mark logic in two files, with regression tests on mock hosts"
  2: "light - three guide files"
reviewers:
  - agy (plan)   # second provider checks the two read orders and the mark
  - agy (diff)   # independent check of the two new readers
files:
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/issue_import.py
  - tests/test_import_resume_jira_ado.py
  - tests/test_import_resume.py
  - docs/guides/github-card-sync.md
  - docs/guides/planning-board.md
  - docs/dev/environment-reference.md
  - plan/2026-12-25-736-jira-ado-import-resume.md
dependencies:
  - 2026-12-25-725-import-repository
  - 2026-12-25-731-import-resume
---

# Plan: a cut Jira or Azure DevOps import is read on by the next run

CFactory, branch off `dev` **after #725 and #731 are merged**. The PR says
`Closes #736`. There is no changelog in this repo; the guides are the record.
No API, OpenAPI, setting or schema change.

All decisions: Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

The claim holds for both providers. Confirmed on mock hosts, on the trial tree
with #724, #725 and #731.

- **Jira.** The vendored `JiraProvider.fetch_issues` reads `ORDER BY created ASC`
  and stops at `CFACTORY_IMPORT_MAX`. The mark becomes the newest `updated_at`
  read, minus 60 seconds. An issue created later but updated earlier is past the
  mark and never read. An unchanged mark range also reads the same first batch.
- **Azure DevOps.** The vendored `fetch_issues` ignores `since`, orders newest
  created first and takes the first `limit` ids. Every run reads the same batch.
  The rest never arrives, not even with `full`. It also logs and skips a work
  item it cannot read. Paging is not the fault: WIQL returns every id at once.

Both providers are vendored from the hub and drift-gated, so the fix is in
`cfactory/git_providers.py`, where GitLab already has its own read (#724).

## Proposed outcome

- **O1.** After a cut run on Jira or Azure DevOps, later runs bring in the rest.
  No `full` run, no new setting. For cuts made after the upgrade; marks set by
  the old code need one `full` run (see After merge).
- **O2.** An issue edited during a read does not take the mark past an issue that
  was not imported.
- **O3.** A work item that cannot be read is not skipped for good.

## Design

- `fetch_issues` in `git_providers.py` routes Jira and Azure DevOps to two new
  readers, as it already does GitLab.
- **Jira** (`_jira_issues`): list every matching issue `ORDER BY created ASC`,
  following `nextPageToken`, then return the `limit` with the oldest
  `updated_at`, trimming after every page so only `limit` plus one page are held.
  An edit cannot reorder a list sorted by creation. The JQL has
  the vendored state, label and `updated >=` clauses. The vendored 50-page cap
  does not apply; a guard stops at 1000 pages.
- **Azure DevOps** (`_ado_issues`): one WIQL query with
  `[System.ChangedDate] >= since` (`timePrecision=true`),
  `ORDER BY [System.ChangedDate] ASC`, `$top=limit`; read those ids. Drop an item
  whose `ChangedDate` is later than the answer's `asOf`: it changed during the
  read and the next run gets it. A failed item read raises, so the run reports
  `ok: false` and the mark stays.
- `_next_watermark`: every provider is now read oldest first, so a cut run keeps
  the newest time without the 60-second overlap. The `host` argument goes.
- The mark is never later than the read's start minus 60 seconds, for every
  host. Jira has no `asOf`: without this, an issue edited late in the listing
  moves the mark past one edited just before it, on a page already read. The
  `asOf` filter stays: an Azure DevOps item edited after the query would
  otherwise pull the mark up to the start, past older items the limit cut off.
- The #731 test that pinned the overlap on Jira and Azure DevOps is removed: its
  premise is gone.

### Rejected

- Jira `ORDER BY updated ASC` and stop at the limit: cheaper, but a list that
  reorders while it is paged can skip an issue, and stepping by time (#731)
  needs finer JQL time comparison than we can rely on.
- Calling the vendored Jira reader with a huge limit: it fails above 5000 issues.
- Waiting for a hub fix and re-vendoring: a fleet change, much larger.

## Risks

- **Not checked against a real Jira or Azure DevOps** (mock hosts only). This
  design relies on: WIQL `asOf` and `timePrecision=true`; Jira `/search/jql`
  token paging over a creation order. A missing `asOf` fails the run loudly.
- A cut Jira run lists the whole match, 100 issues a request. A rate limit (429)
  or timeout on any page fails the whole run, and the next starts again, so a
  very large project on a tight rate limit may never move. The guide says so.
- An issue that leaves the Jira match while it is listed (closed, unlabelled or
  deleted) shifts later ones back if `nextPageToken` is an offset and not a
  cursor (not verified; the vendored reader pages the same way). One could then
  be skipped. A `full` run reads it again.
- With project grants the mark moves only through a covering poll. Where it never
  moves and more issues match than the limit, new ones never arrive on Azure
  DevOps (before, the newest created were read every run). Raise the limit.
- The start bound uses CFactory's clock. A clock more than a minute ahead of the
  host's weakens it; one far behind makes runs re-read.
- A transient error on one work item discards that run's other reads.
- `$top` in the WIQL URL is documented, but its effect on the 20,000-result cap
  is not verified.
- `CFACTORY_IMPORT_MAX` or more issues updated within one minute (Jira) or one
  second (Azure DevOps) may be read again and again. `truncated` shows it; the
  guide says to raise the limit.
- One work item that always fails to read now blocks the Azure DevOps import of
  that project, with an error reference. Before, it was silently left out. The
  logged error names the item's URL, and the guide says how to clear it. Keeping
  the items read before it was rejected: the run would report `ok: true` and
  hide the fault.
- When an item is dropped for `asOf`, that run may report `truncated: false`.
  The mark is then held back 60 seconds, and the next run reads on.
- A mark set by the old code may already be past unread issues. The guide's
  existing "run `full` once" paragraph covers this.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | `tests/test_import_resume_jira_ado.py::test_a_cut_import_is_read_on_by_the_next_runs`, both providers | pre-merge |
| O1, creation order unlike update order | `::test_the_oldest_updates_are_read_first_whatever_the_creation_order`, both | pre-merge |
| O1, a large Jira project still imports | `::test_more_than_five_thousand_jira_issues_are_still_imported` (guard) | pre-merge |
| O2 | `::test_an_issue_edited_during_the_read_does_not_move_the_mark_past_another`, both | pre-merge |
| O3 | `::test_a_work_item_that_cannot_be_read_fails_the_run_and_leaves_the_mark` | pre-merge |
| O2, Jira, edit late in the listing | `::test_an_edit_late_in_the_jira_listing_does_not_hide_an_earlier_one` | pre-merge |
| Filters unchanged, open and closed | `::test_the_first_query_asks_for_the_configured_state`, both (guard) | pre-merge |

## Steps

The tried patch is `wave4/cf736.patch` in the manager's scratchpad. It applies
with `git apply` on `dev` plus #724, #725 and #731, **not** on today's `dev`.
If the file is gone, follow the steps below.

1. Code and tests.
   - `apps/backend/cfactory/git_providers.py`: import `AzureDevOpsProvider` and
     `_wiql_literal`; add `_JIRA_MAX_PAGES`, `_jira_issues`, `_ado_issues`
     (above `confidential_issue_numbers`); route to them at the top of
     `fetch_issues`. Jira is matched by `provider_type`, so the provider module
     stays a late import. Keep a `shortcut:` note on each reader.
   - `apps/backend/cfactory/issue_import.py`: `_next_watermark` loses `host`;
     update its docstring, its one caller and the `truncated` comment. It gains
     `started`, taken in `import_issues` before the read, and caps the mark.
     `import_issues` then needs `PLR0915` in its existing `noqa`.
   - New `tests/test_import_resume_jira_ado.py`; remove
     `test_a_cut_run_keeps_the_overlap_where_the_host_is_not_read_oldest_first`
     and the unused `IssueData` import from `tests/test_import_resume.py`.
   - Check: `pytest -o "pythonpath=apps/backend tests"
     tests/test_import_resume_jira_ado.py tests/test_import_resume.py
     tests/test_jira_connection.py tests/test_azure_devops_wiql.py`.
   - Trap: never edit `apps/backend/runners/` (drift gate).
2. Guides: remove the "GitHub and GitLab only" limits on reading on.
   - `docs/guides/github-card-sync.md`: the import section (how Jira and Azure
     DevOps are read, the one-minute case) and the `CFACTORY_IMPORT_MAX` row.
   - `docs/guides/planning-board.md`: the `CFACTORY_IMPORT_MAX` row of the
     failure table.
   - `docs/dev/environment-reference.md`: the `CFACTORY_IMPORT_MAX` row.
   - Check: `grep -rn "GitHub and GitLab the next run" docs` finds nothing.

## Tests

On the trial tree (mock hosts):

- New file on the code before this change: 10 failed, 3 passed. Two of the ten
  (Azure DevOps state filter) fail only because the old query sends no `$top`.
- With the change: the new file, `test_import_resume.py` and every test file
  that names the import, the providers, Jira or Azure: 865 passed.
- With the start bound removed: only the late-listing Jira test fails.
- `ruff check` and `ruff format --check` on the four Python files: clean.
  `mypy` reports nothing in the two changed source files.

## After merge

For each Jira or Azure DevOps repository whose import reported `truncated`, run
`POST /api/cards/import?full=true` once. Do the same for an Azure DevOps
repository where the log shows `Error fetching full ADO workitem details`: the
old code left that item out without reporting `truncated`. With project grants
that run does not
move the mark, so raise `CFACTORY_IMPORT_MAX` above the number of matching
issues for it, and keep it there where the poll does not cover the repository.

## Rollback

Revert the merge commit. No data or schema change. Old code reads a new mark as
an ordinary time. After a revert, run `full` for any project that last reported
`truncated`.

## Deviations

- Factory#4064 reached dev after the trial: which Azure DevOps states count as
  finished now comes from the project, per work item type. `_ado_issues` uses the
  same lookup (`_finished_states`) and the same clauses, not the fixed 'Closed'.

## Evidence

- 1 red: `pytest tests/test_import_resume_jira_ado.py tests/test_import_resume.py` with dev's code → 10 failed, 34 passed
- 1: `pytest tests/test_import_resume_jira_ado.py tests/test_import_resume.py tests/test_hub_provider_lists.py` → 47 passed
- 1: `pytest` over the whole suite in four parts, in a copy → 2855 passed, 1 skipped, 2 failed (test_card_lifecycle_model and test_deploy_trigger_covers_baked_files, which fail in any copy)
- 1: `ratchet, ruff and mypy` → no changed file regressed
- 2: f2249d9
- O1: `pytest tests/test_import_resume_jira_ado.py` → passed
- O2: `pytest tests/test_import_resume_jira_ado.py` → passed
- O3: `pytest tests/test_import_resume_jira_ado.py` → passed

## Review triage

- agy-plan r1: 3 findings
- agy-plan r1 F1 the precision of the ChangedDate clause is not stated => rejected: the patch already uses _stamp, whole seconds rounded down
- agy-plan r1 F2 no test for a project name with an apostrophe in the new query => fixed (tests/test_import_resume_jira_ado.py)
- agy-plan r1 F3 the check for old text misses the prose in the sync guide => rejected: the patch rewrites that prose, and the diff shows it
- agy-diff r1: 2 findings
- agy-diff r1 F1 the evidence for O3 names the wrong test file => fixed (plan/2026-12-25-736-jira-ado-import-resume.md)
- agy-diff r1 F2 a time without a zone is read as local time in the Jira clause => rejected: the only caller passes the stored mark, which always has a zone
