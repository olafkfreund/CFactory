---
status: approved
issue: 722
intent: intent/2026-12-25-722-add-card-comment.md
---

# Spec: cfactory_add_card_comment (#722)

Drafted before the intent was approved; do not approve it before the intent.

## Design

**Shape.** Input, all required: `repository_id` (integer), `card_key`,
`issue_ref`, `body` (1 to 2000 characters, not blank). Success:
`{outcome: "posted", card_key, issue_ref, comment_id}`. Scope WRITE.

**Surfaces.** One operation, `card_ops.add_card_comment`, used by the MCP tool
and by `POST /api/cards/{card_key}/comments` (the board parity test requires a
REST twin for every card tool).

**Errors.**
- Definite (nothing was posted): local refusal or a clear host rejection.
  MCP answers `{"error": ...}`; REST answers 422 (unknown card 404,
  investigation card 409).
- Unclear: HTTP 502 on REST and, over MCP, a JSON-RPC error (`-32000`), both
  saying the comment may have been posted. RFactory's client treats a thrown
  call as "uncertain", so it reports this correctly. Its draft contract names
  `{"error": "Internal error"}` instead and needs that line changed.

**Refusals before any send.** Bad body; card not visible to the tenant;
investigation card; no linked issue; `issue_ref` not equal to the card's; card
does not resolve to `repository_id`; issue project is neither the repository's
project nor its import project (a pinned card can name another project the same
credential reaches); provider is not GitHub or GitLab; issue sync not
configured; GitHub ref is a pull request or cannot be read; GitLab body with a
line starting `/` (GitLab would run it as a quick action instead of posting it).

**Sending.** One POST, no retry. GitHub:
`POST /repos/{repo}/issues/{n}/comments`. GitLab:
`POST /api/v4/projects/{id}/issues/{iid}/notes` only. Clients are the existing
ones (no redirects, credential and SSRF guard from `build_provider`).

**Unclear or definite.** A 4xx other than those in
`_UNCERTAIN_CREATE_STATUSES` (408, 409, 429) is definite. Everything else after
the POST started (5xx, 3xx, timeout, transport error, 2xx without an id) is
unclear.

**Access.** Tenant scoping as for other card writes. REST applies project grants
(`member`). MCP stays key-only tenant mode, as approved in #575.

**Audit.** `add_card_comment` for each attempted POST: actor, card key, status,
ok. No body. If that write fails it is logged and the answer about the
comment is unchanged; the send then has no audit row.

## Alternatives rejected

- Vendored `add_comment` for GitLab and Azure DevOps: tries the merge or pull
  request with the same number first and can POST twice. Fixing it belongs in
  the hub; this change does not need it.
- Azure DevOps through a new work item comments POST: the host renders the text
  as HTML by default and the right preview API version cannot be confirmed
  without a live call, so "exactly body" cannot be checked. Refused; follow-up.
- Jira: a card ref (`project#digits`) cannot name a Jira issue. Refused.
- An idempotency key: needs a table and a migration; RFactory never resends.
- Filtering mentions: the issue asks for the exact text; RFactory filters its own.

## Risks

- A wrong classification could report "nothing posted" for a posted comment.
  Only a clear 4xx is called definite.
- At most once holds per call. A caller that calls twice posts twice.
- A write key can relink a card and then comment there, within the repository's
  project. Same trust as other card writes.
- Workflows in the target repository that react to comments will run.
- The comment appears on the card only after the next issue import.

## Verification

- O1: provider and operation tests asserting one POST with the exact body.
- O2: one test per refusal asserting no POST.
- O3: 500, timeout and 201-without-id tests: one POST, the error text, MCP error object.
- O4: audit entry assertions.
- O5: read-key refusal, board parity and card access tests.
- O6: live check after both deploys, with the owner's OK.
