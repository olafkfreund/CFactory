---
layout: default
title: "Publish RFactory standup notes"
permalink: /guides/standup-notes-publication/
---

# Publish RFactory standup notes

Use CFactory to publish a standup after an RFactory approver has checked the exact Markdown and selected its repository. CFactory opens a pull request with one dated file under `standups/`.

## Configuration

| Setting | Default | Effect |
| --- | --- | --- |
| `CFACTORY_NOTES_PUBLICATION_TENANT` | Unset | Enables the tools for one CFactory tenant when set. A conflicting tenant header is refused. |
| `CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST` | `{}` | Maps canonical project IDs to lists of immutable GitHub repository IDs authorized for public publication. For example, `{"project-id":[12345678]}` enables one public destination. |

Configure the settings through Helm `config.extraEnv` and grant the RFactory service keys dedicated scopes through the existing Secret-backed `CFACTORY_API_KEYS`. The `notes_read` scope grants `cfactory_notes_publication_destination` and `cfactory_notes_publication_status`. Grant `notes_write` for `cfactory_publish_notes_pr`. Generic scopes, legacy bearer authentication and dev-open mode grant neither.

The project must contain the selected GitHub.com repository. Its CFactory connection must provide a stored credential or GitHub App installation with read and write access for Contents and Pull requests. CFactory checks the repository's current visibility. Public repositories require the allowlist entry above.

## Recovery and rollback

After a timeout, call `cfactory_notes_publication_status` with the original `operation_id`. Status reads the publication record and the GitHub repository. Existing credential auditing and GitHub App token issuance still apply. If the result remains unconfirmed, retain the claim and any branch or PR for investigation. Repair requires a separate operator-authorized action.

To stop publishing while preserving status, remove `notes_write` from the RFactory service key and stop new publication confirmations in RFactory. Keep the tenant setting, `notes_read` and the database records. Unsetting the tenant setting disables all three tools.
