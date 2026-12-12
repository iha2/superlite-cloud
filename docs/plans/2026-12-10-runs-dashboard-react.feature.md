# Feature plan: runs dashboard and Next.js web app

**Session:** `superlite/sessions/runs-dashboard-react` · **Orchestrator:** human · **Full suite:** no (affected tests only)

## Goal

Signed-in members open the server's live URL and see what is running. They get two views: **Team** (every run in the workspace) and **Mine** (only their own runs). The dashboard is the page you land on after signing in, and it stays one click away on every page.

Owners can also **share a run** with a teammate as **view** (full detail and live feed) or **edit** (also nudge, approve or answer, cancel). Shares work everywhere: web, terminal and MCP.

The other web pages (sign-in, register, tokens, members and invites, setup) are rebuilt in the same **Next.js** app (App Router, React 19, running as its own server) with Meta's **Astryx** design system (`@astryxdesign/core`, StyleX), so the whole web front looks and works as one product.

It is for every member of a workspace: admins and members, on desktop browsers.

## What changes

**Screens** (one Next.js app, reached through the server's URL, same URLs as today):

| URL | Screen |
|---|---|
| `/` | Goes to `/runs` with a session, `/signin` without one |
| `/signin` | Sign-in form (handle, password) |
| `/register?code=…` | Invite redemption (shows handle and email, sets a password). The link format is unchanged |
| `/runs` | **New.** Runs dashboard with Team / Mine / Shared with me tabs. A table of name, owner handle, repo, status (badge), what it is doing now, agent, started and updated. It updates live over one SSE stream for the workspace |
| `/runs/<name>` | **New.** One run. A teammate's run shows a summary only (status, step, owner, repo, times). Your own run, a run shared with you, or any run for an admin shows the plan, result fetch command and the live event feed. Under the feed is a **nudge box**: type text while you watch it stream. **Approve** appears when the run waits on a plan, with an answer box when it waits on a question. **Cancel** while it is live. The nudge, approve, answer and cancel controls need edit access. The owner and admins also see a **Sharing** panel: add a teammate as view or edit, change their level, remove them |
| `/tokens` | Your tokens: list, create (the token is shown once), revoke |
| `/members` | Admin: members, lock, invite |
| `/setup` | Agent CLIs, provider keys (masked), connect command |
| `/settings` | **New.** Your settings: Appearance (Light / Dark / System theme, saved in this browser) and Account (handle, email, role, workspace). Reached from the user menu on your handle in the top-right corner, which also has Sign out |

The app shell has a top or side nav (Runs, Tokens, Members for admins, Setup), your handle, and sign out.

**Endpoints.** New session-cookie JSON endpoints that only the web app uses, under `/web/api/*`, with the same Origin check on every write (sign-in, tokens, members, invites, keys, approve/respond, nudge, cancel). Run shares: `GET/PUT/DELETE /web/api/runs/<ref>/shares[/<handle>]`, for the owner or an admin. Two SSE streams: the existing per-run stream reached by cookie, and a workspace stream of status changes only, built from the same generator. Every existing `/api/*`, `/mcp` route, bearer auth, `?all=1` and SSE format stays as it is. The one difference is that the run gate behind them now also admits members a run is shared with, at their level. So `/superlite:watch chris/login_fix`, nudge and approve work from a teammate's terminal.

**Build and run.** A `web/` folder holds the Next.js app (App Router, TypeScript, React 19, Astryx with StyleX through its Next.js setup, `output: 'standalone'`). It runs as a new `web` service in `compose.yaml` (`Dockerfile.web`, Node 22, versions pinned), on the internal network only.

The Python server stays the **one front door** on `:8787`. `/api/*`, `/mcp`, `/web/api/*` and SSE are served by Python as today. Page paths and `/_next/*` are forwarded to the Next.js service (`SLCLOUD_WEB_URL`, default `http://web:3000`) by a small streaming proxy in `_Front`. So the CLI's `SUPERLITE_CLOUD_URL`, Caddy and the cookie origin don't change.

Next.js renders on the server: its middleware and server components read the `sid` cookie and call `SLCLOUD_INTERNAL_URL/web/api/me` server-to-server, redirecting to `/signin` before any page HTML is sent. The browser calls `/web/api/*` and the SSE streams on the same origin, straight to Python.

```text
browser ──► :8787 Python _Front ──┬─► /api/*, /mcp, /web/api/* (JSON + SSE)   Python
                                  └─► /, /signin, /runs…, /_next/*  ──proxy──► web:3000 Next.js
                                                                               │ SSR: GET /web/api/me
                                                                               └──► server:8787 (internal)
```

## Screens (sketch)

These are rough layouts. The prototype decides nav placement, density and colors.

**Sign-in** `/signin` and **register** `/register?code=…`

```text
+------------------------------------------+  +------------------------------------------+
|             (logo) superlite cloud       |  |             (logo) superlite cloud       |
|                                          |  |   You're invited as  chris               |
|   Handle    [ chris                 ]    |  |   Email              chris@example.com   |
|   Password  [ ••••••••••••          ]    |  |   Password  [ ••••••••••••          ]    |
|                                          |  |             at least 12 characters       |
|   ( Sign in )                            |  |   ( Create account )                     |
|                                          |  |                                          |
|   ! Wrong handle or password             |  |   ! Invite expired or already used       |
+------------------------------------------+  +------------------------------------------+
```

**App shell + runs dashboard** `/runs`: the landing page after sign-in

```text
+--------------------------------------------------------------------------------------+
| (logo) superlite cloud    Runs   Tokens   Members*   Setup            chris v [Sign out]|
+--------------------------------------------------------------------------------------+
|  Runs                                                               ● live           |
|  [ Team (7) ] [ Mine (2) ] [ Shared (1) ]                      Filter: [ all statuses v ]       |
|  +--------------+--------+-----------------+-----------+---------------------+-------+
|  | Run          | Owner  | Repo            | Status    | Doing               | Upd.  |
|  +--------------+--------+-----------------+-----------+---------------------+-------+
|  | login_fix    | chris  | iha2/superlite  | (running) | T3 tests: pytest -q | 4s    |
|  | docs_site    | pat    | iha2/sl-cloud   | (waiting) | plan ready          | 1m    |
|  | cache_bug    | sam    | iha2/superlite  | (queued)  | -                   | 2m    |
|  | csv_export   | chris  | iha2/sl-cloud   | (done)    | branch pushed       | 1h    |
|  | flaky_ci     | pat    | iha2/superlite  | (failed)  | tests timed out     | 3h    |
|  +--------------+--------+-----------------+-----------+---------------------+-------+
|  Rows open the run. Status badges update live; new runs appear at the top.           |
+--------------------------------------------------------------------------------------+
  * Members shows only for admins.
```

**Your own run** `/runs/login_fix` (or any run, for an admin)

```text
+--------------------------------------------------------------------------------------+
| (logo) superlite cloud    Runs   Tokens   Members*   Setup            chris v [Sign out]|
+--------------------------------------------------------------------------------------+
|  < Runs   login_fix   (waiting: plan)          iha2/superlite · claude · human orch. |
|                                                          [ Approve ]   [ Cancel ]    |
|  +----------------------------- Plan ---------------------------------------------+  |
|  | docs/plans/2026-12-11-login-fix.review.md  (3 tasks, est. 9 min)        [open]  |  |
|  +---------------------------------------------------------------------------------+  |
|  +----------------------------- Live feed (● streaming) --------------------------+  |
|  | 10:42:01  status   queued -> running                                          |  |
|  | 10:42:07  T1 tool  Read src/slcloud/webauth.py                                |  |
|  | 10:42:15  T1 text  The redirect drops the next= param when ...                |  |
|  | 10:43:02  nudge    chris: run the tests first                                 |  |
|  | 10:43:40  status   running -> waiting (plan)                                  |  |
|  +---------------------------------------------------------------------------------+  |
|  Nudge  [ type a nudge while you watch...                              ] ( Send )    |
|                                                                                      |
|  When waiting on a question, the box becomes:                                         |
|  Answer [ Which DB, sqlite or postgres? -> sqlite                      ] ( Answer )  |
|  When done:  Result  git fetch origin superlite/sessions/login-fix          [copy]   |
|                                                                                      |
|  +----------------------------- Sharing (owner and admins) -----------------------+  |
|  | pat    [ edit v ]  [ Remove ]                                                  |  |
|  | sam    [ view v ]  [ Remove ]                                                  |  |
|  | Add  [ handle      ]  [ view v ]  ( Share )                                    |  |
|  +---------------------------------------------------------------------------------+  |
+--------------------------------------------------------------------------------------+
```

**A run shared with you as view** looks like your own run, without the nudge, approve, answer and cancel controls or the Sharing panel. **Edit** adds the controls back, but not Sharing.

**A teammate's run that isn't shared with you** `/runs/docs_site`: summary only, with no actions

```text
+--------------------------------------------------------------------------------------+
|  < Runs   docs_site   (waiting)                      owner pat · iha2/sl-cloud       |
|  +---------------------------------------------------------------------------------+  |
|  | Status    waiting (plan)          Agent    claude                               |  |
|  | Step      plan ready              Started  10:31  ·  Updated 10:40              |  |
|  +---------------------------------------------------------------------------------+  |
|  Only pat, people pat shares it with, or an admin can see this run's prompt, plan and feed.                       |
+--------------------------------------------------------------------------------------+
```

**Tokens** `/tokens`

```text
+--------------------------------------------------------------------------------------+
|  Tokens                                                                              |
|  Name [ laptop                         ]  ( Create token )                           |
|  +-- New token: shown once, copy it now --------------------------------- [copy] --+ |
|  | SUPERLITE_CLOUD_URL=https://cloud.example.com                                    | |
|  | SUPERLITE_CLOUD_TOKEN=slc_4f9c...e21a                                            | |
|  +----------------------------------------------------------------------------------+ |
|  +------------+---------------------+---------------------+-------------+            |
|  | Name       | Created             | Last used           |             |            |
|  +------------+---------------------+---------------------+-------------+            |
|  | laptop     | 2026-12-11 10:50    | never               | [ Revoke ]  |            |
|  | ci         | 2026-11-30 09:12    | 2026-12-11 10:41    | [ Revoke ]  |            |
|  +------------+---------------------+---------------------+-------------+            |
+--------------------------------------------------------------------------------------+
```

**Members** `/members` (admins only)

```text
+--------------------------------------------------------------------------------------+
|  Members                                         Invite  [ handle ] ( Create invite ) |
|  +-- Invite link: send it to them (valid 7 days) ------------------------ [copy] --+ |
|  | https://cloud.example.com/register?code=Qm9...                                   | |
|  +----------------------------------------------------------------------------------+ |
|  +--------+--------------------+--------+----------+--------------+                  |
|  | Handle | Email              | Role   | State    |              |                  |
|  +--------+--------------------+--------+----------+--------------+                  |
|  | chris  | chris@example.com  | admin  | active   |              |                  |
|  | pat    | pat@example.com    | member | active   | [ Lock ]     |                  |
|  | sam    | sam@example.com    | member | locked   |              |                  |
|  +--------+--------------------+--------+----------+--------------+                  |
+--------------------------------------------------------------------------------------+
```

**Setup** `/setup`

```text
+--------------------------------------------------------------------------------------+
|  Setup                                                                               |
|  Agents                         Provider keys (admins can save)                      |
|  +--------+---------+-------+   +-----------+------------+----------------------+    |
|  | claude | 2.4.1   | ( ok )|   | anthropic | ****a1b2   | [ new key  ] (Save)  |    |
|  | codex  | 0.9.0   | ( ok )|   | openai    | not set    | [ new key  ] (Save)  |    |
|  | gemini | missing | (  - )|   +-----------+------------+----------------------+    |
|  +--------+---------+-------+                                                        |
|  Connect your terminal                                                               |
|  [ claude v ]   superlite-cli cloud login --url https://cloud.example.com   [copy]   |
+--------------------------------------------------------------------------------------+
```

### Screens added at try-out

**Nav and user menu** (the shell on every page; Members shows for admins, Operator for operators)

```text
+--------------------------------------------------------------------------------------+
| (logo) superlite cloud  Runs  Repos  Insights  Tokens  Setup  Members*  Operator** [chris v]|
+-------------------------------------------------------------------------------+------+
                                                                                | Settings |
                                                                                | Sign out |
                                                                                +----------+
  On a narrow window the links fold into a [=] menu button on the left.
```

**Start a run** `/runs/new` (from the **+ New run** button at the top right of `/runs`)

```text
+--------------------------------------------------------------------------------------+
|  < Runs   New run                                                                    |
|                                                                                      |
|  Repo          [ iha2/superlite-cloud                                  v ]           |
|                  recent: iha2/superlite · iha2/superlite-cloud · paste a git URL     |
|  Base branch   [ main                    ]   Agent [ claude v ]                      |
|  Name          [ login_fix               ]   (optional; picked for you if empty)     |
|  Who approves the plan?   (•) Human: I approve the plan   ( ) AI: hands off          |
|                                                                                      |
|  Prompt                                              [ Write ] [ Preview ]           |
|  +--------------------------------------------------------------------------------+  |
|  | Fix the login redirect: after sign-in the `next=` param is dropped …           |  |
|  |                                                                                |  |
|  +--------------------------------------------------------------------------------+  |
|  Secrets you paste here are visible to anyone the run is shared with.                |
|                                                              ( Cancel ) ( Start run )|
+--------------------------------------------------------------------------------------+
```

**Run page: Give and Files** (owner or admin; Files for anyone with view access or more)

```text
+--------------------------------------------------------------------------------------+
|  < Runs   csv_export  [done]                 iha2/sl-cloud · claude   [ Give… ]      |
|  [ Overview ]  [ Plan ]  [ Files (4) ]  [ Feed ]  [ Sharing ]                        |
|  +-- Files ------------------------------------------------------------------------+ |
|  | src/slcloud/export.py            +84  -3    |  @@ -12,6 +12,9 @@                 | |
|  | src/slcloud/api.py               +12  -1  < |   def export(rows):                | |
|  | tests/test_export.py             +61  -0    | +     writer = csv.writer(buf)     | |
|  | README.md                         +5  -0    | +     for r in rows: …             | |
|  +---------------------------------------------+------------------------------------+ |
|  Result  git fetch origin superlite/sessions/csv-export        [copy]  [ Bundle ↓ ]   |
+--------------------------------------------------------------------------------------+

  Give… dialog:
  +------------------------------------------+
  | Give csv_export to                       |
  | [ pat (pat@example.com)            v ]   |
  | They become the owner. Shares are        |
  | cleared.          ( Cancel ) ( Give )    |
  +------------------------------------------+
```

**Settings** `/settings` (Appearance and Account for everyone; Model keys editable and Webhooks for admins)

```text
+--------------------------------------------------------------------------------------+
|  Settings                                                                            |
|  [ Appearance ] [ Account ] [ Model keys ] [ Webhooks* ]                             |
|                                                                                      |
|  Appearance   Theme  ( Light | Dark | System )                                       |
|  Account      chris · chris@example.com · admin · workspace demo                     |
|                                                                                      |
|  Model keys (shared by the whole workspace)                                          |
|  +-------------+----------------+-----------------------------+------------------+   |
|  | Provider    | Used by        | Key                         |                  |   |
|  +-------------+----------------+-----------------------------+------------------+   |
|  | Anthropic   | claude         | ****a1b2  ✓ tested 2d ago   | [ Replace ]      |   |
|  | OpenAI      | codex          | not set                     | [ Add key ]      |   |
|  | Google      | gemini         | not set                     | [ Add key ]      |   |
|  | Cursor      | cursor         | ****9f0c                    | [ Replace ]      |   |
|  +-------------+----------------+-----------------------------+------------------+   |
|  Add key: [ sk-…                      ]  ( Test and save )   ! key rejected: 401     |
|  Members see "set / not set" only.                                                   |
|                                                                                      |
|  Webhooks (admins)                                                                   |
|  +--------------------------------+-------------------------+--------+-----------+   |
|  | URL                            | Events                  | Last   |           |   |
|  +--------------------------------+-------------------------+--------+-----------+   |
|  | https://hooks.slack.com/…/T01  | waiting, done, failed   | 200 1h | [Test][x] |   |
|  +--------------------------------+-------------------------+--------+-----------+   |
|  URL [ https://…              ]  Secret [ •••••• ]  [x] started [x] waiting          |
|  [x] done  [x] failed      ( Add webhook )                                           |
+--------------------------------------------------------------------------------------+
```

**Insights** `/insights` (lessons and stats; approve and withdraw for admins)

```text
+--------------------------------------------------------------------------------------+
|  Insights                                       Range [ last 30 days v ]             |
|  +-- Stats ---------------------------------------------------------------------+   |
|  |  Runs 42   Done 35   Failed 4   Cancelled 3   Median time 11m   Cost $38.20  |   |
|  |  Agent    Runs  Done  Median  Cost       Tier    Tasks  First-pass  Avg min  |   |
|  |  claude    30    26    10m   $31.0       haiku     88     91%        1.9     |   |
|  |  codex      9     7    14m    $5.9       sonnet   141     84%        3.6     |   |
|  |  gemini     3     2    12m    $1.3       opus       9     78%        7.2     |   |
|  +-------------------------------------------------------------------------------+   |
|  +-- Lessons -------------------------------------------------------------------+   |
|  | [pending]  "Run the Podman override when testing compose"   from login_fix   |   |
|  |            proposed by superlite · 2d ago        ( Approve ) ( Withdraw )    |   |
|  | [active]   "Never build in web/ while next dev runs"        from runs_ui     |   |
|  |            approved by chris · 1h ago                         ( Withdraw )   |   |
|  +-------------------------------------------------------------------------------+   |
+--------------------------------------------------------------------------------------+
```

**Repos** `/repos`: the repos this workspace's factory works on (anyone can add; admins can remove)

```text
+--------------------------------------------------------------------------------------+
|  Repos                                                         ( + Add repo )        |
|  +---------------------------+---------+-----------+------------+-------------------+ |
|  | Repo                      | Default | Live runs | Last run   | Access            | |
|  +---------------------------+---------+-----------+------------+-------------------+ |
|  | iha2/superlite            | main    | 1 (●)     | 4m ago     | ✓ read · ✓ push   | |
|  | iha2/superlite-cloud      | main    | 2 (●●)    | just now   | ✓ read · ✓ push   | |
|  | acme/billing              | develop | 0         | 3d ago     | ✓ read · ✗ push   | |
|  | acme/private-api          | main    | 0         | never      | ✗ read: needs auth| |
|  +---------------------------+---------+-----------+------------+-------------------+ |
|  Rows open the repo: its runs (live and past), branches superlite pushed, and         |
|  [ New run here ] · admins: [ Re-check access ] [ Remove ]                            |
|                                                                                      |
|  Add repo dialog:                                                                    |
|  +----------------------------------------------------------+                        |
|  | Git URL  [ https://github.com/acme/billing.git       ]   |                        |
|  | ( Check access )   ✓ cloned · default branch develop     |                        |
|  |                    ✗ push refused: results come back as  |                        |
|  |                      a bundle instead of a branch        |                        |
|  |                                     ( Cancel ) ( Add )   |                        |
|  +----------------------------------------------------------+                        |
+--------------------------------------------------------------------------------------+
```

**Setup** `/setup`: agent tokens for the whole factory (operators edit; everyone else sees set / not set)

```text
+--------------------------------------------------------------------------------------+
|  Setup                                                                               |
|  +-- Agents on this factory ---------------------------------------------------------+|
|  | Agent   Version   Status        Factory token                                    ||
|  | claude  2.4.1     ✓ ready       ****x9Qa  set by chris · tested 1h ago [Replace] ||
|  | codex   0.9.0     ✗ no token    not set                                 [Add]    ||
|  | gemini  —         ✗ not installed                                                ||
|  +-----------------------------------------------------------------------------------+|
|  Add token for codex:  [ ••••••••••••••••••        ]  ( Test and save )              |
|    How to get one:  claude → `claude setup-token` · codex → `codex login --token`    |
|  Every workspace's runs use the factory token unless the workspace sets its own key  |
|  under Settings → Model keys, which wins.                                            |
|                                                                                      |
|  +-- Connect your terminal ---------------------------------------------------------+ |
|  | [ claude v ]  superlite-cli cloud login --url https://cloud.example.com  [copy]  | |
|  +----------------------------------------------------------------------------------+ |
+--------------------------------------------------------------------------------------+
```

**Operator console** `/operator` (operators only; anyone else gets a 404)

```text
+--------------------------------------------------------------------------------------+
|  Operator · all workspaces                                     ( + New workspace )   |
|  +------------+---------+---------+-------------+------------+---------------------+ |
|  | Workspace  | Members | Admins  | Live runs   | Runs (30d) | Created             | |
|  +------------+---------+---------+-------------+------------+---------------------+ |
|  | demo       |    3    | chris   |     2       |     42     | 2026-11-26          | |
|  | acme       |    5    | dana    |     0       |     17     | 2026-12-01          | |
|  +------------+---------+---------+-------------+------------+---------------------+ |
|  Operators: chris, pat        Grant [ handle@workspace ] ( Grant )   [ Revoke pat ]  |
|  The last operator can't be revoked. Every action here goes to the audit log.        |
|                                                                                      |
|  New workspace dialog:  Name [ acme ]  First admin [ dana@acme.com ]  ( Create )     |
|    -> Invite link for dana: https://cloud.example.com/register?code=…   [copy]       |
+--------------------------------------------------------------------------------------+

  /operator/acme (drill in)
+--------------------------------------------------------------------------------------+
|  < Operator   acme                                                                   |
|  [ Members ] [ Runs ] [ Audit ]                                                      |
|  Members: dana admin active [Lock][Make member] · lee member active [Lock][Make admin]|
|           ( Invite… )                                                                |
|  Runs:    same table as /runs (Team); rows open the run with full access             |
|  Audit:   10:42 chris granted operator to pat · 10:40 chris created workspace acme   |
+--------------------------------------------------------------------------------------+
```

## Acceptance checks

1. Open the live URL with no session: you land on `/signin`. Sign in: you land on `/runs`.
2. `/runs`, **Mine** tab: only your runs. **Team** tab: every run in the workspace with its owner's handle. This works for a plain member, not just an admin.
3. Start a cloud run from your terminal. It appears on `/runs` within about 2 seconds without a reload, and its status badge changes as it moves (queued, running, waiting, done). The page keeps one stream open the whole time.
4. Open one of your runs: the live feed shows events as they arrive, and the stream stays open through `waiting` until the run is done, failed or cancelled. Type a nudge in the box under the feed: it appears in the feed as a nudge event. Open a teammate's run: you see status and summary, but not their prompt, plan or event feed, and no action controls.
4a. On your own human-orchestrated run waiting on a plan, press **Approve**: it moves to queued and then running. On a question, type an answer and send it. Press **Cancel** on a live run: it ends as cancelled. A teammate (not an admin) gets a 404 from these endpoints.
5. `/tokens`: create a token, see `SUPERLITE_CLOUD_URL=` and `SUPERLITE_CLOUD_TOKEN=slc_…` once; reload, and the token value is gone; revoke it.
6. As an admin, `/members`: lock a member and create an invite; the invite link opens `/register?code=…`, and registering lands on `/runs`.
7. `/setup`: agents and masked keys show; saving a key works as an admin.
8. Sign out from any page returns to `/signin`, and `/runs` then sends you to sign-in.
9. `superlite-cli cloud` commands and MCP runs work exactly as before (`/superlite:runs`, `/superlite:watch`).
10. Everything renders in the Astryx theme, in light and dark mode. Status badges are square and centered in their column. The top nav (Runs, Tokens, Setup, Members) is visible and clickable at every window width.
11. **Plan reader.** Open a run that has a plan, with view access or more. Its plan files render as markdown (headings, lists, tables, code) in a Plan card, with one tab per file and an "Open full plan" view. While the run waits on a plan, the Approve bar sits right under the card. Raw HTML in a plan shows as text. Someone without access to the run sees no Plan card. Once the plan is approved and superlite writes the **machine plan** (the agent-format `docs/plans/<date>-<topic>.md` with its task graph), a "Machine plan" tab appears next to "Review plan" without a reload. Before approval, the card says it will appear after approval.

4b. **Sharing.** On your run, share it with pat as **view**. Pat sees it under **Shared with me**, with full detail and the live feed but no controls; pat's nudge, approve and cancel return 404 or 403. Change pat to **edit**: pat can now nudge, approve and cancel, from the web and from pat's terminal (`/superlite:watch chris/login_fix`, then a nudge). Pat cannot see Sharing, re-share or give the run. Remove pat: the run drops back to a summary for pat, and pat's open live feed closes within about 2 seconds. Give the run to sam: the existing shares are cleared.

### Added at try-out: the whole product from the web

The goal is to try out everything the server can do from the browser, not only from the terminal.

| URL | Screen |
|---|---|
| `/runs/new` (and a **New run** button on `/runs`) | **Start a run:** repo (a recent-repos list or a URL), base branch, agent, prompt (a markdown editor with preview) and orchestrator (Human: I approve the plan / AI). It does the same as `submit_task` and lands on the new run's page |
| `/runs/<ref>` additions | **Give** (owner or admin): hand the run to a teammate by handle or email. **Files** tab: the files the run changed (path, +/- lines) with a diff view, the fetch command and a bundle download |
| `/settings` additions | **Model keys:** every provider the agents use (Anthropic, OpenAI, Google, …), masked, tested before saving. Admins edit; members see which are set. These are workspace keys, the same vault as today; `/setup` keeps agents and the connect command. **Webhooks** (admin): add a URL with a secret and the events to send (started, waiting, done, failed), test it, remove it |
| `/repos` | **Repos the factory works on:** every repo the workspace has a cache for, with default branch, live and recent runs, and a read/push access check. **Add repo** takes a git URL: it checks access (clone, then a dry-run push), records the repo and fetches it. Admins can re-check or remove a repo (removing drops the cache; it is refused while runs are live). The New run form picks repos from this list |
| `/insights` | **Lessons:** what superlite learned from past runs. Admins approve or withdraw; members read. **Stats:** runs, time and cost by agent, tier and week |
| `/operator` (operators only) | **All workspaces on the server:** each with members and live or recent runs. Create a workspace (its first admin gets an invite link). Drill in to invite, lock or change members' roles and act on any run. Grant or revoke **operator** for any member |

**Operator role.** It is new and server-wide, separate from workspace admin. The first operator is made from the command line (`slcloud operator add <handle>`). After that, operators can grant or revoke it in the UI. The last operator cannot be removed. Every operator action is written to an audit log.

12. As chris, press **New run**, fill in repo, prompt and agent, and choose Human: you land on the new run, which goes queued, then running, then waiting with a plan you can read and approve.
13. On a done run, open **Files** (changed files with diffs, fetch command, bundle). **Give** it to pat: it leaves chris's Mine tab and shows in pat's.
14. **Settings → Model keys:** as chris, set an OpenAI key (it shows masked); pat sees "set" but cannot edit. **Settings → Webhooks:** add one, send a test, remove it.
15. **/insights:** lessons list, with approve and withdraw for admins and read-only for members; stats show per-agent runs and cost.
22. **Redeploy keeps everything.**
    - With runs, shares, analytics rows, a factory token and a signed-in browser in place, run `podman compose up -d --build` (all containers rebuilt).
    - Afterwards: the same logins work, the browser session is still valid, and /runs, /insights, the analytics endpoint and Setup show the same data.
    - A pre-migration backup file sits in `$SLCLOUD_DATA/backups/`.
    - Starting the same version twice runs no migration or backfill again.
21. **Analytics.**
    - With a token from /tokens, run `curl -H "Authorization: Bearer slc_…" "$URL/api/analytics?group_by=person&from=2026-11-01&format=csv"`: it returns CSV with one row per person.
    - With no `group_by` it returns raw per-run rows and a `next` cursor; calling again with `since=<next>` returns only newer rows.
    - As pat (a member) you get only pat's runs; as admin chris the workspace; as operator chris with `workspace=all`, every workspace. A member asking for `workspace=all` gets 403.
    - Insights shows the same totals the endpoint returns, plus **Download CSV** and a copyable curl line.
    - A deleted run still counts.
19. **Credit.** Every run shows **Started by** in the runs table and on its page, and it never changes. pat starts a run and gives it to chris: the page reads "Started by pat · owned by chris". The result says the commits are authored by pat <pat@…> and committed by superlite-cloud, and the PR text carries "Started by @pat via superlite-cloud". **Insights → People** lists runs started, done, done rate, time saved and pushed branches per person. Deleting a finished run, or removing its starter from the workspace, leaves these counts unchanged; a removed member shows as "pat (removed)".
20. **Delete and undo.**
    - Operator: **Delete workspace** is refused while runs are live, needs the workspace name typed, then shows "Deleted · Undo (30 days)" and locks its members. You can't delete your own workspace.
    - Admin, on /members: **Unlock**; **Remove** (refused for yourself and the last admin; their runs move to you as owner, and they stay the starter); **Cancel** a pending invite.
    - Admin, in Settings → Model keys: **Remove** a key, after which runs fall back to the factory token.
    - Owner or admin: **Delete run** only once it is done, failed or cancelled.
    - Every delete asks for confirmation and writes an audit row.
18. **/setup**, as operator chris: add a factory token for codex. It is tested before saving ("bad…" is rejected), then shows masked with who set it, and codex turns "✓ ready". As admin pat (not an operator), tokens show only set / not set, with no inputs. A run in a workspace with no codex model key uses the factory token; a workspace key, when set, wins. Token values never come back from any API or log.
17. **/repos** lists the workspace's repos with live-run counts that update live. **Add repo** with a URL checks access before saving: a public repo without push access shows "✗ push" and is added with a warning, and an unreachable URL is refused with the git error. The new repo appears in New run's repo picker. As admin, removing a repo with live runs is refused.
16. As operator chris, **/operator** lists every workspace. Create "acme" (you get an invite link), open it, lock a member, and grant pat operator: pat now sees /operator. Revoking the last operator is refused. A non-operator gets 404 on /operator and its API.

## Code map

**How it is stood up.** `src/slcloud/app.py:64-92` `build()` makes two FastAPI apps behind the `_Front` ASGI dispatcher (`app.py:47-61`):
- `web` handles cookie sessions. It gets only the exact paths `WEB_EXACT={/signin,/register,/signout,/setup,/members,/invites}` and the trees `WEB_TREES=("/tokens","/members")` (`app.py:42-43`).
- `api` handles everything else behind `BearerMiddleware`. It holds `api.py`, `stream.py`, `files_api.py`, the setup JSON routes and `/mcp` mounted at `/`.

So the new paths must be added to `_Front`, or they get a 401: `/web/api/*` goes to the web app, and the page paths plus `/_next/*` go to the new Next.js proxy. FastAPI 0.163 / Starlette 1.10, Python ≥3.12, built by hatchling (`packages=["src/slcloud"]`; it follows `.gitignore`, which ignores `dist/` and `build/`).

**Touched files and their seams**
- `webauth.py`: the sign-in, register and sign-out HTML and form handlers (urlencoded only). Keep the crypto, rate limit and Origin logic in `accounts.py` and call it from the JSON handlers.
- `tokens_page.py`: tokens, members and invites, HTML only. Becomes JSON.
- `setup.py` + `static/setup.html`: the setup JSON already exists under `/api/*`, bearer only; today the page pastes a token into sessionStorage. Its GET page moves into Next.js.
- `runs.py:37-52` `get_run`: the single read/write gate (owner or admin), used by `api.py` (get, events, respond, cancel, bundle, give, attach), `stream.py` (SSE, nudge), `files_api.py` and `mcp_server.py`. It gains a level, `get_run(store, who, ref, need="view"|"edit"|"owner")`, and each call site states its need: reads are `view`; respond, cancel, nudge, attach and the file edits are `edit`; give and sharing are `owner`. An owner or admin passes every level. A `run_shares(task, member, level)` table is added by a migration in `store.py`. The `get_run` default stays owner-or-admin, so a missed call site fails closed. `live_runs` (125-146) is the safe-summary shape. Owner is a member id (`m_…`); there is no handle mapping in `PUBLIC`.
- `stream.py:70-101`: SSE `GET /api/runs/{ref}/events` (bearer). The web needs a cookie-session twin, reusing the generator.
- `app.py` routing, plus a new `webproxy.py` (an httpx streaming reverse proxy to `SLCLOUD_WEB_URL`; httpx is already a dependency); `config.py` (`SLCLOUD_WEB_URL`, `SLCLOUD_INTERNAL_URL`); `compose.yaml` (`web` service; the server depends on it) and the new `Dockerfile.web`; `tests/test_packaging.py` (the required services and pinned ARGs now include `web`); `.dockerignore` (add `web/node_modules`, `web/.next`, `docs-site`); `.github/workflows/tests.yml` (a node job: `npm ci`, lint, typecheck, `next build`, and build `Dockerfile.web`); the Podman `compose.override.yaml` needs `label=disable` for `web`. The Python image stays Node-free.

**Tests that change** (they assert HTML today):
- `tests/test_webauth.py`
- `tests/test_tokens_page.py`
- `tests/test_setup.py`: `"<html"` and the `textContent` checks
- `tests/regression/test_final_front.py`: the exact path lists, cookie never opens bearer routes, bearer never opens cookie pages. Both rules are kept; the path lists grow.

**Interfaces that must not change (FROZEN)**
- `/api/tasks` (your own list) still returns only your own runs. Shared runs are reached by ref (`handle/name` or id), not listed there.
- Every `/api/*` route, query string and JSON shape (`PUBLIC` keys, `{"error":…}`, 404 for runs you may not see).
- `GET /api/tasks?all=1` stays admin-only.
- The SSE frame format.
- `/api/me` and `/api/status`, and the order in which notices are marked seen.
- `/mcp` and its tool names; bearer auth and its 401 body.
- `SUPERLITE_CLOUD_URL` / `SUPERLITE_CLOUD_TOKEN`.
- `/register?code=`; `slcloud init` output; `app.build()` returning `_Front` with `.state.store`.
- The cookie `sid` (HttpOnly, SameSite=Strict, 12h); scrypt hashing; the 5-miss lockout; the Origin check on every write.

**Conventions.** Short module docstrings; versions pinned everywhere (`test_packaging.py` rejects `latest`; CI actions pinned by SHA); `Cache-Control: no-store` on web pages; there is no `tests/conftest.py` (each test builds `TestClient(slapp.build(settings))`); the fast run is `.venv/bin/python -m pytest -q -m "not slow"`.

**UI component set.** None in the repo today: the pages are inline HTML strings. **Astryx** becomes the set (Table, Badge/StatusDot, TabList/Tabs, TopNav/SideNav, App Shell, TextInput, Field, FormLayout, Button, Dialog, Banner, Toast, Theme). Brand accents come from `docs-site/src/styles/custom.css` (indigo `#6366f1`, teal `#2dd4bf`, violet `#c084fc`) and the logo from `assets/superlite-cloud-logo.svg`. Astryx has no login component, so sign-in is composed from Field, TextInput and Button.

## Decisions

- Decided: the Team view shows teammates' runs as a summary only (name, owner handle, repo, agent, status, step and doing, times). Full detail, feed and actions are for the owner or an admin. `get_run` stays the gate for detail; `GET /api/tasks?all=1` stays admin-only (FROZEN).
- Decided: approve, respond (question answer), cancel and a free-text nudge box under the live feed on your own runs. They reuse the engine functions behind the existing `/api` routes, under cookie auth with the Origin check.
- Decided: the list goes live over the existing SSE generator (`stream.sse_lines`), extended to the workspace with `status` events only. That stream never closes on its own; it closes only on disconnect or when the member is locked. The per-run stream keeps its rule: it is open through `waiting` and closes only on done, failed or cancelled, which is set together with the hand-back result (`worker.py:400`).
- Decided: every page is rebuilt (sign-in, register, runs, tokens, members, setup). The URLs stay; `/` is the entry.
- Decided: sharing is per run, at view or edit, set by the owner or an admin, and it works everywhere through the single run gate. Shared members never give, re-share or see the Sharing panel.
- Ruling: giving a run clears its shares (because the new owner decides who sees their run; cost if wrong: re-sharing after a give).
- Ruling: the per-run stream re-checks access every second (`alive()`), so removing a share closes an open feed. Shares are workspace-only: a handle outside the workspace gets a 404.
- Ruling: web data goes through a session JSON layer under `/web/api/*` rather than cookie auth on `/api/*` (because the regression tests require that cookies never open bearer routes, and external clients stay untouched; cost if wrong: a few duplicated read routes).
- Ruling: the HTML form handlers are removed and their tests are rewritten against JSON (because Next.js replaces them and nothing external posts those forms; `/register?code=` stays a page URL).
- Decided: Next.js runs as its own server (SSR, middleware), not as a static export.
- Ruling: Python stays the front door and proxies pages to Next.js, rather than Next.js proxying `/api` and `/mcp` (because SSE and MCP streaming, the CLI URL, Caddy and the frozen interfaces stay untouched, and SSE never takes a Node hop; cost if wrong: one extra internal hop per page load).
- Ruling: if the Next.js service is down, page paths return a plain 502 "web app unavailable" while `/api` and `/mcp` keep working. In dev, `npm run dev` runs on :3000 with `SLCLOUD_WEB_URL=http://localhost:3000`.
- Assumption: desktop first; Astryx's responsive layout covers mobile reasonably, with no mobile-specific work.
- Prototype decides: nav layout (top or side), the table density, and the colors of the theme in light and dark mode.
- Decided (try-out): a markdown plan reader on the run page, using Astryx `Markdown`, which injects no raw HTML and sanitizes links. In the real build it is served by `GET /web/api/runs/<ref>/plan` as `{plans:[{path, markdown}]}` for view access or more. The files are read from the run's plan-gate commit in the repo cache (`files.py` / `files_api.py` already publish them at plan waits), with masked secrets and a size cap.
- Decided (try-out): the web covers the whole product (new run, give, files, lessons and stats, webhooks, model keys in Settings) and adds a new server-wide **operator** role with view-and-manage access to every workspace. The first operator comes from the CLI; after that, operators grant it in the UI. The last operator is protected, and operator actions are audited. Ruling: an Opus security review is required on the operator and key paths at integration.
- Decided (try-out): developers get credit for their runs.
  - `runs.started_by` is set at creation and never changes; Give and member removal change only `owner`.
  - The worker commits with the starter as git author (name and account email) and the factory as committer. Branch and PR text say "Started by @handle via superlite-cloud".
  - Insights gets a People table. Deleting a run keeps its `run_metrics` row, so stats survive.
- Decided (try-out): analytics.
  - No new database: a `run_metrics` table in the existing SQLite store gets one row per run, written when the run ends. Fields: run id, workspace, started_by, owner, agent, repo, outcome, created and ended times, queued/running/waiting/total minutes, human-wait minutes, nudges, questions, pushed, files changed, tokens in/out and cost_usd (null when the agent doesn't report them; Claude Code's final result does).
  - A migration backfills rows for existing runs from `tasks`, `events` and `task_files`.
  - `GET /api/analytics` (bearer token) and `GET /web/api/analytics` (cookie) share one function.
    - Params: `from`, `to`, `group_by=person|agent|repo|day|week` (or none, for raw rows), `format=json|csv`, `since=<cursor>` with `next` for incremental pulls.
    - Scope by role: a member sees their own runs, an admin the workspace, an operator may pass `workspace=all`.
  - Insights reads the same endpoint.
  - Assumption: SQLite is enough at this scale; no warehouse.
- Decided (try-out): data survives redeploys.
  - Every new table (`run_metrics`, `run_shares`, factory agent tokens, workspace soft-delete columns, audit) goes into the existing `$SLCLOUD_DATA/slcloud.db`, the same file as logins, sessions, tokens and runs. That directory is a host bind mount shared by server and worker, so rebuilding or replacing containers keeps it.
  - The new Next.js `web` container is stateless: no volume, no database, no secrets beyond the internal URL. Anything it shows comes from the Python API.
  - Schema changes are idempotent migrations that run at server start (`CREATE TABLE IF NOT EXISTS`, add-column-if-missing, a backfill marked done in a `meta` row), so a redeploy never drops or re-backfills data.
  - Factory agent tokens are encrypted with the existing `SLCLOUD_MASTER_KEY`. The README warns that losing the key makes stored keys and tokens unreadable.
  - A `slcloud backup` (the existing sqlite backup API) runs before migrations on the first start of a new version.
- Decided (try-out): deletes.
  - Workspace delete is a soft delete: members are locked at once, there is a 30-day undo, then a purge. It is refused while runs are live.
  - Admins can also unlock or remove members, cancel invites and remove model keys. Owners or admins can delete finished runs.
  - All deletes are confirmed and audited.
  - Ruling: these join the operator and key paths in the Opus security review.
- Decided (try-out): Setup holds **factory-wide agent tokens** (one per agent, e.g. a Claude `setup-token`), stored encrypted server-wide like workspace keys and editable by operators only. Precedence at run start: the workspace model key, then the factory token. Setup sits last in the nav. Assumption: "factory wide" means every workspace on this server.
- Decided (try-out): a `/repos` page over the existing per-workspace repo caches (`repocache.py`), plus a small `repos` table for the ones added by hand. Its access check uses the worker's own git credentials. Assumption: setting up credentials for private repos (deploy keys or tokens) is out of scope; the page only reports "needs auth".
- Decided (try-out): status badges are square and centered. The shell uses Astryx `AppShell`, so the nav collapses into a drawer on narrow widths instead of vanishing.
- Decided (PR #10 review, 2026-12-12):
  - The repo list is not an allow-list. A run on any valid repo works, as before (check 9). A repo is added to the list on first use; anyone can add and only admins can remove. Private Git hosts are allowed. Only webhooks block private addresses.
  - Sharing keeps "view = full detail and live feed", with no masking. The New run warning about pasted secrets stays.
  - Run names that collide with sub-routes (`plan`, `files`, `diff`, `bundle`, `shares`, `events`, `attach`, `give`, `nudge`, `respond`, `cancel`, `publish`) are reserved, because routes use `{ref:path}`.
  - Workspace names are unique (case-insensitive) and contain no `/`, both on the web and in `slcloud init`.
  - A git author name or email may contain `=`, because the value goes in through the environment, not a shell. Newline, CR and NUL are still rejected. This replaces int-product T14's `=` case.
  - `slcloud operator add <handle>` makes an operator from the command line; `bootstrap` is an alias. `slcloud init --email` sets the first admin's email. Runs with no email still fail, with no fallback.
  - Analytics CSV with no `limit` returns every row; JSON stays capped at 1000.
  - A repo cache is kept while any run still references its repo; deleting runs, or purging their workspace, lets it be evicted after 14 idle days.

## Prototype scope

Level **L1**. A sandbox with the `web/` Next.js app run by `next dev`. Next.js route handlers in the sandbox only (dropped at integration) serve fake `/web/api/*` JSON and fake SSE (a fixed set of runs whose statuses advance over time, and a fake event feed). It has every screen: sign-in, register, runs (Team/Mine, live over a fake workspace SSE), run detail (fake per-run SSE feed, nudge box, approve, answer and cancel, the Sharing panel and a Shared with me tab, all against fake endpoints), tokens, members, setup. It uses the real Astryx theme. There is no real auth, database or worker. The prototype's purpose is look and flow.

## Integration outline

0. `store.py` + `runs.py`: the `run_shares` migration; `get_run(..., need=)`; `share`, `unshare` and `shares_of`; `give` clears shares; then every existing call site in `api.py`, `stream.py`, `files_api.py` and `mcp_server.py` states its need (sequential: the migration comes first). Tests: view or edit allowed and denied on each route, and the admin-only `?all=1` unchanged.
1. `runs.py`: `team_runs(store, who, scope)` (scope `team|mine|shared`) (same-workspace safe summary with owner handles) and `view_run` (full detail for the owner or an admin, summary for others). `stream.py`: a workspace status-only variant of `sse_lines` plus a cookie twin of the per-run stream and of nudge.
2. `web_api.py`: the session JSON router `/web/api/*`: me, signin, register, signout, tokens, members, invites, runs (`?scope=team|mine`), the run, approve/respond, cancel, nudge, and the two SSE streams; plus setup proxies that reuse `setup.py`'s functions. Origin check on writes.
3. `app.py` + `webproxy.py` + `config.py`: routing (`/web/api/*` to the web app; page paths and `/_next/*` to the streaming proxy), security headers (no-store, X-Frame-Options, a CSP set by Next.js), the 502 fallback, and the removal of the HTML handlers from `webauth.py`, `tokens_page.py` and `setup.py`.
4. `web/`: the Next.js app ported from the prototype (pages, layout and nav, middleware auth redirect, server-side `me` fetch, client API and SSE hooks), without the prototype's fake route handlers.
5. Packaging: `Dockerfile.web` (standalone output, non-root, pinned Node), the compose `web` service, `.dockerignore`, `test_packaging.py`, and the CI node job.
6. Tests: rewrite the four HTML test files against the JSON endpoints and the page routing; add tests for `team_runs` and `view_run` and the web SSE; a proxy test against a fake upstream (streaming, headers, 502 when it is down, no forwarding of `/api` or `/mcp`); and a seam check that runs the real Next.js build behind `_Front` (slow) and keeps bearer and cookie separate.
7. README: the web app section.
