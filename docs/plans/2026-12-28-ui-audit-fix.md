# UI audit fixes: machine plan

**Goal:** close every gap G1-G38 in the UI audit, each with a regression test.
**Architecture:** additive fields and two read routes in the cookie API; the rest is in the Next.js pages and components, split by file.
**Tech stack:** Python 3.12, FastAPI, SQLite, pytest; Next.js 15, React 19, `@astryxdesign/core` 0.7.22, vitest.
**Spec:** docs/plans/2026-12-28-ui-audit.md
**Detail:** contracts
**Full suite:** yes
**Target-min:** 15
**Ignore:** web/node_modules/, web/.next/, web/next-env.d.ts, *.db, .superlite-bug-137.md, docs/plans/

## Global constraints

- Gap ids (G1...) are defined in the spec; read yours there first.
- FROZEN: every `/api/*` shape and its SSE frames, `/mcp`, statuses, event kinds, cookies. `/web/api` fields may only be added.
- Work in place in the main checkout. Never touch Docker or Podman, port 8787, `.superlite-bug-137.md`, or `git stash`. Never run `next build` or `next dev`.
- Web: read `web/AGENTS.md`. Use Astryx components (`cd web && npx astryx component <Name>` prints props); no new raw `<div>` except the scroll wrapper below; no hex or px in styles.
- Web tests: `cd web && npx vitest run tests/<file>`; types: `npx tsc --noEmit`. Python tests: `.venv/bin/python -m pytest -q <files>`.
- Confirmations use the existing `Confirm` (`web/components/Confirm.tsx`: title, message, confirmLabel, onConfirm, onClose); Cancel must call nothing.
- Dates use `Timestamp` from `@astryxdesign/core/Timestamp`.
- Wide tables: wrap as `<div className={cells.wide}>` with `import cells from "@/components/Cells.module.css"`; T14 writes that class, nobody else edits the css.
- Existing tests stay green. Change an old test only where a gap changes what it pins (a new confirm step), and only in files you own.
- Text is short and plain. Never show a secret.

```mermaid
flowchart LR
  B["browser"] --> F["_Front"]
  F --> W["Next.js pages"]
  F --> A["/web/api"]
  A --> S["stream, runviews"]
  A --> P["stats, repos, teammates"]
  A --> O["operator"]
```

**File structure:** each file and its one owner is in the tasks' Owns lines.

```mermaid
flowchart LR
  T1[stream times and doing]
  T2[tier stats, branches, teammates]
  T3[unknown addresses]
  T4[runs table]
  T5[feed]
  T6[run page]
  T7[sharing and give]
  T8[new run]
  T9[repos pages]
  T10[insights]
  T11[tokens and members]
  T12[webhooks and keys]
  T13[operator pages]
  T14[shell and titles]
  T15[setup]
  T16[teammates route]
  %% taskgraph
```

## Server

### T1 stream times, waiting text, audit names · Complexity 4 · Est. context 45k
**Owns:** src/slcloud/stream.py, src/slcloud/runviews.py, src/slcloud/webapi/runs.py, src/slcloud/webapi/operator_routes.py, tests/test_ui_audit_streams.py
**Components:** 1
**LOC owned:** 130
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** stream.sse_lines(..., stamp: bool = False) -> Iterator[str | None]
**Review Focus:** protocol, state.
- `test_cookie_feed_has_at` (G9): `/web/api/run-events` and the operator `run-events` frames carry `"at"`, the event's stored time; data that already has `at` keeps it.
- `test_bearer_feed_unchanged`: the same run over `/api/runs/{ref}/events` has byte-identical frames to before, no `at`.
- `test_waiting_doing` (G2): status waiting, waiting_on plan gives doing "plan ready"; question gives the question's first line, redacted, cut to 120 characters.
- `test_waiting_doing_no_access`: a caller with access "none" gets "waiting" for doing, never the question.
- `test_audit_handles` (G32): operator detail audit rows gain `actor_name` and `target_name`: member id to handle, run id to run name, webhook id to its URL's host; an unknown or deleted id gives the id itself; `actor` and `target` keep their values.
**Test code:** the named tests above.
**Notes:** no query per row (batch the question and name lookups). `_summary` also feeds `/api/runs`: apply the waiting text only for the cookie routes if a bearer test or shape pins doing. An actor may belong to another workspace (the operator).

