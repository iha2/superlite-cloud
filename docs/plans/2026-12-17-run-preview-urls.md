# Integration plan: run preview URLs

**Goal:** ship run preview URLs in superlite-cloud: a `preview` event from the agent's `superlite-cli preview <port> [label]` command, a Host-routed HTTP and websocket proxy to the sandbox container on a dedicated network, view-permission auth through a handoff token and the preview cookie (`__Host-slc_preview` on https, `slc_preview` on http), a stopped page, and the link in the run feed and the web run page.
**Architecture:** the pure logic (hosts, detection, tokens, `previews` list) goes into `src/slcloud/previews.py`; the proxy, stopped page and callback app into `src/slcloud/preview.py`; the main-host handoff and the Caddy `ask` check into `src/slcloud/webapi/preview_auth.py`. `app._Front` routes preview hosts first and refuses the sandbox subnet. The worker records the live container per task in a new `sandboxes` table, which the server reads to resolve `container:port`. Code is ported from the approved prototype (`.superlite/sandboxes/run-preview-urls/run-preview-urls/proto/`), never merged: its stubs stay behind.
**Tech stack:** Python 3.12, FastAPI/Starlette, uvicorn, httpx, websockets, SQLite; Next 15 / React 19 with `@astryxdesign/core`; Caddy; Podman/Docker compose.
**Spec:** docs/plans/2026-12-17-run-preview-urls.spec.md
**Review plan:** docs/plans/2026-12-17-run-preview-urls.feature.md
**Detail:** contracts
**Full suite:** no
**Target-min:** 45
**Spec coverage:** Intent, Goals, Non-goals, Constraints, Done looks like (checks 1-8; plugin side in its own plan), Decided, Left to the builder / plan, Diagrams.
**Ignore:** .superlite/, __pycache__/, web/node_modules/

## Global constraints

- `PROTO` = `.superlite/sandboxes/run-preview-urls/run-preview-urls`. Port its modules and tests; never import from it, never copy `proto/stubs.py` or `run.py`.
- Test command: `uv run --extra dev --with websockets pytest -q <files>`. Web: `cd web && npx vitest run <files>` (install with `npm ci` if `node_modules` is missing).
- Frozen: `/api/runs*`, `/api/events`, `/web/api/*` (fields only added), the `events` table shape, `Capture` kinds, `DockerRunner.argv` injection checks, `webproxy.make_proxy`. Every existing test must still pass.
- Preview host: `<hex12>-<port>.<preview_domain>`, `hex12` = task id without `t_`, port 1..65535 without leading zeros, case-insensitive, `:port` suffix ignored. Upstream Host `localhost:<port>`, plus `x-forwarded-host`, `x-forwarded-proto` (`https` when `public_url` is https) and `x-forwarded-for`.
- Preview cookie: `__Host-slc_preview` when the client-facing scheme is https (`_proto`: public URL or request scheme), else `slc_preview`; host-only (no Domain), HttpOnly, SameSite=Lax, Path=/, Secure on https, Max-Age 43200. On https only the `__Host-` name is read (an unprefixed one may be a parent-domain cookie planted by a sibling preview; added in review: copilot). Neither name is ever sent upstream (HTTP and ws), and upstream `Set-Cookie` for either name (case-insensitive) is dropped. Handoff token TTL 60 s. Handoff state (login-CSRF guard; added in review: copilot): an unauthenticated preview request sets a host-only state cookie (`__Host-slc_preview_state` on https, else `slc_preview_state`; HttpOnly, SameSite=Lax, Path=/, Max-Age 300; an existing well-formed one is reused so parallel tabs agree) and sends its nonce to preview-auth as `n`; preview-auth signs `n` (and `r` for the retry) into the handoff, and with no valid `n` redirects to the preview host's `/__slcloud/start`. The callback sets the preview cookie only when the token's `n` equals a state cookie value (constant time), then clears the state cookie; on a miss it sets nothing and redirects to `/__slcloud/start?to=` (fresh state, `r=1`), and a miss on an `r` token is a 400 no-store page (no loop when cookies are blocked). State cookie names are stripped upstream (HTTP and ws) and upstream `Set-Cookie` for them is dropped. Key = `hmac(master_key, b"slc-preview")`. Claim `h` = bare host, lowercased, no port. Claim `s` (handoff and cookie) = `previews.session_ref(key, sid_hash)`, a keyed hash of the originating web session's stored hash (never the sid); every proxied request, the ws handshake and each ws recheck require that session live, unexpired and owned by claim `m` (`can_view.session_ok`, off the event loop), else it is handled as no cookie. A cookie without `s` is no cookie. A successful sign-in (`/signin`, `/register`) first revokes the session the browser already carried (`__Host-sid` or `sid`), so an account switch ends the old account's preview access; `web_sessions_member ON web_sessions(member, expires)` keeps `session_live` an indexed lookup over one member's sessions (fresh DB and upgrade, `migrate.INDEXES`). Every proxied response drops upstream `Cache-Control`, `Expires` and `Pragma` and carries `Cache-Control: private, no-cache` (no shared cache; every reuse revalidates through the gate; `ETag`/`Last-Modified` kept). (Added in review: copilot.)
- Stopped page 503 "Preview stopped" with a link to `<public_url>/runs/<ref>` and the hint "listen on 0.0.0.0". No view access, unknown run or unannounced port: 404 "Preview not found".
- A preview is live only while a sandbox container of the run is up (row in `sandboxes`). At worker start and then every 60 s (`Deps.sandbox_sweep_every`) the worker clears only dead rows (stale rows from a killed worker), so a row inside the grace window or a failed probe is retried on the next sweep: the container is absent from `docker ps -a` or exited/dead (`DockerRunner.live_names`) and the row is older than the grace window `previews.SANDBOX_GRACE_S` (120 s), because rows are recorded before `docker run` creates the container. Rows are read before the runtime is probed. Another worker's live or still-launching sandboxes keep their rows, and if the runtime cannot be queried nothing is cleared.
- Settings: `preview_domain` (env `SLCLOUD_PREVIEW_DOMAIN`, default `preview.<host of public_url>`), `sandbox_network` (env `SLCLOUD_SANDBOX_NETWORK`, default `""` = no flag), `sandbox_subnet` (env `SLCLOUD_SANDBOX_SUBNET`, default `""` = no refusal). Compose sets `slcloud-sandbox` and `10.89.42.0/24`.

