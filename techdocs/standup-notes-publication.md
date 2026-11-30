# Standup notes publication

RFactory uses three CFactory tools over `POST /mcp` to publish the exact Markdown approved in RFactory.

| Tool | Required scope | Operation |
| --- | --- | --- |
| `cfactory_notes_publication_destination` | `notes_read` | Resolve the authorized repository and current visibility. |
| `cfactory_publish_notes_pr` | `notes_write` | Claim the dated path and open one PR containing the approved file. |
| `cfactory_notes_publication_status` | `notes_read` | Check the existing operation by ID after a lost reply. |

Set `CFACTORY_NOTES_PUBLICATION_TENANT` to bind these tools to one tenant. By default all three tools are disabled. `CFACTORY_NOTES_PUBLICATION_PUBLIC_ALLOWLIST` is a JSON object mapping canonical project IDs to GitHub repository IDs. Its default `{}` permits only private destinations. The stored GitHub.com connection needs Contents and Pull requests read and write permissions. Grant the RFactory keys their explicit scopes in `CFACTORY_API_KEYS`.

Status can authenticate through the GitHub App after a restart and perform normal credential maintenance. Its publication lookup leaves the ledger and repository unchanged. An unconfirmed write keeps its path claim. Revoking `notes_write` stops new publication while preserving reconciliation through `notes_read`.

See the [API and WebSocket reference](api.md).