### T16 teammates route · Complexity 2 · Est. context 28k
**Owns:** src/slcloud/webapi/account.py, tests/test_ui_audit_teammates.py
**Components:** 1
**LOC owned:** 40
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** security.
- `test_teammates` (G14): new `GET /web/api/teammates` gives any signed-in member the sorted handles of unlocked, unremoved members of their workspace: `["chris","pat"]`; no emails or ids; 401 signed out.
**Test code:** the named test above.

### T2 tier stats and pushed branches · Complexity 4 · Est. context 32k
**Owns:** src/slcloud/webapi/product.py, tests/test_ui_audit_product.py
**Components:** 1
**LOC owned:** 150
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** numeric, security.
- `test_by_tier` (G23): `/web/api/stats` computes by_tier from the `agent` events of exactly the runs it counted. A task is (run, task label); its tier is that of its first agent. With two haiku tasks, one done on its first agent after 2 minutes and one whose first agent failed and second finished, tasks is 2 and first_pass 0.5; avg_min is the mean of finished agents' start-to-end minutes.
- `test_by_tier_edges`: tier "?" and agents without a label or an end never crash or count as finished; no events gives [].
- `test_stats_scope`: another workspace's agent events never count.
- `test_repo_branches` (G21): new `GET /web/api/repo-branches?url=<repo url>` gives `[{"branch","run_id","run","at"}]`, newest first, from task results with `pushed` true for that repo (match by `repos._key`), only runs the caller has view access to.
- `test_repo_branches_no_leak`: a run the caller cannot view, or another workspace's, is absent.
**Test code:** the named tests above.
**Notes:** read events in one query, in chunks if ids are many. Event shape: `{"id","parent","type","tier","task","state":"start|update|done|failed"}`, time in `events.at`.

### T3 unknown addresses show a page · Complexity 3 · Est. context 32k
**Owns:** src/slcloud/app.py, tests/test_ui_audit_front.py, web/app/not-found.tsx, web/tests/not-found.test.tsx
**Components:** 1
**LOC owned:** 70
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** protocol, security.
- `test_unknown_page_goes_to_web` (G36): GET `/nope` with `Accept: text/html` and no Authorization header goes to the web proxy.
- `test_api_never_goes_to_web`: `/api`, `/api/nope`, `/mcp`, `/docs`, `/redoc`, `/openapi.json`, `/web/api/nope`, `/internal/x` with `Accept: text/html`, any POST, and any request with Authorization keep today's answer.
- `test_no_proxy_unchanged`: without a web proxy the answer is today's.
- web `not-found`: heading "Page not found", a link "Go to runs" to `/runs`.
**Test code:** the named tests above.
**Notes:** collect the bearer app's own first path segments rather than guess; `tests/regression/test_final_front.py` and `tests/test_webproxy.py` pin routing and must stay green.

## Run pages

### T4 runs table · Complexity 3 · Est. context 32k
**Owns:** web/components/RunsTable.tsx, web/app/runs/page.tsx, web/tests/runs.test.tsx, web/tests/ui-audit-runs.test.tsx
**Components:** 1
**LOC owned:** 70
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** RunsTable.statusVariant(status: Status) -> string
  e.g. statusVariant("done") -> "success"
  e.g. statusVariant("waiting") -> "warning"
**Review Focus:** encoding.
- `agent and started columns` (G1): headers Agent and Started; Started shows relTime of `created`; hidden below 640px like Doing and Updated.
- `doing falls back` (G2): waiting with empty doing shows "waiting"; a long doing is cut to one line with its full text as title.
**Test code:** the named tests above.
**Notes:** export the existing VARIANT map as `statusVariant`. The table must not scroll sideways at 1280px.