## Task graph

```mermaid
flowchart LR
  T0[config+store]
  T1[sandbox network]
  T2[previews core]
  T3[proxy]
  T4[worker]
  T5[handoff+ask]
  T6[cookie server]
  T7[run JSON]
  T8[web feed]
  T9[compose+Caddy]
  T10[e2e seam]
  T11[cookie web]
  T12[front routing]
  T13[web run view]
  T14[docs]
  %% taskgraph
  T0 --> T2
  T0 --> T1
  T0 --> T9
  T2 --> T3
  T2 --> T4
  T1 --> T4
  T2 --> T5
  T6 --> T5
  T3 --> T12
  T5 --> T12
  T2 --> T7
  T8 --> T13
  T12 --> T10
  T4 --> T10
  T7 --> T10
  T9 --> T14
  T7 --> T15
  T15 --> T10
  T5 --> T16
  T12 --> T17
```

## Section: foundation

### T0 Wave 0 config, store, dependency · Complexity 2 · Est. context 25k
**Owns:** src/slcloud/config.py, src/slcloud/migrate.py, src/slcloud/store.py, pyproject.toml, tests/test_preview_config.py
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Kind:** mechanical
**Model:** haiku
**Produces:** `Settings.preview_domain: str`, `Settings.sandbox_network: str`, `Settings.sandbox_subnet: str` with the env names and defaults in Global constraints.
e.g. load_settings({"SLCLOUD_MASTER_KEY":"k","SLCLOUD_URL":"https://cloud.example.com"}).preview_domain -> "preview.cloud.example.com"
e.g. load_settings({"SLCLOUD_MASTER_KEY":"k"}).preview_domain -> "preview.localhost"
**Produces:** table `sandboxes(task TEXT PRIMARY KEY, container TEXT NOT NULL, started TEXT NOT NULL)` in `migrate.TABLES` (and `store.SCHEMA` if new tables go there too; follow how `run_usage` is added).
**Produces:** `"websockets"` in `[project] dependencies` of pyproject.toml.
**Review Focus:** `tests/test_preview_config.py` (owned): the two examples above; `SLCLOUD_SANDBOX_NETWORK=slcloud-sandbox` and `SLCLOUD_SANDBOX_SUBNET=10.89.42.0/24` are read; a fresh `Store(path)` has table `sandboxes`; an existing db without it gains it on migrate (same pattern as tests/test_migrate.py).

