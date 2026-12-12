# Integration plan: the web app and everything behind it

**Feature plan:** docs/plans/2026-12-10-runs-dashboard-react.feature.md (approved; try-out approved 2026-12-11)
**Prototype:** .superlite/sandboxes/runs-dashboard-react/runs-dashboard-react/web (204 tests, Playwright 22/22)
**Branch:** superlite/sessions/runs-dashboard-react-int (worktree .claude/worktrees/runs-dashboard-react-int)

## What this build does

It turns the prototype into the real product. The Python server gains the data and endpoints the prototype faked. The Next.js app moves into `web/`, talking to the real server instead of its fake route handlers. Every acceptance check (1–22) in the feature plan is the target. No fake, stub or seed from the prototype is copied into the real code.

**The contract between the two halves is the prototype itself:** `web/lib/types.ts` and the `web/lib/api*.ts` clients fix every `/web/api/*` path and JSON shape. The Python side is built to match them, so the web port and the backend run in parallel.

## What research found (gaps the prototype hid)

| Area | Today in the real server | What this build adds |
|---|---|---|
| Run access | `get_run` = owner or admin only, at 20 call sites (REST, SSE, files, MCP) | view / edit / owner levels, `run_shares`; each call site states its level; default stays owner-or-admin, so a missed site fails closed |
| Credit | commits authored as `superlite <superlite@localhost>` (worker.py:24, gitops.py:14); give overwrites `owner` | `tasks.started_by`; the starter's **login email** is the git author and the factory is the committer; a `Started-by:` trailer in the commit message; runs need an account email to start |
| Cost and tokens | no driver reads cost; Claude's final `result` line carries it but is ignored (drivers/claude.py:67) | every agent with a key gets cost: Claude's reported cost is used as is; Codex, Gemini and Cursor runs record their token usage per model, priced from a **model price table** (seeded with current list prices, editable by operators on Setup). An agent that reports no usage shows "—" with the reason |
| Migrations | one try/except ALTER; no version table | a `meta` table, add-column-if-missing, a backup to `$SLCLOUD_DATA/backups/` before the first migration of a new version |
| Repos | caches are hashed dirs, so the URL can't be recovered; no list | a `repos` table (manual adds plus every repo a run used), with access checks via `git ls-remote` and a dry-run push |
| Keys | vault has set/get/list, no delete; a missing key fails the run | delete; a **factory token** table (operators only); precedence at run start: workspace key, then factory token |
| Webhooks | create only (admin) | list, test, remove |
| Lessons | the list shows approved ones only | admins also see held and withdrawn |
| Plan reader | plan files are listed by path; their text is only reachable over MCP | `/web/api/runs/<ref>/plan` returns the markdown at the plan-gate commit, masked and size-capped |
| Members | lock only; no unlock or remove; invites can't be cancelled | unlock, remove (runs move to the admin, starter kept), cancel invite, role change |
| Operator | no server-wide role at all | `operators` table, `slcloud operator add <handle>`, the operator API and an `audit` table |
| Analytics | nothing stored | `run_metrics` written at each run's end and backfilled once; `/api/analytics` and `/web/api/analytics` |

## The build, in three plans

One plan per subsystem, each under the size cap. Plans 1 and 3 start together. Plan 2 starts when plan 1's migration task is checkpointed.

**Plan 1: core backend (about 8 tasks)**
1. Migrations: `meta`, the backup-before-migrate, all new tables and columns (`run_shares`, `run_metrics`, `audit`, `repos`, `factory_tokens`, `operators`, `tasks.started_by` backfilled from `owner`, workspace soft-delete columns, `members.removed`, `invites.created`).
2. `get_run(need=)` + shares + `started_by`; give keeps the starter and clears shares; every call site states its level.
3. `team_runs`, `view_run`, delete a finished run.
4. SSE: a workspace status stream, plus cookie twins of the run stream and nudge.
5. `web_api.py` auth and admin: me, sign-in, register, sign-out (JSON over `accounts.py`, same lockout and Origin rules), tokens, members (lock, unlock, remove, role), invites (list, create, cancel).
6. `web_api.py` runs: list, detail, approve/respond/cancel/nudge, shares, plan markdown, files, bundle, give, new run (`Engine.submit`).
7. `app.py` + `webproxy.py` + `config.py`: routing, security headers, the 502 fallback; removing the old HTML handlers.
8. Rewriting the HTML tests against JSON; regression check that cookies never open `/api` and bearer never opens `/web/api`.

