# Facts: server and reference

Every fact ends with `(src: path:line)`. Paths are relative to the repo root. Each command, setting, MCP tool and REST route is listed once.

## Install

- Requirements: Docker with Compose, and a git repository tasks can clone (src: README.md:88).
- Steps in order: copy `.env.example` to `.env` and set `SLCLOUD_MASTER_KEY` from `openssl rand -hex 32`; `docker compose up -d --build`; `docker compose exec server slcloud init`; export `SLCLOUD_URL` and `SLCLOUD_TOKEN`; `slcloud key set anthropic`; `slcloud token create <workspace> <role> --member <handle> --email <email>` and `slcloud invite <handle>`; `slcloud connect claude`; `slcloud sync` (src: README.md:90-141).
- The server listens on http://localhost:8787. The worker builds the sandbox image `slcloud-worker:0.1.0` (src: README.md:100-103, compose.yaml:43).
- `slcloud init` prints `token: ...` and `invite: ...`; the token is shown once (src: src/slcloud/cli.py:192, README.md:105).
- The `slcloud` script is `slcloud.cli:main`; version 0.1.0; Python 3.12 or newer (src: pyproject.toml:7,9,26).
- Server image: `python:3.12-slim-bookworm`, exposes 8787, runs `slcloud serve`. It serves the REST API, the setup page and the MCP app at `/mcp` (src: Dockerfile:1-2,18-19).
- The `server` service publishes `127.0.0.1:8787:8787` only (loopback). It bind-mounts `SLCLOUD_DATA` at the same path on host, server and worker (src: compose.yaml:11-18,52).
- Worker image pins the agent CLIs: claude 2.1.325, codex 0.169.0, gemini 0.68.0, cursor 2026.11.13-eacade1, superlite v4.4.0 (src: Dockerfile.worker:5-9).
- The worker also mounts `SLCLOUD_WORK` at the same host path and `/var/run/docker.sock` (src: compose.yaml:55-57).
- Dev install: `uv venv --python 3.12 && uv pip install -e '.[dev]'`; fast tests `.venv/bin/python -m pytest -q -m "not slow"` (src: README.md:182-188).
- Client login on the user's machine: `superlite-cli cloud login`, which looks at `--url`/`--token`, project `.env`, `~/.superlite/.env`, then the clipboard (token only) (src: README.md:26-35).

## Podman