### T1 sandbox network and container name · Complexity 3 · Est. context 28k
**Owns:** src/slcloud/sandbox.py, tests/test_sandbox_network.py
**Components:** 1
**LOC owned:** 50
**Tests:** fast
**Model:** sonnet
**Consumes:** Settings.sandbox_network (T0)
**Produces:** `DockerRunner(..., network: str = "")`: when set, `argv` contains `--network <network>` before the image; the existing injection checks also cover `network` (reject values outside `[A-Za-z0-9][A-Za-z0-9_.-]*`).
**Produces:** `Proc.name: str | None` = the `slcloud-<uuid12>` container name for docker processes, `None` for the process sandbox. `run()` callers get the name through a new optional `on_name: Callable[[str], None] | None = None` argument called before the container starts.
**Review Focus:** argv shape with and without network (tests/test_sandbox.py stays green unchanged); bad network value raises; `Proc.name` matches the `--name` in argv.
**Notes:** wiring `network=settings.sandbox_network` into where `DockerRunner` is constructed belongs to T4 (worker.py) or app.py (T5); grep the constructor call and name it in your DONE report.

### T2 previews core · Complexity 4 · Est. context 35k
**Owns:** src/slcloud/previews.py, tests/test_previews.py
**Components:** 1
**LOC owned:** 260
**Tests:** fast
**Model:** sonnet
**Consumes:** Settings.preview_domain (T0) · table `sandboxes` (T0)
**Produces:** previews.parse_preview_host, previews.preview_url, previews.previews_for, previews.detect_previews, previews.detect_preview, previews.sign, previews.verify, previews.preview_key, previews.bare_host: ports of PROTO `proto/hosts.py`, `proto/detect.py`, `proto/tokens.py` with the same signatures and behavior, except detection: `detect_previews(event) -> [(port, label)…]`, one per announce in one Bash call (`detect_preview` = the first), counted only at a command position (first in a simple command after only `VAR=val`, `env`/`exec`/`command`/`nohup`, shell keywords or `bash`/`sh`; `\<newline>` joined, comments dropped, heredoc bodies (`<<`/`<<-`, quoted or not; not `<<<`, nor a shift in `$((…))`/`((…))`) skipped through their delimiter line, `"$(…)"` inside double quotes and `sh -c '…'` bodies parsed as command lines; first 16 KB only, linear time; `echo`/`printf`/`grep` arguments never match), on the command as masked for secrets. Accepts bare `superlite-cli`, a path ending in it and a quoted path (`bash "$…/superlite-cli"`); `$CLI` is not recognised. Port ASCII 1-65535, no leading zero. Label ends at the end of its command, at `< >` or a space plus fd digit before a redirect; cleaned (controls dropped, one quote pair stripped, 60 chars). See `previews._PATTERN`.
**Produces:** previews.record_sandbox(store, task_id: str, container: str) -> None; previews.clear_sandbox(store, task_id: str, container: str) -> None (deletes only when the row still names that container); previews.live_container(store, task_id: str) -> str | None; previews.announced_ports(store, task_id: str) -> set[int] (from `preview` events)
**Produces:** previews.url_template(settings) -> str
e.g. url_template(public_url "https://cloud.example.com", preview_domain "preview.cloud.example.com") -> "https://{id}-{port}.preview.cloud.example.com/"
e.g. url_template(local defaults) -> "http://{id}-{port}.preview.localhost:8787/"
**Review Focus:** port PROTO tests/test_hosts.py, test_detect.py, test_tokens.py; registry tests: clear by another container is a no-op, live_container None after clear, announced_ports reads only `kind="preview"`.

## Section: server

