---
status: approved
issue: 601
spec: spec/2026-11-30-601-publish-standup-notes.md
coders:
  1: codex # Implement the transactional claim and migration.
  2: codex # Extend the authenticated GitHub client and verify committed bytes.
  3: codex # Preserve authorization and dispatch ordering.
  4: agy # Register settings and tools using the existing MCP patterns.
  5: agy # Document configuration and recovery.
reviewers:
  - agy # Reconcile the draft with the approved spec and test seams.
  - claude # Independently review the implemented diff.
files:
  - plan/2026-11-30-601-publish-standup-notes.md
  - apps/backend/cfactory/cards.py
  - apps/backend/cfactory/config.py
  - apps/backend/cfactory/git_providers.py
  - apps/backend/cfactory/mcp.py
  - apps/backend/cfactory/notes_publication.py
  - apps/backend/cfactory/notes_publication_store.py
  - apps/backend/migrations/versions/6d1b3e04a601_notes_publication.py
  - tests/test_notes_publication.py
  - tests/test_notes_publication_mcp.py
  - tests/test_notes_publication_store.py
  - tests/test_git_providers.py
  - techdocs/standup-notes-publication.md
  - docs/guides/standup-notes-publication.md
  - mkdocs.yml
dependencies: []
---

# Plan: Publish approved RFactory standup notes through CFactory

The signed-in RFactory approver confirms the exact frozen UTF-8 Markdown, selected repository, visibility and path. RFactory owns approval and expiry. CFactory uses the stored GitHub connection to publish one file at `standups/YYYY-MM-DD.md` in one PR against the current default branch. Audit records, commit messages, PR metadata and error responses carry no note text or credentials. CFactory serializes writes by repository and path. Status reads the publication ledger and GitHub repository without changing them, including after restart. Standard connection authentication still audits credential access, maintains credential records and can mint a GitHub App token.

## Steps

1. **Ledger and migration.** Register the operation model on shared `Base` via `apps/backend/cfactory/cards.py:754–794`, with ledger methods in `notes_publication_store.py` and migration `6d1b3e04a601_notes_publication.py`. Verify `9c2f6a41d8e5` is still the sole Alembic head. Store tenant, actor, operation UUID, immutable request fingerprint, project and repository binding, GitHub identity, visibility, path, content hash, deterministic date branch, base name and SHA, verified branch commit SHA, and phase and terminal metadata. Uniquely index tenant plus operation UUID. Use a nullable unique path claim on canonical host, immutable GitHub repo ID and path so repository aliases contend for the same claim. Resolve uniqueness collisions in a fresh transaction. Commit the claim before mutation and record the phase before each remote write. Persist the verified head SHA before PR dispatch. Use short transactions without network I/O under a lock. Only an affirmative no-write releases the claim, atomically with recording the outcome. Keep history and never expire a completed or unresolved claim.
   Verify with `just test tests/test_notes_publication_store.py`. Cover fresh `create_all`, Alembic upgrade with one head, separate sessions racing on operation ID or path, aliases, restart and atomic no-write release with history preserved. Verify constraints against SQLite and a disposable PostgreSQL database.

2. **GitHub provider.** Extend the token-explicit `HttpGitHubProvider` at `apps/backend/cfactory/git_providers.py:200–270,462–476` and its tests in `tests/test_git_providers.py`. Reuse authenticated metadata and default-branch reads. Restrict to GitHub.com, verify immutable repository ID and canonical HTTPS URL, and parse authoritative public/private visibility. Add bounded ref, file, commit and PR operations. Before a branch write check for the dated file on the current default branch, a preexisting notes branch, and any open PR to that base using the same path, including a rename from it. An incomplete or malformed listing stops dispatch. Create a branch at the captured SHA and create a new file without an existing blob SHA. Use fixed metadata and the connection identity. Check that the new commit has exactly the recorded base as its parent and adds only the expected regular file. Verify PR repo, head, base and one-file diff. Read the actual blob at the verified head and hash its bytes. Status looks up all PR states by the recorded branch and checks the recorded head SHA. Use fixed routes and never follow provider-supplied URLs or use ambient credentials. Leave the vendored provider untouched.
   Verify with `just test tests/test_git_providers.py` and `httpx.MockTransport`. Exercise canonical metadata, exact UTF-8/Base64 and request paths, fixed PR/commit metadata, duplicate refs and files, partial pages, malformed ref/diff/blob, and a correlated open, closed or merged PR.