- Set `SLCLOUD_DOCKER_BIN=podman` and point `DOCKER_HOST` at the Podman API socket, for example `unix:///run/user/1000/podman/podman.sock`. `podman info` prints the socket path (src: README.md:173, .env.example:22-26).
- `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `DOCKER_CERT_PATH` and `DOCKER_TLS_VERIFY` are passed through to the container CLI; nothing else from the host environment is (src: src/slcloud/sandbox.py:147-148,160-164).
- The CLI is chosen as the `docker_bin` argument, else `SLCLOUD_DOCKER_BIN`, else `docker` (src: src/slcloud/sandbox.py:157).
- Job secrets reach the container CLI only as `-e NAME` for the sandbox (src: README.md:173).
- `SLCLOUD_DOCKER_BIN` is read from the process environment in `sandbox.py`, not in `config.py` (src: src/slcloud/sandbox.py:157, src/slcloud/config.py:20-37).
- `compose.yaml` mounts `/var/run/docker.sock` into the worker and does not set `SLCLOUD_DOCKER_BIN` or `DOCKER_HOST` itself; `env_file: .env` supplies them (src: compose.yaml:44,57).
- Not documented anywhere in the repo: a Compose recipe for Podman, rootless setup, or a Podman-specific socket mount. Do not state them.

## slcloud commands

Usage string: `slcloud init [name] --member H|token create <ws> <role> --member H [--email E]|member list|rename|email|role|invite H [--email E]|backup FILE|restore FILE|key set <provider>|connect <agent>|sync|serve|worker` (src: src/slcloud/cli.py:15-16). Any other input prints usage and exits 2 (src: src/slcloud/cli.py:322-323).

| Command | Behavior |
|---|---|
| `slcloud init [name] [--member <handle>]` | Creates a workspace (default name `team`) and its admin member; prints `token:` and `invite:`. Without `--member` the handle is `<name>-admin`. Exit 2 on `handle taken` or invalid member (src: src/slcloud/cli.py:179-193, src/slcloud/app.py:286-304) |
| `slcloud token create <workspace> <role> --member <handle> [--email <email>]` | Prints a new token. Role must be `admin` or `member`. The workspace is the id or name. A new handle needs `--email`; an existing member must already have that role (src: src/slcloud/cli.py:194-224, src/slcloud/auth.py:15) |
| `slcloud member list [--workspace W]` | Prints `handle  email  role` per member (src: src/slcloud/cli.py:225-241) |
| `slcloud member rename <handle> <new>`, `member email <handle> <email>`, `member role <handle> <role>` [--workspace W] | Changes a member; `--workspace` is needed when more than one workspace exists (src: src/slcloud/cli.py:225-252) |
| `slcloud invite <handle> [--email E] [--workspace W]` | Prints `invite: <code>`; sets the email first if given. An invite lasts 7 days (src: src/slcloud/cli.py:253-266, src/slcloud/accounts.py:17) |
| `slcloud key set <provider>` | Reads the key from stdin, PUTs `/api/keys/<provider>`; needs `SLCLOUD_URL` and `SLCLOUD_TOKEN`. Prints `<provider> key ending <last4> stored; works: True`. A rejected key is not stored (src: src/slcloud/cli.py:102-120, src/slcloud/setup.py:86-101) |
| `slcloud connect <agent>` | Prints the MCP connect command. Agents: `claude`, `codex`, `gemini`, `cursor` (src: src/slcloud/cli.py:305-310, src/slcloud/connect.py:9-28) |
| `slcloud sync` | Sends new learning rows from the outbox to `POST /api/learn/rows`; keeps a per-URL offset in `~/.config/slcloud/sync.json`. Prints `synced N rows` or `nothing to sync` (src: src/slcloud/cli.py:30-31,65-99) |
| `slcloud backup FILE` | Writes a copy of the database; prints `backup written` (src: src/slcloud/cli.py:164-171) |
| `slcloud restore FILE` | Puts a copy back; prints `restored`. Exit 2 with `refused: ...` when refused (src: src/slcloud/cli.py:164-177) |
| `slcloud serve` | Runs uvicorn on `0.0.0.0:8787` (src: src/slcloud/cli.py:289-293) |
| `slcloud worker` | Runs the task worker loop; polls every 2 seconds when idle (src: src/slcloud/cli.py:294, src/slcloud/app.py:314-322) |

- `connect` output per agent: `claude mcp add --transport http slcloud <url>/mcp --header "Authorization: Bearer <token>"`; `gemini mcp add` with the same shape; codex `export SLCLOUD_TOKEN=<token> && codex mcp add slcloud --url <url>/mcp --bearer-token-env-var SLCLOUD_TOKEN`; cursor prints a `mcpServers` JSON block (src: src/slcloud/connect.py:15-27).
- `serve` and `worker` take no further arguments (src: src/slcloud/cli.py:317).
- Client commands (`key set`, `connect`, `sync`) fail with `set SLCLOUD_URL and SLCLOUD_TOKEN` when either is empty (src: src/slcloud/cli.py:57-62).
- Errors print the exception type only, never secrets (src: src/slcloud/cli.py:319-321).

## Settings

| Setting | Default in code | Notes |
|---|---|---|
| `SLCLOUD_MASTER_KEY` | none; startup fails with `SLCLOUD_MASTER_KEY is required` | Encrypts provider keys (src: src/slcloud/config.py:21-23) |
| `SLCLOUD_DATA` | `/data` in code; `/srv/slcloud/data` in `compose.yaml`; `/data` in the server image | Holds `slcloud.db` and `bundles/` (src: src/slcloud/config.py:24, compose.yaml:9, Dockerfile:6). Not in README's table or `.env.example` |
| `SLCLOUD_URL` | `http://localhost:8787` | Public URL; also the client server address (src: src/slcloud/config.py:33, src/slcloud/cli.py:58). An `https://` URL turns on the Secure cookie flag (src: src/slcloud/webauth.py:62-63) |
| `SLCLOUD_TOKEN` | none | Client only: token for `key set`, `connect`, `sync` (src: src/slcloud/cli.py:58) |
| `SLCLOUD_DOMAIN` | empty | Host name for the Caddy profile only (src: compose.yaml:27, Caddyfile:1) |
| `SLCLOUD_WORK` | `<SLCLOUD_DATA>/work` in code; `/srv/slcloud/work` in README, `.env.example` and compose | Task workdir root (src: src/slcloud/config.py:31, README.md:165, compose.yaml:48) |
| `SLCLOUD_SANDBOX` | `docker` | Only `docker` or `process`; anything else raises `SLCLOUD_SANDBOX must be docker or process` (src: src/slcloud/config.py:25-27) |
| `SLCLOUD_GVISOR` | off | On for `1`, `true` or `yes` (src: src/slcloud/config.py:36) |
| `SLCLOUD_DOCKER_BIN` | `docker` | `docker` or `podman` per README (src: src/slcloud/sandbox.py:157, README.md:168) |
| `SLCLOUD_WORKER_IMAGE` | `slcloud-worker:0.1.0` | Sandbox image (src: src/slcloud/config.py:35) |
| `SLCLOUD_OUTBOX` | `~/.superlite/learning/outbox.jsonl` | Client only: learning outbox for `sync`; not in README (src: src/slcloud/cli.py:71) |