### T3 preview proxy · Complexity 6 · Est. context 33k
**Owns:** src/slcloud/preview.py, tests/test_preview_proxy.py
**Components:** 1
**LOC owned:** 330
**Tests:** slow
**Model:** sonnet
**Consumes:** parse_preview_host, verify, sign, bare_host, live_container, announced_ports (T2)
**Produces:** preview.make_preview_app(domain, key, public_url, resolve, announced, can_view, client=None, run_ref=None, session_ok=None) -> ASGIApp: port of PROTO `proto/proxy_http.py`, `proto/proxy_ws.py` and `callback_app` from `proto/handoff.py` (at `/__slcloud/auth` and `/__slcloud/start` on the preview host). `run_ref(task_id) -> str` gives the stopped page's run link.
**Produces:** preview.store_resolvers(store, settings) -> tuple[resolve, announced, can_view, run_ref]: `resolve(task, port)` = `f"{live_container}:{port}"` or None; `can_view(member, task)` = `runs.get_run(..., need="view")`, False on any denial, rechecked per request.
**Review Focus:** protocol, auth, state. Port PROTO test_proxy_http.py, test_proxy_ws.py and the callback half of test_handoff.py; `store_resolvers` against a real Store with a viewer, an outsider and a `sandboxes` row. Websocket gate failures close 4401/4404; connect error = 503 page.

### T4 worker · Complexity 6 · Est. context 27k
**Owns:** src/slcloud/worker.py, tests/test_worker_preview.py
**Components:** 1
**LOC owned:** 90
**Tests:** slow
**Model:** sonnet
**Consumes:** DockerRunner(..., network) and Proc.name, on_name (T1) · detect_previews, record_sandbox, clear_sandbox, url_template, preview_url (T2)
**Produces:** worker records `record_sandbox` on container start, `clear_sandbox` on every exit path, and at worker start and every `sandbox_sweep_every` (60 s) clears only dead `sandboxes` rows, absent from the runtime or exited and older than `SANDBOX_GRACE_S` (`previews.clear_dead_sandboxes`; runtime unreachable or no `live_names` on the runner: nothing cleared); each announce `detect_previews` finds in a `tool` event emits its own `add_live_event(task, "preview", {"port","label","url"})`; sandbox env `SLCLOUD_PREVIEW_URL` = url_template with `{id}` filled; first-turn prompt line "To share a running server for testing, run `superlite-cli preview <port> [label]` after it listens on 0.0.0.0."; `DockerRunner` gets `network=settings.sandbox_network` where it is built.
**Review Focus:** FAKE_CLAUDE emits a Bash tool event `superlite-cli preview 3000 web` and gets exactly one `preview` event with the URL; the row exists during the turn and is gone after, also when the turn raises; tests/test_worker.py stays green.

### T6 session cookie, server side · Complexity 3 · Est. context 23k
**Owns:** src/slcloud/webauth.py, src/slcloud/webapi/common.py, src/slcloud/webapi/account.py, tests/test_host_cookie.py
**Components:** 1
**LOC owned:** 45
**Tests:** fast
**Model:** sonnet
**Produces:** webapi.common.cookie_name(public_url: str) -> str: `"__Host-sid"` when the scheme is https, else `"sid"`. Set, read and delete use it. On https, silent swap (no sign-out): with no `__Host-sid`, a plain `sid` whose session predates the cutover is accepted and reissued as `__Host-sid`, except on requests with `Sec-Fetch-Site: same-site` or `cross-site`; a newer plain `sid` is ignored. The cutover is stamped at server start (`app.build`). (Changed in review: was one sign-out on deploy; residual 12 h login-CSRF window in SECURITY.md.) `webauth.COOKIE` stays exported.
**Review Focus:** auth. https Set-Cookie is `__Host-sid`, Secure, Path=/, no Domain; http keeps `sid`; sign-out deletes the right one; tests/test_webauth.py and test_webapi_account.py stay green.

### T11 session cookie, web side · Complexity 2 · Est. context 20k
**Owns:** web/middleware.ts, web/lib/server.ts, web/tests/middleware-host-cookie.test.ts
**Components:** 1
**LOC owned:** 30
**Tests:** fast
**Model:** sonnet
**Produces:** middleware treats `__Host-sid` or `sid` as signed in; `server.ts` forwards whichever is present under its own name.
**Review Focus:** both names pass; neither redirects to sign-in; web/tests/middleware.test.ts stays green.

