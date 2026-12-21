# Security

## Reporting a vulnerability

Do not open a public issue for a security problem. Report it privately through the repository's security advisory page. Include the version, the steps to reproduce, and the impact you expect.

## Supported versions

Security fixes go to the newest 0.1.x release.

## Security model

**Agent runs.** Claude runs do not use `--bare`, because superlite needs its plugin hooks and the Skill and Task tools. The cloned repo is untrusted, so the adapter passes `--setting-sources user` and `--strict-mcp-config`: a repo's `.claude/settings.json` hooks and its `.mcp.json` servers never load, and only the superlite plugin from `--plugin-dir` does. The repo's `CLAUDE.md` is still read as project guidance. Runs use `--permission-mode bypassPermissions` with `IS_SANDBOX=1`: nobody can approve a prompt in a headless run, so the agent can run any command inside its sandbox, and the sandbox container is the boundary. Earlier versions of the adapter passed `--bare`, which also kept repo hooks out but left only Bash, Edit and Read, so superlite never actually ran. See `docs/notes/2026-11-23-headless-superlite-runs.md`.

**Sandboxes.** A task sandbox receives only its own working directory, mounted at `/work`, the one API key for that task's provider, and fixed non-secret settings the agent needs (`IS_SANDBOX=1` for Claude). It gets no other host environment variables and no other host paths. Because the agent can run any command, anything in the sandbox, including that API key, is reachable by code the agent runs. Prompt injection from repo content could send the key out. Prefer a spend-limited key, and consider gVisor (`SLCLOUD_GVISOR=1`) and restricted egress. Sandboxes have network access, so an agent can reach any host the worker can reach. Run the server on a network that you trust for that.

**Run previews.** Sandboxes run on a dedicated network (`SLCLOUD_SANDBOX_NETWORK`, `slcloud-sandbox` in Compose). The server proxies preview traffic to a sandbox's announced ports, and it refuses requests whose source address is in `SLCLOUD_SANDBOX_SUBNET`, so code in a sandbox cannot call the server's API or a preview directly (by `server:8787` or the server's address on that network). A sandbox can still reach the public URL through the host, like any internet client: there it has no session, no `slc_preview` cookie and no API token, so it gets what a stranger gets. Preview access is checked on every request: the `slc_preview` cookie is host-only (one preview host, never the parent domain), HttpOnly, SameSite=Lax and never sent to the dev server, preview access is exactly run view access (operators, who can view any workspace's runs, can open its previews; a locked or removed member cannot), and the viewer's access to the run, operator role included, is re-checked on each request and every 5 seconds on an open websocket, so removing a share or an operator role ends access at once for new requests and within 5 seconds on an open websocket. A handoff token that sets the cookie lives 60 seconds. `Set-Cookie` headers with a `Domain` from the dev server are dropped. These checks protect previews from browsers, not from other runs: every sandbox is on the same network, so code in one sandbox can reach each other sandbox's listening ports directly. Do not put secrets behind a preview port.

**Session cookie name.** Previews live on sibling hosts of the app, and a dev server run by an agent can set cookies for the parent domain. On https the session cookie is therefore `__Host-sid`: the `__Host-` prefix makes browsers accept it only with `Secure`, `Path=/` and no `Domain`, so no other host can overwrite it. A separate preview domain would also work but is not always available, and ports do not isolate cookies. Over http (local use) the cookie stays `sid`. A plain `sid` from before this change is swapped for `__Host-sid` by the server on the next request, so nobody is signed out. The swap is skipped when the request's `Sec-Fetch-Site` is `same-site` or `cross-site`. That narrows, but does not close, one risk for the first 12 hours after the deploy (the session lifetime, after which no pre-deploy session is left): preview code can set a parent-domain `sid` holding an attacker's own pre-deploy session, and a browser that is signed out may later have it swapped in on an ordinary visit, signing that browser in as the attacker. It needs the attacker to be a member with a session from before the deploy and the victim to be signed out and able to open the attacker's preview. Deployers who want no window can sign everyone out at deploy by clearing sessions.

**Process runner (dev and test only).** `SLCLOUD_SANDBOX=process` runs the agent as a plain process on the host: there is no container boundary, yet Claude still gets `--permission-mode bypassPermissions` and `IS_SANDBOX=1`. The agent can run any command with the worker's own privileges and read everything the worker user can. Never use `process` for untrusted repos or on a shared or public server. The default is `docker`. Under `process`, `HOME` is a per-run directory beside the checkout (never the checkout), so the repo cannot supply the agent's "user" settings, and the agent works in the run directory instead of `/work`.

**Docker socket.** The worker service mounts `/var/run/docker.sock` so it can start sandbox containers. Access to the Docker socket is equivalent to root on the host. Treat the worker as privileged. Sandbox containers never mount the socket. Only the `worker` service in `compose.yaml` mounts it.

**API keys.** Provider API keys are encrypted at rest with `SLCLOUD_MASTER_KEY`. Anything that lists or displays a key shows its last 4 characters only. Keys never appear in logs, events, errors or API output. Keep `.env` out of version control. The master key must be high-entropy. Generate it with `openssl rand -hex 32`. In 0.1 the vault key is derived as the SHA-256 of the master key, with no salted KDF, so a weak master key can be brute-forced from the stored ciphertext. If the master key is lost, the stored keys cannot be decrypted, and you must set them again.

**Tokens.** Workspace tokens are shown once, when they are created. The server stores only their SHA-256 hashes.

## Hardening for a public server

- Serve slcloud behind HTTPS and set `SLCLOUD_URL` to the `https://` address.
- Give each member their own token, and use the member role unless the person must administer the workspace.
- Limit who can reach the server. The worker's Docker socket access is the main host-level risk.