**Plan 2: product backend (about 8 tasks)**
1. Repos: table, list, add with access check, re-check, remove (refused while runs are live).
2. Keys: vault delete; factory tokens (encrypted with the master key, operators only); key-then-token precedence in `worker.py`.
3. Webhooks list, test and remove; lessons for admins.
4. Operator core: `operators` + `audit`, the CLI, workspaces list and create.
5. Operator management: soft delete, undo and a purge job after 30 days; cross-workspace members and roles; grant and revoke with the last-operator guard.
6. Credit in git: starter as author, factory as committer, a `Started-by:` trailer, and the branch text.
7. Metrics:
   - Usage capture in every driver (Claude's reported cost; Codex, Gemini and Cursor token counts per model).
   - A `model_prices` table with operator editing on Setup, and cost = tokens × price when the agent reports no cost.
   - The `run_metrics` row is written at the terminal transition; a one-time backfill.
8. Analytics: one query function behind `/api/analytics` (bearer) and `/web/api/analytics` (cookie): group_by, CSV, `since` cursor, role scope.

**Plan 3: web app and shipping (about 7 tasks)**
1. Port `web/` from the prototype: pages, components, clients, tests. Delete every fake route handler, the fake store and the seeds. Point the clients at the real `/web/api`.
2. Next middleware for the sign-in redirect, and a server-side `me`.
3. `Dockerfile.web` (standalone output, non-root, pinned Node), the compose `web` service, the Podman override, `.dockerignore`.
4. CI: a node job (npm ci, typecheck, vitest, `next build`, image build); `test_packaging.py` learns the `web` service.
5. Seam check (slow): the real Next build behind `_Front`; streaming, headers, the 502 when web is down, and `/api` and `/mcp` never forwarded.
6. End-to-end: my Playwright walkthrough, rerun against the real stack with a real database and a fake agent.
7. README: the web app, the operator CLI, backups and the master-key warning.

Then come an **Opus security review** of shares, the operator role, keys and tokens, and deletes; the final review; and the redeploy check (22) on the local Podman stack before I report done.

## Decisions you can change

- **Decided: cost for every model.**
  - Any agent whose key is added (workspace model key or factory token) gets cost tracking: Claude from its own reported cost, the others from token usage × the model price table.
  - Settings → Model keys shows "cost tracked" per provider.
  - If an agent version prints no usage, its runs show "—" with the reason, and the plan's end-to-end check covers one run per agent.
- **Repo list:** the list = repos added by hand + every repo a run has used, backfilled from `tasks.repo`. (Recommended.)
- **Decided: the git author is the starter's login email** (the email on their account, set from their invite).
  - No made-up fallback address.
  - A member without an email is asked to add one in Settings → Account, and **New run** is disabled for them until they do.
  - Admins can set it on /members.
- **Old HTML pages** are removed, not kept side by side.
- **Run the whole test suite at finish?** No: the affected tests plus the slow seam and e2e checks. (Default.)

## Risks

- **Size:** about 23 tasks, likely 1–2 hours of wall time with parallel agents.
- **Shared files:** `api.py`, `worker.py` and `store.py` are touched by several tasks. The plans serialize those tasks (the migration first; a worker task waits on its producer).
- **Security-sensitive work:** the operator role, factory tokens and deletes get the Opus review before merge.
- **Nothing is pushed or merged without your yes.**