- Compose forces `SLCLOUD_SANDBOX: docker` on the worker (src: compose.yaml:46).
- Provider keys are never set in `.env`; use `slcloud key set` (src: README.md:158, .env.example:30).
- Providers: `anthropic`, `openai`, `gemini`, `cursor` (src: src/slcloud/vault.py:13, src/slcloud/setup.py:16).
- `.env.example` has the same keys as the README table plus `SLCLOUD_DOCKER_BIN=docker` (src: .env.example:5-28).

## Backup

- `slcloud backup FILE` uses the sqlite3 backup API, writes a 0600 temp file, then renames it into place (src: src/slcloud/backup.py:50-72).
- It needs `<SLCLOUD_DATA>/slcloud.db` to exist, or raises `database not found` (src: src/slcloud/backup.py:63-64, src/slcloud/cli.py:138-139).
- `slcloud restore FILE` is refused while the server answers on 127.0.0.1:8787 (`stop the server before restoring`) (src: src/slcloud/backup.py:75-77, src/slcloud/cli.py:142-147).
- Restore is also refused while the server or worker holds the shared lock `slcloud.db.maint`, even from another container sharing the data directory (`stop the server and worker before restoring`) (src: src/slcloud/backup.py:16-38,78-83).
- The server and worker take that lock at start-up; if a restore is running they refuse to start (`a restore is in progress`) (src: src/slcloud/cli.py:284-288).
- Restore checks the file exists (`backup file not found`) and passes `PRAGMA integrity_check` (`not a valid backup`), copies it in, and deletes stale `-wal` and `-shm` files (src: src/slcloud/backup.py:89-109).
- The master key is not in backups. The server logs `master key is not in backups: store SLCLOUD_MASTER_KEY somewhere safe` at start-up (src: src/slcloud/app.py:79).
- If the master key is lost, stored provider keys cannot be decrypted and must be set again (src: SECURITY.md:19).
- README says restore needs the server and worker stopped (src: README.md:153).
- Not documented: where the backup file goes in the Compose setup, or a restore example. Do not invent them.

## HTTPS

- The https front door is the optional `caddy` service (`caddy:2`), profile `https`: `docker compose --profile https up` (src: compose.yaml:21-25).
- It publishes ports 80 and 443, mounts `Caddyfile` read-only, and keeps `caddy-data` and `caddy-config` volumes (src: compose.yaml:28-34,62-64).
- `Caddyfile` is `{$SLCLOUD_DOMAIN} { reverse_proxy server:8787 }` (src: Caddyfile:1-3).
- Set `SLCLOUD_DOMAIN` in `.env` to the public host name that points at the machine (src: compose.yaml:22).
- Set `SLCLOUD_URL` to the `https://` address (src: SECURITY.md:25).
- The server port is loopback only, so public traffic goes through caddy (src: compose.yaml:12-13).
- Web forms (sign-in, register, sign-out, token, member, invite POSTs) are refused unless the `Origin` header matches `SLCLOUD_URL` (src: src/slcloud/webauth.py:82-85, src/slcloud/accounts.py:164-168).
- Session cookie `sid`: HttpOnly, SameSite=Strict, 12 hours, Secure when `SLCLOUD_URL` starts with `https://` (src: src/slcloud/webauth.py:20-21,62-68).

## Security

