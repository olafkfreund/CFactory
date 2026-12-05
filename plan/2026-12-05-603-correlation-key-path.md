---
status: approved
issue: 603
spec: spec/2026-12-05-603-correlation-key-path.md
coders:
  1: claude # Fable-only wave; the two route edits are independent of other work.
  2: claude # Fable-only wave; tests follow step 1 in the same worktree.
  # Step 3 (checks, push, PR) stays with the team lead, which is also Claude in this wave.
tiers:
  1: "light — mechanical edit of two files, about 20 changed lines, covered by existing route tests"
  2: "standard — new regression tests, about 70 lines in two test files"
  3: "light — team lead runs existing checks and opens the PR; no file change expected"
reviewers:
  - codex (plan) # Plan review before approval: route order and test design.
  - codex (diff) # Diff review by a provider other than the implementer.
files:
  - intent/2026-12-05-603-correlation-key-path.md
  - spec/2026-12-05-603-correlation-key-path.md
  - plan/2026-12-05-603-correlation-key-path.md
  - apps/backend/cfactory/routes_workitems.py
  - apps/backend/cfactory/routes_live_agents.py
  - tests/test_workitems_api.py
  - tests/test_live_agent_proxy.py
  - apps/frontend-web/src/api-contract.json # only if step 3's check reports drift; none is expected
dependencies: []
---

# Plan — Work-item routes accept correlation keys that contain a slash

Issue-intake work has correlation keys of the form `owner/repo#n`. Seven backend routes take the key as one path segment and return 404 for these keys, even when the client sends `o%2Fr%235`, because the server decodes the path before matching. Approved decisions, copied from the spec:

- Change `{correlation_key}` to `{correlation_key:path}` on the seven routes. Handlers, stores, adapters, auth and tenant scoping do not change.
- Declare the four `/api/workitems/…` routes in this order: evidence, timeline, process, bare detail. Starlette takes the first match in declaration order. With the converter, the bare route also matches `/api/workitems/100/timeline`, and timeline and process also match an evidence request whose file name is `timeline` or `process`.
- Accepted behaviour change: `/api/workitems/` and `/api/workitems/<key>/<suffix>/` (trailing slash) answer 404 from the bare route instead of Starlette's 307 redirect. No caller in this repository uses a trailing slash. Do not add a redirect branch.
- No client change: `apps/frontend-web/src/api.ts` uses `encodeURIComponent` and `apps/backend/cfactory/live_agents.py:76` uses `quote(key, safe='')`.
- No contract change: FastAPI drops the converter from OpenAPI path names, so `openapi.yaml` and `apps/frontend-web/src/api-contract.json` stay as they are.
- `{kind}` and `{name}` on the evidence route stay single segments.
- Out of scope: the AIFactory follow-up (issue keys in `GET /api/tasks`), proxy or ingress behaviour for `%2F`, any other issue.

Line numbers are for `origin/dev` at d510f1d. If the branch has moved, find the lines by the route string.

Who does what: the wave's implementer does steps 1 and 2 and, under this wave's owner-approved rules, commits each step in the team worktree (step 1 as its own commit, then step 2). The team lead does step 3: checks, evidence, push and PR. Nobody merges.

Local commands use the main clone's virtualenv: `ln -sfn /mnt/code/Source-home/GitHub/CFactory/apps/backend/.venv apps/backend/.venv`, then `PY=apps/backend/.venv/bin/python`. Do not commit the symlink.

## Steps