### T5 live feed · Complexity 5 · Est. context 40k
**Owns:** web/components/RunFeed.tsx, web/lib/sse.ts, web/tests/run-feed-reopen.test.tsx, web/tests/run-preview-feed.test.tsx, web/tests/ui-audit-feed.test.tsx
**Components:** 1
**LOC owned:** 140
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** protocol, encoding, state.
- `agent lines` (G9): start gives `▶ implementer (sonnet) started T7`; done `■ implementer finished T7`; failed `■ implementer failed T7` in the error color; update shows no line; missing type or task leaves no double spaces.
- `no bogus error`: a connection error Event without data adds no line; a server event named error with data still shows its text.
- `status line`: `status running`, once.
- `reopened`: the kind is subscribed and reads `reopened by pat` when `by` is there; check `engine.py` near line 473 for its fields.
- `nudge sender`: `nudge from pat: try again`; without `by`, `nudge: try again`.
- `times`: each line starts with a Timestamp in time format of the event's `at`.
- `odd data`: an unknown shape shows its `text`, else short JSON, never `undefined`.
**Test code:** the named tests above.
**Notes:** find what each kind carries in `worker.py`, `capture.py`, `engine.py`. PR and preview links keep working.

### T6 run page · Complexity 6 · Est. context 50k
**Owns:** web/components/RunView.tsx, web/components/FilesPanel.tsx, web/tests/run-detail.test.tsx, web/tests/run-files-give.test.tsx, web/tests/pr10-r1-d-operator-run.test.tsx, web/tests/ui-audit-run.test.tsx
**Components:** 1
**LOC owned:** 190
**Tests:** fast
**Model:** sonnet
**Consumes:** RunsTable.statusVariant(status: Status) -> string (T4)
**Produces:** none
**Review Focus:** state, protocol.
- `summary for unshared` (G3): access "none" shows name, colored status, step, doing, agent, repo, started by, owner and times, plus today's sentence; no feed, plan, files or prompt request is made.
- `back link` (G4): "‹ Runs" to `/runs`; the operator view keeps "← Workspace".
- `times` (G5): Started and Updated. `badge color` (G6): statusVariant.
- `fetch command` (G7): CopyBlock on Overview and on Files. `file count` (G8): the tab reads `Files (3)`, refreshed when the status changes; `Files` while unknown.
- `sent nudge` (G10): after a send, "Sent, waiting for the agent: <text>" shows under the feed until a nudge event with that text arrives or the run ends; two equal nudges clear one at a time; a refused nudge keeps the text in the box.
- `empty sends` (G11): Send nudge and Send answer are disabled for blank text.
- `cancel confirm` (G12): asks first, naming the run; Cancel calls nothing.
- `approve width` (G15): Approve sits in a horizontal Stack.
- `title` (G35): document.title is `<run name> · Superlite Cloud` once loaded.
**Test code:** the named tests above.
**Notes:** keep props of SharingPanel, GiveDialog and RunFeed as they are. Existing generation and polling logic must not change.

### T7 sharing and give · Complexity 4 · Est. context 32k
**Owns:** web/components/SharingPanel.tsx, web/components/GiveDialog.tsx, web/lib/apiRuns.ts, web/tests/round6-network.test.tsx, web/tests/pr10-r1-d-pages.test.tsx, web/tests/ui-audit-share.test.tsx
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** state.
- `change level` (G13): each share has a view/edit Selector that calls `api.share(ref, handle, level)`, then onChange; a refusal shows the error and the old level.
- `give says shares go` (G14): the dialog says "Everyone it is shared with loses access."
- `pick a teammate`: both forms suggest handles from new `runsApi.teammates()` (GET `/web/api/teammates` gives `["chris","pat"]`), without the owner; a failed or empty load leaves a plain text field that still works.
**Test code:** the named tests above.
**Notes:** keep the field labels "Give to" and "Handle": tests of other tasks type into them with fireEvent.change, and an email must still be accepted. A text field plus clickable suggestions satisfies both.