- Report vulnerabilities privately through the repository's security advisory page, not a public issue (src: SECURITY.md:5).
- Security fixes go to the newest 0.1.x release (src: SECURITY.md:9).
- The Claude adapter always passes `--bare` (src: SECURITY.md:13).
- A sandbox gets only its working directory at `/work` and the one API key for its provider. It has network access (src: SECURITY.md:15).
- Only the `worker` service mounts the Docker socket, which equals root on the host (src: SECURITY.md:17, compose.yaml:57).
- Provider keys are encrypted at rest; the vault key is the SHA-256 of the master key with no salted KDF in 0.1, so use a high-entropy master key (src: SECURITY.md:19, src/slcloud/vault.py:23).
- Lists and displays show the last 4 characters only; a key of 4 characters or fewer shows nothing (src: src/slcloud/vault.py:54-56).
- Tokens are shown once; only SHA-256 hashes are stored (src: SECURITY.md:21).
- A locked member's tokens stop working at once (src: src/slcloud/auth.py:73-74).
- Every REST and MCP request needs a Bearer token, except `/api/health` and `/setup` (src: src/slcloud/auth.py:16,101).
- Web pages use a cookie session instead (src: src/slcloud/app.py:42-61).
- Hardening: HTTPS, one token per member, member role by default, limit who can reach the server (src: SECURITY.md:23-27).
- Passwords are at least 12 characters and hashed with scrypt (src: src/slcloud/webauth.py:52,122, src/slcloud/accounts.py:32-36).

## MCP tools

Served at `/mcp` (streamable HTTP, stateless, JSON responses), guarded by the Bearer token. Errors come back as `{"error": ...}` (src: src/slcloud/app.py:74-75, src/slcloud/mcp_server.py:15,25-37). There are 10 tools (src: src/slcloud/mcp_server.py:108-110).

| Tool | Parameters | Returns / behavior |
|---|---|---|
| `submit_task` | `repo: str`, `prompt: str`, `agent: str = "claude"`, `base: str = "HEAD"` | Queues a task; the agent plans first and waits for approval. Returns `{task_id, status}`. The owner is the caller (src: src/slcloud/mcp_server.py:42-47) |
| `get_task` | `task_id: str` | One run, if the caller owns it or is admin (src: src/slcloud/mcp_server.py:48-52) |
| `list_tasks` | none | Your runs, newest first (src: src/slcloud/mcp_server.py:53-57) |
| `list_runs` | none | Same list; marks notices seen (src: src/slcloud/mcp_server.py:85-91) |
| `respond` | `task_id: str`, `answer: str` | Answers a waiting task, for example `approve` (src: src/slcloud/mcp_server.py:58-63) |
| `cancel_task` | `task_id: str` | Cancels a task (src: src/slcloud/mcp_server.py:64-69) |
| `fetch_command` | `task_id: str` | Git command to fetch a finished task's branch; `{"error": "task is not done"}` otherwise. For a bundle result it also returns `bundle_url` (`<SLCLOUD_URL>/api/tasks/<id>/bundle`) (src: src/slcloud/mcp_server.py:70-83) |
| `give_run` | `run: str`, `email: str` | Hands a run to another member by email (src: src/slcloud/mcp_server.py:93-97) |
| `status` | none | `{"notices": [...]}` such as runs given to you (src: src/slcloud/mcp_server.py:98-102) |
| `team_lessons` | none | Approved lessons the team agreed on (src: src/slcloud/mcp_server.py:103-106) |

- A run reference is a name, `handle/name`, or a task id starting `t_`. Anything the caller may not see is "not found" (src: src/slcloud/runs.py:37-52).
- Only the owner or an admin may reach a run. Give: target must be an unlocked member of the same workspace; otherwise `no such member` (src: src/slcloud/runs.py:50,60-65).

## REST routes

"Bearer" means any valid token. "Owner or admin" means `runs.get_run` allows the run's owner or an admin; others get 404. "Admin" means role `admin`, else 403 `admin only` (src: src/slcloud/runs.py:50, src/slcloud/api.py:50-54).