1. **Route patterns and order.** → verify by `PYTHONPATH=apps/backend $PY -m pytest -q tests/test_workitems_api.py tests/test_live_agent_proxy.py tests/test_task_process.py tests/test_cost_routing.py tests/test_workers.py` (all pass).
   - `apps/backend/cfactory/routes_workitems.py`: replace `{correlation_key}` with `{correlation_key:path}` in the six decorators at lines 100 (`/api/tasks/{correlation_key}/worker-progress`), 116 (`/api/tasks/{correlation_key}/cost-routing`), 149 (`/api/workitems/{correlation_key}`), 160 (`…/timeline`), 171 (`…/process`) and 189 (`…/evidence/{kind}/{name}`). Change only the decorator strings; the function parameters stay `correlation_key: str`.
   - Same file: cut the three contiguous functions `get_workitem`, `get_timeline` and `get_process` (decorator at line 149 to the end of `get_process` at line 186) and paste them, bodies unchanged, at the end of the file after `get_evidence_media`, in the order `get_timeline`, `get_process`, `get_workitem`. The resulting decorator order is evidence, timeline, process, bare detail.
   - Put this comment directly above the evidence decorator: `# Order matters with the path converter (#603): evidence first (a file may be named "timeline" or "process"), bare detail last.` Put this comment directly above the bare detail decorator: `# Keep last: the path converter also matches every /api/workitems/<key>/<suffix> route above (#603).`
   - `apps/backend/cfactory/routes_live_agents.py:58`: `@router.websocket("/api/live-agents/{correlation_key:path}/ws")`. Do not touch `/api/live-agents` at line 24.
   - Self-check: `grep -c 'correlation_key:path' apps/backend/cfactory/routes_workitems.py` prints 6, `grep -c 'correlation_key}' apps/backend/cfactory/routes_workitems.py apps/backend/cfactory/routes_live_agents.py` prints 0 for both files, and `grep -n '@router.get("/api/workitems/' apps/backend/cfactory/routes_workitems.py` lists evidence, timeline, process, bare detail in that order.
   Commit step 1 on its own before step 2 starts (`fix(api): accept correlation keys with a slash in work-item routes (#603)`); the red checks in `## Tests` restore files from `HEAD`.
   Deps: none
   Traps: The order is the fix. With the bare route first, `/api/workitems/100/timeline` returns 404 `no work item for '100/timeline'`; with evidence after timeline, `/api/workitems/100/evidence/screenshots/timeline` reaches `get_timeline` with key `100/evidence/screenshots` (both confirmed in a scratch copy). Do not reformat or reorder anything else in the file: other teams edit it in this wave. The ruff and mypy ratchets in `code-quality.yml` count violations per changed file against the base, so add no new violation.

2. **Regression tests.** → verify by `PYTHONPATH=apps/backend $PY -m pytest -q tests/test_workitems_api.py tests/test_live_agent_proxy.py` (all pass), plus the two red checks in `## Tests`.
   - `tests/test_workitems_api.py`, appended at the end. Use the file's `_post(client, key, service, status)` helper and the `client` fixture from `tests/conftest.py`. Request the key as `o%2Fr%235` in the URL and post it as `"o/r#5"`. Add:
     - `test_slash_key_detail_timeline_process`: post `("o/r#5", "aifactory", "coding")`. `GET /api/workitems/o%2Fr%235` → 200 and `correlation_key == "o/r#5"`. `GET …/o%2Fr%235/timeline` → 200, `correlation_key == "o/r#5"` and `event_count == 1`. For the process call, first set `client.app.dependency_overrides[adapters_dep] = lambda: []` (import `adapters_dep` from `cfactory.app`): the `client` fixture overrides only the store, and the default AIFactory adapter would make a network request. Then `GET …/o%2Fr%235/process` → 200 with `correlation_key == "o/r#5"` and `task_id == "aifactory-t"` (the id `_post` seeds). Assert `task_id`, because a missing work item also returns 200 and echoes the key.
     - `test_slash_key_task_routes`: same post. `GET /api/tasks/o%2Fr%235/worker-progress` → 200 with `correlation_key == "o/r#5"`. `GET /api/tasks/o%2Fr%235/cost-routing` → 200 with `correlation_key == "o/r#5"` (this route returns 404 for an unknown key, so 200 proves the key arrived whole).
     - `test_slash_key_evidence_reaches_handler`: post `("o/r#5", "tfactory", "passed")`; set `client.app.dependency_overrides[adapters_dep] = lambda: []`; `GET /api/workitems/o%2Fr%235/evidence/screenshots/a.png` → 503 with detail `tfactory adapter unavailable`. That status is only reachable after the handler found the work item and its TFactory task id, so it proves both the route and the key. The same URL with key `nope%2Fr%235` → 404 with detail `no tfactory spec for work item`.
     - `test_evidence_named_like_a_suffix_route_not_swallowed`: post `("100", "tfactory", "passed")` and `("o/r#5", "tfactory", "passed")`; override `adapters_dep` with `lambda: []`; `GET /api/workitems/100/evidence/screenshots/timeline`, `GET /api/workitems/100/evidence/videos/process` and `GET /api/workitems/o%2Fr%235/evidence/screenshots/timeline` → each 503 with detail `tfactory adapter unavailable` (timeline or process would answer 404 or 200).
     - `test_plain_key_suffix_routes_not_swallowed`: post `("100", "aifactory", "coding")`; `GET /api/workitems/100/timeline` → 200 with `event_count == 1` and `correlation_key == "100"`; `GET /api/workitems/100` → 200.
     - `test_slash_key_decoded_form`: post `"o/r#5"`; `GET /api/workitems/o/r%235/timeline` → 200 with `correlation_key == "o/r#5"`.
   - `tests/test_live_agent_proxy.py`, after `test_proxy_streams_pane_bytes_and_drops_control_frame` (line 120): `test_proxy_accepts_slash_key`. Build `_ai(tasks=[{"id": "spec-001", "status": "coding", "correlation_key": "o/r#5"}])`, `_client(adapter, [CONNECTED, PANE])`, connect to `/api/live-agents/o%2Fr%235/ws` and assert `ws.receive_bytes() == PANE`.
   Deps: 1
   Traps: Never write a raw `#` in a test URL: the client treats it as a fragment and the server sees only `o/r`. `tests/` has no package-relative imports for helpers; keep the new tests in the two existing files so `uncollected-tests-allowlist.toml` and the test-collection gate are not involved. Match the style of the surrounding tests; no new fixtures.