3. **Publish and status service.** Add `apps/backend/cfactory/notes_publication.py` and `tests/test_notes_publication.py`. Match the canonical project ID through `projects.list_projects` (`projects.py:121–127`) and explicit repo membership through the scoped store. Resolve the GitHub code connection using `cards.py:1635–1705,2032–2069`, and refuse the environment credential source before credential use. Public repositories require an explicit allowlist entry pairing canonical project ID and immutable GitHub repo ID. Unknown visibility is refused. Return the authorized canonical destination at preview. Validate the publish UUID, project ID, row ID, approved GitHub ID/URL/visibility, real UTC calendar date, exact path, UTF-8 hash and 64 KiB limit. Commit the durable claim and run the preflight. Recheck project access, authoritative repository and visibility immediately before writes, including the first mutation, and check for same-path conflicts before PR creation. The original claim holder alone can write. Identical replay returns the existing outcome or progress using read-only reconciliation. Changed replay is refused. Conflicts preserve any existing work and expose no foreign result. A terminal result includes the operation ID. Success also includes repository row ID, path, verified PR URL/number and SHA-256 of the actual committed file. Status accepts only the ID, rechecks current tenant and authorized destination, and uses only publication-ledger SELECTs and bounded GitHub repository reads. Reuse the existing credential flow in `cards.py:2032–2069,2118–2210,2345–2427` and `git_install.py:540–568,758–830`. Preserve audit and lazy maintenance for stored credentials, and allow GitHub App token minting on a cold cache. Token issuance authenticates repository reads and carries no note content. Keep repository mutation and claim updates out of the status path. An unknown or inaccessible ID gives the same unresolved result. Missing or partial remote work after dispatch is unresolved. Status never releases the claim or resends the notes. Any repair requires separate authorization.
   Verify with `just test tests/test_notes_publication.py`. Exercise valid and invalid date/path/size/hash, membership and visibility changes, no stored credential, public opt-in, alias contention, changed and identical replay, DB failure before dispatch, known pre-write no-write, existing file or PR, and lost replies after branch/file/PR creation. Reopen the service over the same ledger. Assert no duplicate mutations, no publication-ledger or repository changes on status, and no notes or credentials in errors or persisted metadata. Include cold-cache GitHub App issuance and the stored-credential maintenance path, with separate assertions for normal credential audit or maintenance and forbidden publication effects.

4. **Settings and MCP wiring.** Use `apps/backend/cfactory/config.py:30,223,492–505`, `mcp.py:958–1186,1254–1265,1657–1786`, and `tests/test_notes_publication_mcp.py`. Add optional `CFACTORY_NOTES_PUBLICATION_TENANT` and empty-by-default `CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST` as a JSON object mapping canonical project IDs to lists of positive GitHub repository IDs. Reject malformed entries. Existing Helm `config.extraEnv` and Secret-backed `CFACTORY_API_KEYS` supply deployment settings. Register `cfactory_notes_publication_destination` and `cfactory_notes_publication_status` with `notes_read`, and `cfactory_publish_notes_pr` with `notes_write`. Unset tenant hides and disables the tools. Scoped service keys explicitly hold those scopes. Generic read/write, legacy and dev-open do not confer them. Reject a conflicting tenant header and obtain a store explicitly scoped to the configured tenant, independent of ordinary MCP header selection. Use the existing threadpool dispatch for blocking I/O. Validate inputs and errors without echoing request values or upstream errors.
   Verify with `just test tests/test_notes_publication_mcp.py tests/test_mcp.py tests/test_investigations_mcp.py`. Cover tool catalogue and schemas, scope denial, unset settings, non-default tenant binding, spoofed headers, malformed requests, transport exceptions, publish and status envelopes, indistinguishable foreign and unknown lookups, and unchanged scopes for existing tools.

