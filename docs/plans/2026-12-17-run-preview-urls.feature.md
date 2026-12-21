# Feature plan: run preview URLs

**Spec:** docs/plans/2026-12-17-run-preview-urls.spec.md

## Goal

Some agents start something viewable in their sandbox, such as a dev server or the app under construction. Anyone who can view the run gets a link to it through the superlite-cloud domain while the sandbox is up. This is for the people who review or steer runs: they no longer need to pull the branch to see the result.

## What changes

- **Agent command:** `superlite-cli preview <port> [label]` prints the preview URL. The worker sees the command in the agent's tool stream and adds a `preview` event `{port, label, url}`.
- **URL:** `https://<id>-<port>.preview.<SLCLOUD_DOMAIN>` (locally `http://<id>-<port>.preview.localhost:8787`), where `<id>` is the task id's 12 hex characters.
- **Server:** Host-based routing in `_Front`. Preview hosts go to a new HTTP and websocket reverse proxy that dials `<run container>:<port>` on the `slcloud-sandbox` network.
  - Auth is a handoff through the main host that sets a host-only preview cookie (`__Host-slc_preview` on https, `slc_preview` on http).
  - With no live sandbox, the proxy serves a "Preview stopped" page (503). An unannounced port or a run the user cannot see gets 404.
- **Bearer and web APIs:** run JSON gains `previews: [{port, label, url, live}]`.
- **Web run page:** a preview list in the run header and a feed line for `preview` events, built from Astryx components.
- **Agent knows about it:**
  - The first-turn cloud run prompt always gets one hint line (no enable switch): listen on 0.0.0.0, announce each port with `superlite-cli preview <port> [label]`.
  - The plugin skill docs carry the same note.
  - Outside a cloud run (`SLCLOUD_PREVIEW_URL` unset), the command prints the localhost URL (`preview: <label> http://localhost:<port>/`) and exits 0.