### T5 handoff and Caddy ask · Complexity 5 · Est. context 30k
**Owns:** src/slcloud/webapi/preview_auth.py, tests/test_preview_auth.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Consumes:** parse_preview_host, sign, preview_key, bare_host, announced_ports (T2) · cookie_name (T6)
**Produces:** preview_auth.routes(store, settings) -> list[Route]: `GET /web/api/preview-auth?host=&to=&n=[&r=1]` ports PROTO `main_routes` with `webauth.session_principal` and `runs.get_run(need="view")`; signed out with `Sec-Fetch-Site` `cross-site`/`same-site` -> a `no-store` bounce page that re-navigates once from the main host (so the Strict session cookie is sent); otherwise signed out -> 302 `<public_url>/signin?next=<path?query>`. `GET /internal/preview-ask?domain=<host>` -> 200 when the host parses and the port is announced, else 404; refused when `x-forwarded-for` is present.
**Review Focus:** auth. Port PROTO main-host tests from test_handoff.py; evil host -> 400; `to` sanitised; ask allow and deny.

### T12 front routing · Complexity 4 · Est. context 28k
**Owns:** src/slcloud/app.py, tests/test_preview_routing.py
**Components:** 1
**LOC owned:** 70
**Tests:** slow
**Model:** sonnet
**Consumes:** make_preview_app, store_resolvers (T3) · preview_auth.routes (T5)
**Produces:** `_Front`: (1) client IP in `settings.sandbox_subnet` -> 403 (http) or close (websocket) on every host; (2) a preview Host -> the preview app; (3) else unchanged. `build()` mounts `preview_auth.routes`.
**Review Focus:** routing. Subnet refusal both scopes; preview host never reaches the web proxy; empty subnet refuses nothing; existing app tests stay green.

### T7 previews in run JSON · Complexity 3 · Est. context 30k
**Owns:** src/slcloud/runviews.py, src/slcloud/api.py, tests/test_run_previews.py
**Components:** 1
**LOC owned:** 50
**Tests:** fast
**Model:** sonnet
**Consumes:** previews_for, live_container (T2)
**Produces:** `view_run` adds `previews: list[{port,label,url,live}]` for access view or more; absent for `none`. New bearer route `GET /api/runs/{ref}` (not on main; registered last so the specific `/api/runs/{ref}/…` routes match first) returns `view_run` with `previews`.
e.g. one `preview` event (3000, "web") plus a `sandboxes` row -> [{"port":3000,"label":"web","url":"http://<hex>-3000.preview.localhost:8787/","live":True}]
**Review Focus:** field only added; live flips with the row; tests/test_runviews.py and test_api_runs_pane.py stay green.

## Section: web and deploy

### T8 web feed line · Complexity 3 · Est. context 27k
**Owns:** web/lib/sse.ts, web/lib/types.ts, web/components/RunFeed.tsx, web/tests/run-preview-feed.test.tsx
**Components:** 1
**LOC owned:** 50
**Tests:** fast
**Model:** sonnet
**Produces:** `"preview"` in `KINDS`; types `PreviewEvent {port,label,url}` and `RunPreview {port,label,url,live}`, `RunSummary.previews?: RunPreview[]`; RunFeed renders "Preview: <label or port> → <url>" as a link (`target="_blank" rel="noopener"`).
**Review Focus:** vitest: line renders and links; existing run-detail.test.tsx and live-run-card.test.tsx stay green.

### T13 web run view list · Complexity 3 · Est. context 25k
**Owns:** web/components/RunView.tsx, web/tests/run-preview-list.test.tsx
**Components:** 1
**LOC owned:** 40
**Tests:** fast
**Model:** sonnet
**Consumes:** RunPreview, RunSummary.previews (T8)
**Produces:** RunView header lists `previews` with a live or stopped badge, from `@astryxdesign/core` components RunView already uses; nothing when empty.
**Review Focus:** live and stopped render; no new UI library.

### T9 compose and Caddy · Complexity 3 · Est. context 25k
**Owns:** compose.yaml, compose.podman.yaml, Caddyfile, tests/test_deploy_preview.py
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Model:** sonnet
**Consumes:** Settings.sandbox_network (T0)
**Produces:** compose.yaml defines network `slcloud-sandbox` (subnet `10.89.42.0/24`), attaches `server`, passes `SLCLOUD_SANDBOX_NETWORK`, `SLCLOUD_SANDBOX_SUBNET`, `SLCLOUD_PREVIEW_DOMAIN` to server and worker, and `SLCLOUD_PREVIEW_DOMAIN` to caddy (default `preview.${SLCLOUD_DOMAIN}`). compose.podman.yaml only repeats the network declaration; attachment and env come from its merge with compose.yaml. Caddyfile: global `on_demand_tls { ask http://server:8787/internal/preview-ask }`, site `*.{$SLCLOUD_PREVIEW_DOMAIN}` with `tls { on_demand }` -> `reverse_proxy server:8787`. Dockerfile.worker installs a `/usr/local/bin/superlite-cli` PATH shim to `/opt/superlite`, so agents run the bare command.
**Review Focus:** yaml parses; Caddyfile has the site and `ask`; tests/test_deploy.py stays green.

