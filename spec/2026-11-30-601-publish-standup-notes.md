---
status: approved
issue: 601
intent: intent/2026-11-30-601-publish-standup-notes.md
---

# Spec: Publish approved RFactory standup notes through CFactory

## Design

### Tenant, project and repository

Add three MCP tools for publication destination, publish, and publication status. Register dedicated `notes_read` and `notes_write` scopes in the existing MCP scope table. Grant them explicitly to the RFactory service keys through the existing key store. Legacy bearer tokens, ordinary read and write keys, and dev-open callers lack these scopes. One explicitly configured tenant per CFactory deployment owns this feature. A missing tenant setting leaves the tools unavailable. The handler uses a store scoped to that configured tenant and rejects any conflicting tenant header. Each operation uses the tenant and project established by this authorization path. [MCP](../apps/backend/cfactory/mcp.py) · [Key store](../apps/backend/cfactory/auth.py) · [Existing tenant resolution](../apps/backend/cfactory/api_deps.py)

Use the current project membership derived by `projects.list_projects`. Require the canonical project ID and an explicit repository row in that project's membership. Resolve the row's GitHub code connection and use its stored credential or installation, with no deployment-wide environment credential fallback. Use CFactory's token-explicit `HttpGitHubProvider` for authenticated metadata and default-branch reads. Support GitHub.com repositories in this slice. Compare the authoritative GitHub repository ID and canonical HTTPS identity, and accept only confirmed private or public visibility. Public publication additionally requires a CFactory operator allowlist entry pairing the canonical project ID with the immutable GitHub repository ID. An empty allowlist permits private destinations only. [Project binding](../apps/backend/cfactory/projects.py) · [Connection credentials](../apps/backend/cfactory/cards.py) · [GitHub provider](../apps/backend/cfactory/git_providers.py)

The destination read returns the repository row ID, canonical HTTPS URL, immutable GitHub repository ID, visibility and public authorization. RFactory binds those fields to its explicit approval in [draft PR #95](https://github.com/olafkfreund/RFactory/pull/95). The publish request carries the server-issued operation ID, canonical project ID, selected row ID, approved GitHub identity and visibility, fixed dated path, exact Markdown and SHA-256. CFactory recomputes SHA-256 over the UTF-8 bytes, accepts a valid UTC calendar date at exactly `standups/YYYY-MM-DD.md`, and caps the content at 64 KiB. Validate membership, credential, identity, visibility and public authorization again immediately before the first GitHub mutation. RFactory remains responsible for the signed-in approver, approved bytes, and notes expiry.

### Durable claim and GitHub write

Use the existing database and Alembic. Commit an operation row and claim before a GitHub mutation. The operation key is tenant plus operation ID. The exclusive claim uses the actual GitHub host, repository ID, and path, so two CFactory repository rows for the same GitHub repository cannot open two PRs. Use a database unique constraint and a nullable claim field so a confirmed no-write can release the claim without losing replay history. Record the immutable request fingerprint, authorized binding, intended base branch and SHA, deterministic date-based notes branch, and enough phase metadata to identify partial writes after restart. Avoid retaining Markdown or credentials. Only the original claim holder may make the GitHub writes. An identical replay checks the existing outcome. A different fingerprint is refused. Claims for uncertain or completed writes survive process restart and have no automatic timeout. [Database uniqueness precedent](../apps/backend/cfactory/git_connections.py) · [Commit-before-dispatch precedent](../apps/backend/cfactory/investigations.py)

Before creating a branch, check the current default branch for the file, check for an existing notes branch, and check open PRs to the default branch for the same path. Bound any listing, with an incomplete check preventing dispatch. Record the base SHA, create the deterministic branch at that SHA, and create the one file on that branch. Use the GitHub file creation operation without an existing blob SHA. Verify the resulting commit is based on the captured SHA, changes only the expected path, and contains the expected bytes. Recheck the destination and same-path conflict before opening the PR. Use fixed title, body and commit message. Never edit an existing file or branch, force-push, merge, delete, or switch to a different path or base branch. If a check fails after a remote mutation, preserve the branch and claim for investigation. [GitHub refs](https://docs.github.com/en/rest/git/refs?apiVersion=2022-11-28) · [GitHub repository contents](https://docs.github.com/en/rest/repos/contents?apiVersion=2022-11-28) · [GitHub pull requests](https://docs.github.com/en/rest/pulls/pulls?apiVersion=2022-11-28)

### Outcomes and recovery

Every terminal result carries the operation ID. Success also carries the CFactory repository ID, path, PR URL and number, and SHA-256 computed from the file read at the verified PR head commit. Verify the PR's repository, head, base, and one-file diff before returning success. Conflict and refusal return fixed codes without details about other operations. A recorded definite no-write can release the claim only when CFactory knows no remote mutation occurred. An unknown ID, missing GitHub branch or PR after dispatch, or lost response is unresolved and keeps RFactory from attempting another write. In particular, an unknown ID may belong to an original request that has not arrived yet.

The status tool accepts only the operation ID. Require the same tenant and recheck current project and repository access before returning any result or link. Use only database reads and bounded GitHub reads. If the publish response was lost, verify the PR and exact file using the operation's recorded GitHub branch and base. Check all PR states for that branch so a PR that was merged or closed before reconciliation can still prove publication. A partial branch or commit without a verifiable PR remains unresolved. Any repair requires a separately authorized action. Status never creates or modifies remote resources, releases a claim, or sends note bytes. Rolled-back deployments can remove the publication write scope while retaining read-only status.

## Alternatives rejected

- Direct RFactory-to-GitHub writes would add an independent credential and write path.
- Generic commit or PR tools would allow caller-selected paths, branch names, and metadata outside the approved one-file operation.
- In-memory locks and timed leases can lose duplicate protection after a restart or a slow response.
- Declaring an unknown operation a definite no-write can race the original request and allow a duplicate.

## Risks

GitHub visibility, the default branch, or another author's PR can change between checks. Revalidate before each consequential write and leave the operation unresolved when its branch or commit no longer matches. CFactory's database serializes its own requests for a path. GitHub edits outside CFactory remain independent. A partial operation or a permanently unavailable provider can leave the path blocked with its metadata available for diagnosis.

## Verification

- Test destination and publish with dedicated keys, ordinary keys, dev-open and legacy callers, a foreign tenant header, lost project membership, a changed GitHub identity, missing credentials, and visibility changes. Verify the public allowlist and confirm there are no GitHub writes on refusal.
- Test exact UTF-8 hashing, valid dated paths, payload limits, a one-file commit against the captured base, and truthful final result metadata. Inspect audit records and error responses for content or credentials.
- Test concurrent claims with separate database sessions, including repository-row aliases, identical and changed-payload replays, an existing default-branch file or open PR, and failure while persisting the claim. Simulate lost replies after branch, commit and PR creation and restart with the same database. Status must make only reads, and an unresolved operation must never release the claim.
- With separate approval, connect RFactory to CFactory in an isolated writable repo. Approve and download the notes, select the repository, confirm publication, and verify exactly one PR changes one file against the correct default branch with bytes matching both the preview and download. Verify status recovery and record the evidence before enabling publication or closing RFactory #58. [RFactory verification plan](https://github.com/olafkfreund/RFactory/blob/feat/58-publish-approved-notes/plan/2026-11-29-58-publish-approved-notes.md)