- **Runs TUI (plugin):** `o` opens the newest preview (a stopped one shows the server's "Preview stopped" page), else shows the hint "no preview for this run". It never opens the run page.
- **Deploy:** a compose `slcloud-sandbox` network with a fixed subnet. The server and the sandboxes join it; the server refuses clients from that subnet. Caddy gets a `*.{$SLCLOUD_PREVIEW_DOMAIN}` site with on-demand TLS gated by an `ask` endpoint; compose passes `SLCLOUD_PREVIEW_DOMAIN` to caddy, default `preview.${SLCLOUD_DOMAIN}`. Dockerfile.worker installs a `/usr/local/bin/superlite-cli` PATH shim to `/opt/superlite`, so agents run the bare command. The README documents `SLCLOUD_PREVIEW_DOMAIN`, the network and the agent rule "listen on 0.0.0.0".

## Acceptance checks

1. In a running run, the agent runs `superlite-cli preview 3000 dashboard` with a server on 0.0.0.0:3000. The run feed shows "Preview: dashboard" with a working link.
2. A signed-in viewer opens the link and sees the app. Editing a file in a Vite dev server live-reloads the page (HMR websocket through the proxy).
3. A signed-out browser is sent to sign in and lands back on the preview. A signed-in user who cannot view the run gets 404.
4. After the sandbox exits (turn over, run waiting, done or cancelled), the link shows "Preview stopped" with a link to the run.
5. The web run page lists the previews, live or stopped. In the runs TUI, `o` on that run opens the preview.
6. From inside a sandbox, requests to the server, by name or by its IP on the sandbox network, are refused.
7. Locally, `http://<id>-3000.preview.localhost:8787` works with no Caddy. The https profile serves the wildcard host over TLS.
8. All existing tests pass.

## Code map

**Stand-up.** `slcloud serve`, which is uvicorn on :8787 (cli.py:362), and `slcloud worker` (app.py:165). Both are compose services on the same engine as the sandboxes. Only the worker has the engine socket. The two processes share only SQLite. `web` is Next on :3000 behind `webproxy`. Caddy (profile `https`) is `{$SLCLOUD_DOMAIN} → server:8787`.

**Touched, with seams**
| Area | File(s) | Seam |
|---|---|---|
| Container launch | src/slcloud/sandbox.py `DockerRunner.argv/start/run` (:180-231) | add `--network <net>`; return or record the `slcloud-<uuid12>` name; `Proc` gains `.name` |
| Worker | src/slcloud/worker.py `_Sandbox.start` (:263-288), `_run_task` (:388, events loop :466-489) | record the live container per task on start and clear it on exit; detect `superlite-cli preview` in `tool` events and emit `preview` |
| Capture | src/slcloud/capture.py `_KINDS` (:20) | leave as is: the worker emits `preview` with `add_live_event`, like `question` and `plan` |
| Store | src/slcloud/store.py SCHEMA, migrate.py | new table `sandboxes(task PK, container, started)` |
| Settings | src/slcloud/config.py | `preview_domain`, `sandbox_network`, `sandbox_subnet` |
| Front router | src/slcloud/app.py `_Front` (:58-74), `build()` | Host check first: preview host → preview app; client IP in the sandbox subnet → 403 for every scope |
| Proxy | new src/slcloud/preview.py (template: webproxy.py `make_proxy`) | HTTP streaming plus websocket relay; upstream Host `localhost:<port>`; set-cookie passes through minus `Domain=`; no DENY header |
| Auth handoff | new route on the main host (webapi), src/slcloud/webauth.py `session_principal`, runs.py `get_run(need="view")` | signed token from `master_key`, TTL 60 s, bound to host, member and the starting browser (nonce of a host-only `__Host-slc_preview_state` cookie, checked by the callback); cookie `__Host-slc_preview` on https (only that name read there) or `slc_preview` on http, host-only, HttpOnly, Secure on https, SameSite=Lax |
| Run JSON | api.py:130 (run url), runviews.py, webapi/runs.py | add `previews` |
| Web | web/lib/sse.ts `KINDS` (:10-14), web/lib/types.ts `RunEvent`/`RunSummary`, web/components/RunFeed.tsx switch (:10), RunView.tsx (:166, :349) | `preview` kind, feed line, header list |
| Deploy | compose.yaml, compose.podman.yaml, Caddyfile, README.md:208, Dockerfile.worker | network, Caddy site plus `ask`, env, `superlite-cli` PATH shim, `SUPERLITE_VERSION` bump after the plugin ships |
| Plugin (other repo) | `$P/skills/swarm/scripts/preview.py` (new), runs_app.py `_browser` (:310), `event()` (:137), cloud_client.py | CLI command; TUI `o` |

**Frozen interfaces:** `/api/runs*`, `/api/events`, `/web/api/*` (fields only added), the `events` table shape, `Capture` kinds, `DockerRunner.argv` injection checks, the `sid` cookie semantics (apart from any hardening chosen in Decisions), `webproxy.make_proxy`.

**Tests to extend:** tests/test_sandbox.py (argv shape, `--network`), test_worker.py (FAKE_CLAUDE emits a preview command and gets a `preview` event; container recorded and cleared), test_webproxy.py-style tests for preview.py (httpx MockTransport plus a real local upstream for websockets), test_deploy.py (network, Caddy site), test_api_runs_pane.py (`previews` field), web vitest run-detail / live-run-card.

**Conventions:** plain pytest functions with fixtures, fakes injected through constructors, settings in a frozen dataclass plus `load_settings`. Web is Next 15 / React 19 with `@astryxdesign/core` components and CSS modules (the UI component set to keep), with hand-written TS types. New dependencies: `websockets`, which is both the client and the uvicorn websocket server.

## Decisions

- Decided: a preview is live only while a sandbox container of the run is up. For Claude, Gemini and Cursor that means during a turn; for Codex, the whole running phase. While a run waits or after it ends, the URL shows "Preview stopped". A long-lived container per run is a possible follow-up.
- Decided: both repos are in this flow. The cloud side is built here. The plugin side (`preview.py`, the feed line, TUI `o`) goes in a worktree cut from main of `/mnt/c/Users/CWogu/source/repos/superlite`. After that, `SUPERLITE_VERSION` in Dockerfile.worker is bumped to the plugin release, which the human tags.
- Decided: on https the session cookie becomes `__Host-sid`, which a subdomain cannot plant. No forced sign-out: on https, with no `__Host-sid`, a plain `sid` whose session predates the cutover is accepted and reissued as `__Host-sid`; a newer plain `sid` is ignored. The cutover is stamped at server start (`app.build`). The swap is skipped on requests with `Sec-Fetch-Site: same-site` or `cross-site`; the residual 12 h login-CSRF window is documented in SECURITY.md (the human ruled out a second domain and a separate port). Code comments record the reason. http and localhost keep `sid`. The Next middleware cookie check accepts both names.
- Decided: affected tests only at finish, not the full suite.
- Decided: operators can open previews of any run they can view (the human chose preview access = run view access, operators included).
- Ruling: the worker detects the preview from the agent's `tool` event command, not from a file channel. `previews.detect_previews(event) -> [(port, label)…]` finds every announce in one Bash call, and the worker emits one `preview` event each. The worker runs detection on the command after the same secret masking and redaction Capture applies, so a label never carries a key. An announce counts only at a command position: first in a simple command (split at unquoted `; & | && || ( ) { }` and newlines; a `$(...)` or backtick substitution is one word of the outer command and its body is parsed as commands of its own), after only `VAR=val`, `env`/`exec`/`command`/`nohup`, shell keywords or `bash`/`sh`; `\<newline>` continuations are joined, unquoted `#` comments are dropped, heredoc bodies (`<<`/`<<-`, quoted or not; not `<<<`, nor a `<<` shift inside `$((…))`/`((…))`) are skipped through their delimiter line, and `"$(…)"`/`` "`…`" `` inside double quotes and `bash|sh -c '…'` bodies (Codex wraps commands so) are parsed as command lines of their own. Only the first 16 KB of a call is parsed and every step is linear in its length. `echo`/`printf`/`grep` arguments and comments never match. It accepts bare `superlite-cli`, any path ending in it, and a quoted path (`bash "$…/superlite-cli"`); `$CLI` is not recognised. Port: ASCII digits 1-65535, no leading zero. The label ends at the end of the command, at `< >`, or at a space plus fd digit before a redirect, then is cleaned (controls dropped, one quote pair stripped, 60 chars). See `previews._PATTERN`. It works for every driver's shell tool (Claude/Codex `Bash`, Cursor `shellToolCall`, Gemini `execute`; see `previews._BASH_TOOLS`), and the plugin command only prints the URL. The env var `SLCLOUD_PREVIEW_URL` (a template with `{port}`) is passed into the sandbox for it.
- Ruling: TLS is Caddy on-demand TLS for `*.{$SLCLOUD_PREVIEW_DOMAIN}`, with `ask` pointing at the server, which allows only hosts of announced previews. It works with the stock Caddy image. A true wildcard certificate needs a DNS-provider build, which is documented as optional.
- Ruling: one shared `slcloud-sandbox` network. Sandboxes can reach each other's ports on it, as they already could on the default bridge, so this is no regression. The server refuses clients from that subnet on every scope; a sandbox reaching the public URL through the host is an anonymous client.
- Ruling: only announced ports are proxied. The upstream Host is `localhost:<port>` so Vite's host check passes. The stopped page suggests "listen on 0.0.0.0".
- Prototype decides: the look of the feed line, the header preview list and the stopped page.

## Prototype scope

Level L1, in the sandbox folder, real code read in place and never edited.
- **Keep (real logic, written new):**
  - the preview host parser and router branch
  - `preview.py`: HTTP and websocket proxy, stopped page, the auth handoff with token and cookie
  - the preview-command detector for tool events
  - the `previews` field builder
  - the web feed line and header list, using Astryx components
- **Stub:**
  - Docker: the "sandbox" is a local process on a random port, and the container name maps to `127.0.0.1:<port>` through a fake resolver.
  - The store: an in-memory sandboxes table.
  - Sign-in: a fixed viewer and a non-viewer.
  - The worker loop: feed canned Claude stream lines.
- **Out of the prototype:** compose networks, Caddy, the `__Host-` rename, the plugin repo. These are integration-only, mechanical and covered by deploy tests.
- **Try-out:** a small app with a websocket echo and a counter page behind `http://<id>-3000.preview.localhost:<port>`. Check: signed in, signed out, wrong user, stopped.

## Integration outline

Worktree: this one (`feature/MD-567-run-preview-urls`). One task per module, with the frozen interfaces above.
1. config + store migration (`sandboxes` table, settings)
2. sandbox.py: `--network`, `Proc.name`
3. worker: record and clear the container, the preview detector, env `SLCLOUD_PREVIEW_URL`, the run-prompt line
4. preview.py proxy plus `_Front` routing and the subnet refusal, ported from the prototype
5. auth handoff route, the `__Host-sid` rename and middleware.ts
6. `previews` in the run JSON (bearer and web)
7. web: `KINDS`, types, RunFeed line, RunView list
8. deploy:
   - compose network with a fixed subnet (both files), Caddy site plus `ask`, README, SECURITY.md, test_deploy
   - docs recommend a wildcard certificate (Caddy DNS-provider build) and a separate registrable preview domain for production
   - verify Podman DNS (netavark/aardvark) and gVisor on the network
9. plugin repo (separate worktree): `preview.py` with the local fallback, the skill-doc note, runs_app `o`, tests; then the Dockerfile.worker version bump
10. seam check: a worker-to-proxy end-to-end test with FAKE_CLAUDE plus a local upstream, and the prototype's acceptance tests as the target