### T14 docs · Complexity 2 · Est. context 20k
**Owns:** README.md, SECURITY.md
**Components:** 1
**LOC owned:** 50
**Tests:** fast
**Model:** sonnet
**Consumes:** compose network slcloud-sandbox (T9)
**Produces:** README: wildcard DNS, optional wildcard cert (DNS-provider Caddy build), separate registrable preview domain for production, local `*.preview.localhost`, the env vars. SECURITY.md: network, subnet refusal (a sandbox reaching the public URL is an anonymous client; sandboxes can reach each other's ports), cookie scoping, `__Host-sid` and its swap window.
**Review Focus:** tests/test_docs.py stays green.

### T15 web run JSON passes settings (fix F-T7-1) · Complexity 1 · Est. context 15k
**Owns:** src/slcloud/webapi/runs.py, src/slcloud/webapi/operator_routes.py, tests/regression/test_f_t7_1_web_previews.py
**Components:** 1
**LOC owned:** 30
**Tests:** fast
**Model:** sonnet
**Consumes:** view_run (T7)
**Produces:** the web run JSON (`run_get`, operator run view) includes `previews` by passing `settings` to `view_run`.
**Review Focus:** regression test; tests/test_webapi_runs.py stays green.

### T16 sign-in returns to server routes with a full navigation · Complexity 1 · Est. context 15k
**Owns:** web/app/signin/page.tsx, web/tests/signin-next-server-route.test.tsx
**Components:** 1
**LOC owned:** 20
**Tests:** fast
**Model:** sonnet
**Consumes:** preview_auth.routes (T5)
**Produces:** after sign-in, a `safeNext(next)` target under `/web/api/` uses `window.location.assign` (full page load, so the Python 302 chain to the preview host runs); other targets keep `router.push`.
**Review Focus:** both branches tested; signin-page.test.tsx and login-seam.test.tsx stay green.

### T17 probe entry (fix F-FR-1) · Complexity 2 · Est. context 20k
**Owns:** tests/probe_entry.py, tests/test_probe_entry.py
**Components:** 1
**LOC owned:** 90
**Tests:** fast
**Model:** sonnet
**Consumes:** `_Front` routing (T12)
**Produces:** tests.probe_entry.build() -> a probe server over the real app, seeded with a member, a run, a `preview` event and a `sandboxes` row.
**Review Focus:** no stubs in `src/`; smoke test builds it.

## Section: seam

### T10 worker-to-proxy end-to-end · Complexity 5 · Est. context 30k
**Owns:** tests/test_preview_e2e.py
**Components:** 1
**LOC owned:** 200
**Tests:** slow
**Model:** sonnet
**Consumes:** worker preview event (T4) · `_Front` routing (T12) · previews field (T7)
**Produces:** port of PROTO tests/test_acceptance.py against `app.build()` with the process sandbox and FAKE_CLAUDE emitting `superlite-cli preview <port> web`; a local upstream (counter page plus `/ws` echo) replaces the container via a test-only `resolve` override. Checks 1-5: event and run JSON, page and websocket echo through the proxy, signed out to sign-in, outsider 404, stopped 503 after the row is cleared.
**Review Focus:** no stubs in `src/`.

## Review Focus

- Auth and routing: open redirect, cookie tossing, token replay across hosts, Host-header SSRF (only announced ports on the recorded container), subnet refusal on every scope.
- **Probe entry:** serve=tests.probe_entry.build

## After this plan

- Plugin side (iha2/superlite, worktree from origin/main): `preview.py` with the local fallback, skill-doc note, runs_app `o`, tests. Own plan, after this one is green.
- `SUPERLITE_VERSION` bump once the human tags the plugin release.
- Real-engine check: Podman DNS and gVisor on `slcloud-sandbox`.