### T8 new run · Complexity 3 · Est. context 32k
**Owns:** web/app/runs/new/page.tsx, web/tests/start-check.test.tsx, web/tests/ui-audit-newrun.test.tsx
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** state.
- `four agents` (G16): claude, codex, gemini, cursor; Human is offered for claude only, and picking another agent sends orchestrator "ai".
- `not ready agents`: an agent that `factoryApi.tokens()` reports as not installed says so in its label; it is never blocked by that alone, since a workspace key may serve it.
- `explained`: Human "You approve the plan before it builds", AI "Plans and builds on its own".
- `cancel`: a Cancel link button to `/runs`.
**Test code:** the named tests above.

## Workspace pages

### T9 repos pages · Complexity 5 · Est. context 45k
**Owns:** web/app/repos/page.tsx, web/app/repos/[...name]/page.tsx, web/lib/apiWorkspace.ts, web/tests/newrun-repos.test.tsx, web/tests/round6-misc.test.tsx, web/tests/ui-audit-repos.test.tsx
**Components:** 1
**LOC owned:** 170
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** state, encoding.
- `recheck only for admins` (G17): members and history rows have no Recheck, on both pages.
- `remove confirms` (G18), on both pages; from the repo page it then goes to `/repos`.
- `live counts` (G19): counts follow `useRuns("team")` without a reload, matched with `sameRepo`.
- `push missing` (G20): push false shows "Runs cannot push here. Connect a git host in Settings." with a link to `/settings`; unknown shows nothing.
- `repo page` (G21): "‹ Repos" link, access badges, and "Pushed branches" from new `wsApi.repoBranches(url)` (GET `/web/api/repo-branches?url=` gives `[{"branch":"superlite/a","run_id":"t_1","run":"a","at":"2026-12-28T00:00:00+00:00"}]`), each linking to `/runs/<run_id>`; none gives "No pushed branches yet".
**Test code:** the named tests above.
**Notes:** the tables use the wide wrapper (G38).

### T10 insights · Complexity 2 · Est. context 28k
**Owns:** web/app/insights/page.tsx, web/tests/ui-audit-insights.test.tsx
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** numeric.
- `median shown` (G22): the totals row has "Median" from `stats.median_min` as `12 min`; the By agent table has Median from `stats.by_agent`, "-" when absent.
- `tier numbers` (G23): avg_min with one decimal; a caption says "First pass: finished by the first agent that took the task."
**Test code:** the named tests above.
**Notes:** tables use the wide wrapper (G38). `settings-insights.test.tsx` must stay green; it belongs to T12.

### T11 tokens and members · Complexity 3 · Est. context 32k
**Owns:** web/app/tokens/page.tsx, web/app/members/page.tsx, web/tests/admin-pages.test.tsx, web/tests/ui-audit-admin.test.tsx
**Components:** 1
**LOC owned:** 100
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** state.
- `revoke confirms` (G24): names the token; Cancel keeps it.
- `cancel invite confirms` (G25): its buttons are "Cancel invite" and the dialog's own Cancel.
- `invite validity` (G26): the link shows with "Valid for 7 days, works once."; cancelling that person's invite hides it, cancelling another's does not.
- `dates` (G37): Created and Last used are Timestamps; never used says "never".
**Test code:** the named tests above.
**Notes:** tables use the wide wrapper (G38).

### T12 webhooks and model keys · Complexity 3 · Est. context 32k
**Owns:** web/components/Webhooks.tsx, web/components/ModelKeys.tsx, web/tests/settings-insights.test.tsx, web/tests/phase.test.tsx, web/tests/ui-audit-settings.test.tsx
**Components:** 1
**LOC owned:** 80
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** state.
- `webhook remove confirms`, `test 0 reads "test failed: no answer"`, `Add is disabled without a secret, and the field says it is required` (G27).
- `key tested time` (G28): "tested <time>" when `tested_at` is set, for admins.
**Test code:** the named tests above.
**Notes:** the webhooks table uses the wide wrapper (G38).