5. **Operator documentation.** Add the public Jekyll guide under `docs/guides/`, the Backstage guide under `techdocs/`, and a TechDocs navigation entry at `mkdocs.yml:7–12`. Document settings and defaults, explicit service scopes, GitHub Contents and Pull requests permissions, private versus public authorization, status after timeout (including credential handling), the retained branch and claim on uncertainty, and rollback. Verify links and navigation against the repo conventions. This PR supplies no deployment credentials or live settings.

6. **Release and RFactory handoff.** Run both suites below, check the base and migration head, and have Claude review the diff with the reviewer contract. Open the signed-off CFactory PR to `dev` with `Closes #601` and links to intent, spec and plan. Promote via `RELEASE.md:19–31`. Wire the real authenticated MCP tools and immutable destination fields under the separate approved RFactory plan in [draft PR #95](https://github.com/olafkfreund/RFactory/pull/95). Before enabling production, obtain separate approval for an isolated writable repository. From the signed-in page, approve and download notes, explicitly select the repo, preview and confirm. Verify exactly one PR from the chosen base with exactly one changed file and bytes matching preview and download. Exercise read-only recovery after a lost reply with a fresh connection, and inspect the metadata-only publication audit. Post results on RFactory #58 before closing it.

## Tool contract

Use the following fields at the CFactory/RFactory boundary.

| Tool | Arguments | Result |
| --- | --- | --- |
| `cfactory_notes_publication_destination` | `project_id`, `repository_id` | `repository_id`, `repository_url`, `github_repository_id`, `visibility`, `public_allowed` |
| `cfactory_publish_notes_pr` | `operation_id`, `project_id`, `repository_id`, `repository_url`, `github_repository_id`, `visibility`, `path`, `content`, `content_sha256` | Publication outcome |
| `cfactory_notes_publication_status` | `operation_id` | Publication outcome |

A publication outcome reports `pending`, `unconfirmed`, `no-write`, `conflict`, `refused`, or `succeeded`. Terminal outcomes include `operation_id`. Success also returns `repository_id`, `path`, `content_sha256`, `pull_request_number` and `pull_request_url`. Treat unknown or unauthorized lookups as `unconfirmed`. Transfer only the published file's input bytes on the publish call.

## Tests

Prepare the worktree dependencies with the repository bootstrap and UI install recipes. Run the targeted tests above against temporary database fixtures, then run `just test`, `just ui-build`, the repo's changed-file Python lint and type checks, and migration/claim verification on isolated SQLite and PostgreSQL databases. Use a temporary local PostgreSQL cluster bound to its own private socket and database for claim races. Use an explicitly supplied database URL for every migration test and dispose of only the test cluster. The isolated writable-repository acceptance run follows separate owner approval.

## Rollback

Remove the publication write scope and stop new RFactory confirmations. Preserve the configured tenant, status scope and transport, additive schema, claims, and any GitHub branch or PR. Existing notes approval and Markdown download remain available.

## Deviations

- Steps 2–3 reuse the existing GitHub client with environment-based proxy and credential discovery disabled for publication requests. The existing default-branch lookup shares its commit-read helper with publication. The notes caller also pins the GitHub installation's provider and host before token minting to prevent a concurrent connection change from sending the credential to a different host.
- Claude's diff review identified an avoidable failure when the default-branch tip moves after branch creation. The branch and commit retain the captured parent. The pre-PR check now reads the latest tip of the same default branch for conflicts. Completed operations verify the recorded PR number. Audit events record dispatch authorization before the provider call.
- A claim whose process is lost before or during dispatch can remain unresolved. Read-only status cannot release it, and repair requires separate authorization. A bounded GitHub listing that cannot establish same-path safety stops publication.
- Success results also include the verified immutable GitHub repository ID, so RFactory can compare it to the approved destination on publish and on status.