3. **Contract, full checks and PR (team lead).** → verify by the commands in `## Tests`, all passing.
   - Run `PYTHONPATH=apps/backend $PY scripts/dump_api_contract.py --check`. Expected: `apps/frontend-web/src/api-contract.json is up to date with the backend.` Only if it reports drift: run it without `--check`, confirm the diff holds nothing but this change, commit the file, and record it under `## Deviations`.
   - Run the full backend suite and the lint commands in `## Tests`.
   - Confirm `git diff --name-only origin/dev...HEAD` lists only paths in `files:` and that `openapi.yaml` is unchanged.
   - Fill `## Evidence`, push, and open a PR to `dev` with `Closes #603` that links the intent, spec and plan and says who did which step. Do not merge.
   Deps: 1, 2
   Traps: Commit with `git commit -s` and the wave's two trailers. Never skip hooks. `gh` watch commands need `--interval 60`. If a shared CI failure (for example a base-image CVE) hits every PR, stop and report blocked. No cluster, Argo or factory-gitops action.

## Post-merge

1. Nothing on `dev`. Only `main` deploys; the change goes live with the next `dev` → `main` promotion, which the owner runs.
2. After that release, AIFactory may carry issue keys in `GET /api/tasks` (its own follow-up to AIFactory#2272; not this PR).

## Tests

- Touched and neighbouring tests: `PYTHONPATH=apps/backend $PY -m pytest -q tests/test_workitems_api.py tests/test_live_agent_proxy.py tests/test_task_process.py tests/test_tenant_scoping.py tests/test_token_gated_api.py tests/test_cost_routing.py tests/test_workers.py` → all pass (131 passed before the new tests).
- Full gate, as CI runs it: `PYTHONPATH=apps/backend $PY -m pytest -q` → all pass.
- Red check for the fix: with step 2's tests in place, `git stash` is not allowed here, so check out the two route files from the base instead: `git checkout origin/dev -- apps/backend/cfactory/routes_workitems.py apps/backend/cfactory/routes_live_agents.py`, run `PYTHONPATH=apps/backend $PY -m pytest -q tests/test_workitems_api.py tests/test_live_agent_proxy.py -k "slash"` → the slash tests fail with 404 (and the WebSocket test fails to connect). Then restore: `git checkout HEAD -- apps/backend/cfactory/routes_workitems.py apps/backend/cfactory/routes_live_agents.py`. Do this only after step 1 is committed.
- Red check for the order: temporarily move `get_workitem` back above `get_timeline`, run `-k "not_swallowed or slash"` → `test_plain_key_suffix_routes_not_swallowed` fails with 404; restore with `git checkout HEAD -- apps/backend/cfactory/routes_workitems.py`. Then temporarily move `get_evidence_media` below `get_process` → `test_evidence_named_like_a_suffix_route_not_swallowed` fails; restore the same way.
- Contract: `PYTHONPATH=apps/backend $PY scripts/dump_api_contract.py --check` → up to date.
- Lint, as `code-quality.yml` runs it: `ruff format --check --config ruff.toml apps/backend/cfactory scripts`, `python scripts/ratchet_lint.py --base origin/dev --package apps/backend/cfactory --package scripts`, and the same with `--tool mypy` → no new violations. If ruff or mypy is not installed locally, say so in `## Evidence` and rely on CI.
- Frontend: no frontend file changes. CI runs `Frontend typecheck + build` and the `apiContract` vitest test; run `npm test -- apiContract` in `apps/frontend-web` locally only if `node_modules` is already installed.

## Rollback

Revert the PR's merge commit on `dev`. No data, schema, configuration or client change is involved, so nothing else needs undoing.

## Draft review

Codex plan review (`codex exec --sandbox read-only`, 2026-12-05), round 1: NOT READY, three findings. Review output is advice, not approval.

- F1 [blocker] CONFIRMED: with the draft's order, timeline and process intercept an evidence request whose file name is `timeline` or `process`. Reproduced in a scratch copy. Fixed: evidence is declared first (spec decision 1 revised and re-approved), with `test_evidence_named_like_a_suffix_route_not_swallowed` and a second order red check.
- F2 [blocker] CONFIRMED as a fact, not fixed: `/api/workitems/` and `/api/workitems/100/timeline/` change from 307 to 404, because the bare route now matches them. Reproduced. Accepted as a behaviour change and recorded in the spec's risks: no caller in this repository uses a trailing slash, a key never ends in `/`, and keeping the redirect needs a redirect branch and a second return type in `get_workitem`. The owner can ask for the redirect branch in diff review.
- F3 [medium] CONFIRMED: the process test in the draft could reach the default AIFactory adapter over the network, and a missing item also returns 200. Fixed: the adapter override is unconditional and the test asserts `task_id`.

Also confirmed by the reviewer: bare detail last fixes the plain-key timeline match; encoded and decoded slash forms reach the same handler; the WebSocket path matches; the OpenAPI path and method map is unchanged.

Round 2: NOT READY, one finding; all round 1 fixes and the routing, WebSocket-match and OpenAPI claims CONFIRMED. The reviewer could not run the end-to-end checks in its sandbox (its pane-stream probe timed out), so the 131-pass baseline and the contract check stay UNVERIFIED by it; the planner ran both in a scratch copy.

- F1 [blocker] CONFIRMED: the draft handed step 3 (checks, push, PR) to a worker. Fixed: step 3 stays with the team lead and is removed from `coders:`; step 1's commit before the red checks is now explicit.

Two rounds is the limit for this wave. The plan was approved unseen under the owner's rule for this wave after these fixes; F2 of round 1 remains an accepted, recorded behaviour change.

## Deviations

- Step 1: the comment above the evidence decorator is wrapped over two lines, with the same words. On one line it is 127 characters, and the blocking `ruff check` job fails with E501 (limit 100).

## Evidence

- Neighbouring tests (workitems, live agent proxy, task process, tenant scoping, token gate, cost routing, workers): 138 passed, exit 0.
- Red check for the fix (route files from origin/dev, `-k slash`): 5 failed (404 / WebSocket connect); restored, 17 passed.
- `dump_api_contract.py --check`: up to date. `ruff format --check`: 72 files formatted. `ruff check`: passed. Ruff and mypy ratchets: no new violations.
- Order red check 1 (`get_workitem` moved above `get_timeline`, `-k "not_swallowed or slash"`): 3 failed, including `test_plain_key_suffix_routes_not_swallowed` (404) and `test_slash_key_detail_timeline_process`; restored, 6 passed.
- Order red check 2 (`get_evidence_media` moved below `get_process`): 1 failed, `test_evidence_named_like_a_suffix_route_not_swallowed`; restored, 6 passed. Both run by the manager.
- Full `pytest -q` is left to CI.

## Review triage

None yet.
