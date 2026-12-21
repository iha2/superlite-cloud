# Spec: run-preview-urls

## Intent

An agent building a web app in its sandbox has no way to show it. A reviewer has to pull the branch and run it locally. Run preview URLs let the agent announce a port. The run's viewers then open that port through the superlite-cloud domain while the sandbox is up, with the same access rule as the run page.

## Goals

- The agent runs `superlite-cli preview <port> [label]`, and the run gets a `preview` event `{port, label, url}`.
- `https://<run>-<port>.preview.<domain>` (locally `http://<run>-<port>.preview.localhost:<port>`) proxies HTTP and websockets (HMR) to that port in the run's live sandbox.
- Only principals with **view** on the run get through. Everyone else is sent to sign in or gets a 404.
- The link shows in the run feed, on the web run page and in the runs TUI (`o` opens it).
- When no sandbox is up for the run, the URL shows a clear "Preview stopped" page linking back to the run.

## Non-goals

- Keeping a sandbox alive only to serve a preview (see Decided: lifetime).
- Public or anonymous preview links. Sharing goes through run membership.
- Raw TCP or non-HTTP protocols. Ports the agent did not announce.
- Changing how agents, images or turns are launched, apart from the network flag and the container name being recorded.

## Constraints

- The sandbox still cannot use the server directly. A request that reaches the server from the sandbox subnet is refused, whatever its Host. A sandbox reaching the public URL through the host is an anonymous client (no session, no preview cookie, no token). Sandboxes can reach each other's ports on the shared network (see SECURITY.md).
- The proxy only dials the recorded container of that run, on the announced port. It never dials a host taken from the request.
- The main session cookie is never sent to, read by or plantable from preview hosts (`__Host-sid` on https). Preview auth is a separate host-only cookie that is stripped before proxying.
- Existing bearer, cookie and SSE APIs keep their shapes. Fields are only added.
- Works on Docker and on Podman (the compose.podman.yaml path).

## Done looks like

1. In a running run, the agent runs `superlite-cli preview 3000 dashboard` with a server listening on 0.0.0.0:3000. The feed shows "Preview: dashboard → <url>".
2. A signed-in viewer opens the URL and sees the app. A Vite dev server's HMR websocket connects and live-reloads.
3. A signed-out browser is sent to sign in, then lands back on the preview. A signed-in user without view on the run gets 404.
4. After the sandbox exits (turn ends, run waiting or finished), the URL returns the "Preview stopped" page (HTTP 503) with a link to the run.
5. The web run page lists the run's previews, each marked live or stopped. In the runs TUI, `o` on a run with a preview opens it.
6. From inside a sandbox, `curl http://server:8787/` and requests to the server's IP on the sandbox network are refused.
7. Locally, `http://<run>-3000.preview.localhost:8787` works without Caddy. With the https profile, Caddy serves `*.<SLCLOUD_PREVIEW_DOMAIN>` (default `preview.<SLCLOUD_DOMAIN>`) over TLS.
8. All existing tests pass.

## Decided

| Item | Value |
|---|---|
| Event kind | `preview`, data `{port:int, label:str, url:str}`; a re-announced port replaces the label |
| URL host | `<id>-<port>.preview.<domain>`, where `<id>` is the 12 hex characters of the task id |
| Domain setting | `SLCLOUD_PREVIEW_DOMAIN`, default `preview.<host of SLCLOUD_URL>` |
| Network | a user-defined `slcloud-sandbox` network with a fixed subnet; sandboxes and the server join it; the server refuses clients from that subnet |
| Upstream address | the run's recorded container name, resolved by the network's DNS, plus the port |
| Access | `runs.get_run(..., need="view")`, rechecked on every request |
| Preview auth | a redirect handoff through the main host mints a short-lived signed token, then a host-only preview cookie on the preview host (`__Host-slc_preview` on https, so a sibling preview cannot plant or shadow it; `slc_preview` on local http); both are bound to the originating web session (a keyed hash, never the sid), so signing out, session expiry or signing in as another account (a sign-in revokes the session the browser had) ends preview access (open websockets within 5 s). The handoff is also bound to the browser that started it: the preview host first sets a short-lived host-only state cookie (`__Host-slc_preview_state` on https) whose nonce the token carries, and the callback sets the preview cookie only when they match, so a handoff URL sent to someone else never signs their browser in as the sender (login CSRF); a miss restarts the flow once, then shows an error page (no redirect loop when cookies are blocked). Proxied responses carry `Cache-Control: private, no-cache` in place of the dev server's caching headers, so no cached copy is reused without the check |
| Lifetime | live only while a sandbox container of the run is up (a turn, or Codex's running phase); waiting or ended means stopped |
| Session cookie | `__Host-sid` on https; `sid` on http. Silent swap, no sign-out: with no `__Host-sid`, a plain `sid` whose session predates the cutover is accepted and reissued as `__Host-sid`; a newer plain `sid` is ignored. The cutover is stamped at server start (`app.build`). The swap is skipped on requests with `Sec-Fetch-Site: same-site` or `cross-site`. Residual: a 12 h login-CSRF window (a planted pre-deploy `sid` swapped in on an ordinary visit), documented in SECURITY.md. A separate registrable preview domain is not available and a port does not isolate cookies, so the prefix is the guard; code comments say why |
| Plugin side | `preview.py` and TUI `o` in the superlite plugin repo, then a `SUPERLITE_VERSION` bump |

## Left to the builder / plan

- Module layout of the proxy, the auth handoff and the event detector.
- How the worker records and clears the run's live container (table or column).
- Markup of the stopped page and the run-page preview list, which is composed from the Astryx components.
- How Caddy gets TLS for the wildcard host.

## Diagrams

```mermaid
sequenceDiagram
  participant A as Agent (sandbox)
  participant W as Worker
  participant S as Server
  participant B as Browser
  A->>A: superlite-cli preview 3000 dashboard
  W->>W: tool event matches -> add_live_event(preview)
  W->>S: (SQLite) sandbox container name for run
  B->>S: GET https://<id>-3000.preview.<domain>/
  S-->>B: 302 main host /preview-auth?…&n=<nonce> + Set-Cookie __Host-slc_preview_state=<nonce> (no preview cookie)
  alt signed out, Sec-Fetch-Site cross-site / same-site
    S-->>B: no-store bounce page, re-navigates once from the main host (Strict cookie now sent)
  else signed out otherwise
    S-->>B: 302 <public_url>/signin?next=<path?query>
  end
  B->>S: main host, session cookie -> view check -> token (carries the nonce)
  S-->>B: 302 preview host /__slcloud/auth?t=…
  alt token nonce = __Host-slc_preview_state
    S-->>B: Set-Cookie __Host-slc_preview (https), state cookie cleared
  else no or other state cookie (handoff URL from another browser)
    S-->>B: no preview cookie; 302 /__slcloud/start -> fresh state, preview-auth once more (r=1); a second miss -> no-store error page
  end
  B->>S: GET / (__Host-slc_preview)
  S->>A: proxy http/ws to <container>:3000 on slcloud-sandbox
  S-->>B: response, or "Preview stopped" 503
```