| Method and path | Who may call it | Notes |
|---|---|---|
| `GET /api/health` | Anyone, no token | `{"ok": true}` (src: src/slcloud/api.py:56-58, src/slcloud/auth.py:16) |
| `POST /api/tasks` | Bearer | Body `repo`, `prompt`; optional `agent` (default `claude`), `base` (default `HEAD`), `name`. Owner is always the caller (src: src/slcloud/api.py:63-76) |
| `GET /api/tasks` | Bearer; `?all=1` admin | Own runs; `all=1` lists the workspace (src: src/slcloud/api.py:78-87) |
| `GET /api/tasks/{ref}` | Owner or admin | One run (src: src/slcloud/api.py:139-141) |
| `GET /api/tasks/{ref}/events` | Owner or admin | Events as JSON (src: src/slcloud/api.py:127-129) |
| `GET /api/tasks/{ref}/bundle` | Owner or admin | Bundle file; 404 if none (src: src/slcloud/api.py:131-137) |
| `POST /api/tasks/{ref}/respond` | Owner or admin | Body `answer` (src: src/slcloud/api.py:115-120) |
| `POST /api/tasks/{ref}/cancel` | Owner or admin | (src: src/slcloud/api.py:122-125) |
| `GET /api/me` | Bearer | (src: src/slcloud/api.py:89-91) |
| `GET /api/status` | Bearer | `{notices, runs}`; does not mark notices seen (src: src/slcloud/api.py:93-96) |
| `POST /api/runs/{ref}/give` | Owner or admin | Body `email` (src: src/slcloud/api.py:98-107) |
| `GET /api/runs/{ref}/attach` | Owner or admin | `{run, id, status}` (src: src/slcloud/api.py:109-113) |
| `GET /api/runs/{ref}/events` | Owner or admin | Server-sent events; `?after=N` or `Last-Event-ID` resumes; closes at a terminal state, or when the member is locked (src: src/slcloud/stream.py:70-101) |
| `POST /api/runs/{ref}/nudge` | Owner or admin | Body `text`; 202 `{id, status: "queued"}`; 409 if the run has ended (src: src/slcloud/stream.py:103-116) |
| `POST /api/learn/rows` | Bearer | Body `rows` list (src: src/slcloud/api.py:143-149) |
| `GET /api/learn/totals` | Bearer | (src: src/slcloud/api.py:151-153) |
| `GET /api/lessons` | Bearer | (src: src/slcloud/api.py:155-157) |
| `POST /api/lessons` | Bearer | Body `text` (src: src/slcloud/api.py:159-164) |
| `POST /api/lessons/{lesson_id}/approve` | Admin | (src: src/slcloud/api.py:166-169) |
| `POST /api/lessons/{lesson_id}/withdraw` | Admin | (src: src/slcloud/api.py:171-174) |
| `POST /api/webhooks` | Admin | Body `url` (http or https), `secret` (src: src/slcloud/api.py:176-189) |
| `GET /api/agents` | Bearer | Version info for the four agent CLIs (src: src/slcloud/setup.py:70-72) |
| `POST /api/agents/{name}/check` | Bearer | 404 for an unknown agent (src: src/slcloud/setup.py:74-80) |
| `GET /api/keys` | Bearer | Provider and last 4 for the workspace (src: src/slcloud/setup.py:82-84) |
| `PUT /api/keys/{provider}` | Admin | Body `key`; tests the key with the provider, stores it only if it works (src: src/slcloud/setup.py:86-101) |
| `GET /api/connect` | Bearer | `?agent=claude`; returns `{command}` (src: src/slcloud/setup.py:103-107) |
| `POST /mcp` | Bearer | The MCP endpoint (src: src/slcloud/app.py:74-75) |

Web pages (cookie session, not Bearer; `Origin` must match on POST):

| Method and path | Who may call it | Notes |
|---|---|---|
| `GET /signin`, `POST /signin` | Anyone | Handle and password; 401 `Wrong handle or password.`; success goes to `/tokens` (src: src/slcloud/webauth.py:87-101) |
| `GET /register`, `POST /register` | Holder of an invite code | `?code=`; password 12+ characters (src: src/slcloud/webauth.py:103-130) |
| `POST /signout` | Anyone | (src: src/slcloud/webauth.py:132-142) |
| `GET /setup` | Signed-in member | Redirects to `/signin` otherwise (src: src/slcloud/setup.py:37-41, src/slcloud/app.py:42) |
| `GET /tokens`, `POST /tokens` | Signed-in member | List and create own tokens; token shown once (src: src/slcloud/tokens_page.py:82-97) |
| `POST /tokens/{token_id}/revoke` | Member for own tokens; admin for tokens in own workspace | (src: src/slcloud/tokens_page.py:100-114) |
| `GET /members` | Admin | (src: src/slcloud/tokens_page.py:128-133) |
| `POST /members/{member_id}/lock` | Admin | Same workspace only; runs stay (src: src/slcloud/tokens_page.py:135-143) |
| `POST /invites` | Admin | Form field `member`; same workspace only (src: src/slcloud/tokens_page.py:145-153) |

- Unknown HTTP methods get 501 `not implemented` (src: src/slcloud/auth.py:17,96-100).
- Missing or wrong token gets 401 `unauthorized` with `WWW-Authenticate: Bearer` (src: src/slcloud/auth.py:110-118).
- Error mapping: not found 404, bad transition 409, handle taken 409, rejected 400, forbidden 403 (src: src/slcloud/api.py:26-48).