### T15 setup page · Complexity 4 · Est. context 32k
**Owns:** web/app/setup/page.tsx, web/tests/setup-page.test.tsx, web/tests/ui-audit-setup.test.tsx
**Components:** 1
**LOC owned:** 100
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** state, security.
- `token details` (G29): operators see "set by chris · tested <time>"; null parts are left out.
- `remove token` (G30): operators only, confirmed, calls `factoryApi.removeToken(agent)`, then reloads; an error shows.
- `connect agent` (G31): a Selector of `api.agents()` names loads `api.connect(name)`; a slow earlier answer never replaces a later pick.
**Test code:** the named tests above.
**Notes:** the tables use the wide wrapper (G38). A token may serve two agents through one provider: say so in the confirm only if the API data shows it.

### T13 operator pages · Complexity 3 · Est. context 32k
**Owns:** web/app/operator/page.tsx, web/app/operator/[name]/page.tsx, web/lib/apiOperator.ts, web/tests/operator.test.tsx, web/tests/ui-audit-operator.test.tsx
**Components:** 1
**LOC owned:** 90
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** state.
- `audit names` (G32): shows `actor_name` and `target_name`, falling back to `actor` and `target`.
- `revoke confirms` (G33): Cancel calls nothing.
- `dates` (G37): the audit's When, and any other raw date on these pages, are Timestamps.
- `invite validity` (G26): the link shows "Valid for 7 days, works once."
**Test code:** the named tests above.
**Notes:** AuditEntry is in `web/lib/types.ts`, which nobody edits: extend the type in `apiOperator.ts`. Tables use the wide wrapper (G38).

### T14 shell, titles, narrow tables · Complexity 3 · Est. context 32k
**Owns:** web/components/AppShell.tsx, web/components/AppShell.module.css, web/components/Cells.module.css, web/app/layout.tsx, web/app/runs/layout.tsx, web/app/runs/new/layout.tsx, web/app/repos/layout.tsx, web/app/insights/layout.tsx, web/app/tokens/layout.tsx, web/app/members/layout.tsx, web/app/operator/layout.tsx, web/app/settings/layout.tsx, web/app/setup/layout.tsx, web/app/signin/layout.tsx, web/app/register/layout.tsx, web/tests/shell.test.tsx, web/tests/ui-audit-shell.test.tsx
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** none
**Review Focus:** encoding.
- `logo` (G34): the nav heading shows `/brand/superlite-cloud-logo.svg`, sized by a class, with empty alt since the name is beside it.
- `titles` (G35): root metadata has the template `%s · Superlite Cloud` and default `Superlite Cloud`; each section layout exports its title: Runs, New run, Repos, Insights, Tokens, Members, Operator, Settings, Setup, Sign in, Join.
- `wide class` (G38): `.wide` scrolls sideways and its table has a min-width of 44rem below 640px; words never break by letter and buttons are not clipped.
**Test code:** the named tests above; the css test reads the file.

## Review Focus

HTTP service (protocol, numeric, state: `at` only on cookie streams, no data leaks through teammates, branches, doing) and web UI (encoding, state).
**Probe entry:** run=npm --prefix web run build

## Self-review

- Runs list: G1-G2 T1, T4. Run page: G3-G15 T1, T5, T6, T7, T16. New run: G16 T8. Repos: G17-G21 T2, T9. Insights: G22-G23 T2, T10. Admin pages: G24-G26 T11, T13; G27-G28 T12; G29-G31 T15; G32-G33 T1, T13. Shell: G34-G38 T3, T6, T9-T15. Not gaps: nothing to build.
- Ruling: plan over the size cap - 16 small tasks that share no file need their named tests - cost if wrong: a longer prime.
- Ruling: Recheck is hidden from members, not opened to them - the API guard stays - cost if wrong: one line.
- Ruling: first pass means the task's first agent finished it - no other first-pass data is recorded - cost if wrong: a label and a query.
- Ruling: the "result comes back as a bundle" warning became a push warning - runs that cannot push no longer start - cost if wrong: one sentence.
