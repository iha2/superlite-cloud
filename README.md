<p align="center">
  <img src="assets/superlite-cloud-logo.svg" width="120" alt="superlite cloud: a feather made of neurons, lying on a cloud">
</p>

<h1 align="center">superlite cloud</h1>

<p align="center">
<picture>
<source srcset="assets/feature-wall/web-new-run.gif" type="image/gif">
<img src="assets/feature-wall/web-new-run.jpg" alt="The web app: New run is pressed, a request is typed, and the run starts" width="800">
</picture>
</p>

<p align="center">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-6366f1">
  <img alt="self-hosted" src="https://img.shields.io/badge/self--hosted-Docker%20Compose-2dd4bf">
  <img alt="agents" src="https://img.shields.io/badge/agents-Claude%20%C2%B7%20Codex%20%C2%B7%20Gemini%20%C2%B7%20Cursor-c084fc">
  <a href="https://github.com/iha2/superlite-cloud/actions/workflows/tests.yml"><img alt="Tests" src="https://github.com/iha2/superlite-cloud/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://www.tensorblock.co/mcp/servers/github-iha2-superlite-cloud-763bc14a"><img src="https://mcp-index.tensorblock.co/v1/servers/github-iha2-superlite-cloud-763bc14a/badge.svg" alt="Indexed on TensorBlock MCP Index" /></a>
  <a href="https://github.com/iha2/superlite-cloud/actions/workflows/plugin-scanner.yml"><img alt="HOL Guard Scanner" src="https://github.com/iha2/superlite-cloud/actions/workflows/plugin-scanner.yml/badge.svg"></a>
  <b>Your team's superlite runs on one server. Send a task, watch it live, get a branch back.</b>
</p>

<p align="center">
  Self-hosted. Each task runs in its own sandbox with the agent CLI you chose: Claude, Codex, Gemini or Cursor. You can approve the plan first, and you steer the run from your own Claude session as if it were local.
</p>

<p align="center">
  <a href="#get-started"><b>Get started →</b></a>
  &nbsp;·&nbsp;
  <a href="#how-it-works">How it works</a>
  &nbsp;·&nbsp;
  <a href="#what-you-get">What you get</a>
  &nbsp;·&nbsp;
  <a href="#faq">FAQ</a>
  &nbsp;·&nbsp;
  <a href="https://iha2.github.io/superlite-cloud/">Docs</a>
</p>

<p align="center">
  <a href="https://iha2.github.io/superlite-cloud/"><img src="https://img.shields.io/badge/docs-superlite%20cloud-6366f1" alt="Docs"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-6366f1" alt="License: MIT"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/dynamic/toml?url=https%3A%2F%2Fraw.githubusercontent.com%2Fiha2%2Fsuperlite-cloud%2Fmain%2Fpyproject.toml&query=%24.project.version&label=version&color=2dd4bf" alt="Version"></a>
  <a href="https://github.com/iha2/superlite-cloud/actions/workflows/tests.yml"><img src="https://github.com/iha2/superlite-cloud/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
  <a href="https://github.com/iha2/superlite-cloud/actions/workflows/plugin-scanner.yml"><img src="https://github.com/iha2/superlite-cloud/actions/workflows/plugin-scanner.yml/badge.svg" alt="HOL Guard Scanner"></a>
  <img src="https://img.shields.io/badge/self--hosted-Docker%20Compose-2dd4bf" alt="Self-hosted with Docker Compose">
  <img src="https://img.shields.io/badge/agents-Claude%20%C2%B7%20Codex%20%C2%B7%20Gemini%20%C2%B7%20Cursor-c084fc" alt="Agents: Claude, Codex, Gemini, Cursor">
</p>

superlite cloud (`slcloud`) is the server side of [superlite](https://github.com/iha2/superlite). It accepts agent tasks over REST and MCP and queues them. It runs each task in its own sandbox with the agent CLI you chose, and hands the result back as a git branch. You watch and steer the run from your own Claude session as if it were local, and your local Claude spends no tokens doing it.

## See it work

Every GIF is a recording of the installed product, on a local server.

<table>
<tr>
<td width="42%" valign="top">
<h4>Read the plan, then approve</h4>
<p>A run that stops with a plan waits for you. Read the plan in the browser and approve it there. It builds only after you approve.</p>
<p><a href="https://iha2.github.io/superlite-cloud/run/lifecycle/"><sub>Docs · The life of a run</sub></a></p>
</td>
<td width="58%" valign="top">
<a href="https://iha2.github.io/superlite-cloud/run/lifecycle/">
<picture>
<source srcset="assets/feature-wall/web-plan.gif" type="image/gif">
<img src="assets/feature-wall/web-plan.jpg" alt="The Plan tab of a run in the web app: the review plan is scrolled and the Approve button is pressed" width="100%">
</picture>
</a>
</td>
</tr>
<tr>
<td width="42%" valign="top">
<h4>Try it before you merge</h4>
<p>An agent can publish the dev server it started. Open the link while the run is live. Only people who can view the run can open it.</p>
<p><a href="#run-previews"><sub>Run previews</sub></a></p>
</td>
<td width="58%" valign="top">
<a href="#run-previews">
<picture>
<source srcset="assets/feature-wall/web-preview.gif" type="image/gif">
<img src="assets/feature-wall/web-preview.jpg" alt="A preview link on the run page is opened: the countdown timer the agent built counts down in the browser" width="100%">
</picture>
</a>
</td>
</tr>
<tr>
<td width="42%" valign="top">
<h4>Watch the agents live</h4>
<p>The feed at the top, each agent with its tier, task, clock and tokens below, and an input line for nudges.</p>
<p><a href="https://iha2.github.io/superlite-cloud/run/live-events/"><sub>Docs · Live events</sub></a></p>
</td>
<td width="58%" valign="top">
<a href="https://iha2.github.io/superlite-cloud/run/live-events/">
<picture>
<source srcset="assets/feature-wall/watch.gif" type="image/gif">
<img src="assets/feature-wall/watch.jpg" alt="The watch pane on a cloud run: two implementer agents start in parallel, with a live agent tree below the feed" width="100%">
</picture>
</a>
</td>
</tr>
<tr>
<td width="42%" valign="top">
<h4>Steer from your terminal</h4>
<p>Answer a question or send a nudge. Your local Claude spends no tokens doing it.</p>
<p><a href="https://iha2.github.io/superlite-cloud/use/commands/"><sub>Docs · Commands</sub></a></p>
</td>
<td width="58%" valign="top">
<a href="https://iha2.github.io/superlite-cloud/use/commands/">
<picture>
<source srcset="assets/feature-wall/steer.gif" type="image/gif">
<img src="assets/feature-wall/steer.jpg" alt="A run waiting on a question in the terminal; an answer is typed and the run goes back to running" width="100%">
</picture>
</a>
</td>
</tr>
<tr>
<td width="42%" valign="top">
<h4>Read plans in the terminal</h4>
<p>A run's plan opens from the runs pane with <code>p</code>.</p>
<p><a href="https://iha2.github.io/superlite-cloud/use/asking/"><sub>Docs · Ask for a run</sub></a></p>
<p><a href="https://github.com/iha2/superlite#runs-pane"><sub>superlite · Runs pane</sub></a></p>
</td>
<td width="58%" valign="top">
<a href="https://iha2.github.io/superlite-cloud/use/asking/">
<picture>
<source srcset="assets/feature-wall/plan-view.gif" type="image/gif">
<img src="assets/feature-wall/plan-view.jpg" alt="A run that waits for approval in the runs pane; its review plan is opened and scrolled" width="100%">
</picture>
</a>
</td>
</tr>
<tr>
<td width="42%" valign="top">
<h4>Hand a run to a teammate</h4>
<p>Give a run by email. It becomes theirs and leaves your list.</p>
<p><a href="https://iha2.github.io/superlite-cloud/use/ownership/"><sub>Docs · Who owns a run</sub></a></p>
</td>
<td width="58%" valign="top">
<a href="https://iha2.github.io/superlite-cloud/use/ownership/">
<picture>
<source srcset="assets/feature-wall/give.gif" type="image/gif">
<img src="assets/feature-wall/give.jpg" alt="The runs are listed, one is given to demo@example.com, and it is gone from the list" width="100%">
</picture>
</a>
</td>
</tr>
</table>

---

## Get started

### Prerequisites

Docker with Compose, and a git repository your tasks can clone.

<a id="quick-start"></a>

### Install the server

1. Create the env file and set a master key. The master key encrypts stored provider keys.

   ```sh
   cp .env.example .env
   # set SLCLOUD_MASTER_KEY in .env to the output of: openssl rand -hex 32
   ```

2. Build and start the server and the worker.

   ```sh
   docker compose up -d --build
   ```

   The server listens on http://localhost:8787. The worker builds the sandbox image `slcloud-worker:0.1.0`.

3. Create a workspace. Run this inside the server container. It prints an admin token and an invite code. The token is shown once, so save it.

   ```sh
   docker compose exec server slcloud init
   ```

4. Point the client commands at the server.

   ```sh
   export SLCLOUD_URL=http://localhost:8787
   export SLCLOUD_TOKEN=slc_...   # the admin token from step 3
   ```

5. Store a provider key for the workspace. `slcloud key set` reads the key from stdin, so it stays out of your shell history. Only the last 4 characters are ever shown back.

   ```sh
   slcloud key set anthropic
   ```

6. Add your team. Create a token for each member, or give them an invite so they can register on the sign-in page.

   ```sh
   slcloud token create <workspace> <role> --member <handle> --email <email>
   slcloud invite <handle>
   ```

7. Connect each agent to the server. `slcloud connect` prints the command to run in that agent: `claude`, `codex`, `gemini` or `cursor`.

   ```sh
   slcloud connect claude
   ```

8. Send learning rows to the server. Sync keeps an offset, so running it again sends only new rows.

   ```sh
   slcloud sync
   ```

### First run

Set up the server once ([above](#quick-start)), then log in from superlite on your machine:

```sh
superlite-cli cloud login
```

Login looks for the address and token in this order:

1. the command line (`--url`, `--token`)
2. the project's `.env`
3. `~/.superlite/.env`
4. your clipboard (the token only)

The settings are `SUPERLITE_CLOUD_URL` and `SUPERLITE_CLOUD_TOKEN`. The token is never printed. Login also turns on a status line that shows your current run.

### Say what you want

| Situation | Say something like | What happens |
|---|---|---|
| **Run it in the cloud** | "Run this in the cloud: fix the login redirect" | The agent submits the task through the `submit_task` MCP tool. The run gets a short name such as `login_fix` and starts with a plan |
| **Approve the plan** | `approve` | The run starts building in its sandbox, on the session branch `superlite/sessions/login-fix` |
| **Steer a run** | `>> run the tests first` | A nudge goes to your current run. `>>login_fix text` targets a named run. Claude never sees these lines |
| **Hand it over** | "Give login_fix to pat@example.com" | The run keeps going and Pat becomes its owner. Pat's status line shows `new: login_fix from chris` |
| **Get the result** | (nothing, it arrives) | When the run ends, its branch is pushed to origin. If the push fails, you get a bundle and the command to fetch it |

MCP callers can submit a Claude run with `orchestrator="human"`. When `get_task` reports
`waiting_on="question"`, use `get_question(task_id)` to read the masked question and `respond` to answer it.
Files are available for publication and editing at plan waits, not question waits.
The repo list is not an allow-list: a run can use any valid HTTPS or SSH repository, which is added to the workspace's list on first use. Any member can add a repository; only admins can remove one. URLs with credentials in them are refused.

### Connect over MCP

The server is a remote MCP server at `/mcp` (streamable HTTP). It works with Claude Code, Codex, Gemini CLI and Cursor. Every request needs your token. `slcloud connect <agent>` prints these filled in with your address and token:

```sh
# Claude Code
claude mcp add --transport http slcloud http://localhost:8787/mcp --header "Authorization: Bearer $SLCLOUD_TOKEN"

# Gemini CLI
gemini mcp add --transport http slcloud http://localhost:8787/mcp --header "Authorization: Bearer $SLCLOUD_TOKEN"

# Codex (reads the token from SLCLOUD_TOKEN)
codex mcp add slcloud --url http://localhost:8787/mcp --bearer-token-env-var SLCLOUD_TOKEN
```

For Cursor, add the JSON that `slcloud connect cursor` prints to `.cursor/mcp.json`.

Your agent can then submit a task, answer its questions and fetch the result. See [every MCP tool](https://iha2.github.io/superlite-cloud/reference/mcp/).

---

## How it works

```mermaid
flowchart LR
  A["Your agent<br/>submit_task"] --> S["slcloud server<br/>REST + MCP"]
  S --> Q[(queue)]
  Q --> W[worker]
  W --> C["repo cache<br/>one per repo"]
  C --> X["sandbox<br/>agent CLI"]
  X -- live events --> S
  S -- watch, nudges --> Y["Your Claude session"]
  X --> B["branch pushed to origin<br/>or a bundle"]
```

- **A repo cache.** The cloud keeps one copy of each repo with its full history. A run fetches only the new commits and makes a light clone (`git clone --shared`), so a repo the cloud has seen before starts in seconds.
- **One name everywhere.** The run `login_fix` is the superlite session `login-fix` on the branch `superlite/sessions/login-fix`. If someone pushes a branch with that name while the run is live, the run is renamed to the next free name, such as `login_fix_2`, so it never overwrites anyone's branch.
- **One sandbox per run.** Each run gets its own container, with the agent CLIs pinned by version. Provider keys are encrypted at rest and only reach the sandbox as environment variables.
- **Learning rows.** Members send their superlite learning rows with `slcloud sync`. They are collected and reviewed centrally.

### Who can do what

- **Members.** Everyone in a workspace is a member with a short handle such as `chris` and an email address such as `chris@example.com`. Every token belongs to one member, and a new token keeps you the same person with the same runs.
- **One owner per run.** Only the run's owner can watch, nudge, attach, approve, cancel or give it away. Admins can do all of this on every run. The server checks this on every request, whatever client sends it.
- **Accounts.** Members register on the server's sign-in page with an invite code. On that page they sign in and make, list or revoke their own tokens.

### Several runs at once

The worker runs several runs in parallel, each in its own sandbox. A queued run starts as soon as a slot is free, and a run that waits for your approval or answer holds no slot. All workers must run on the same host.

| How the worker stopped | What happens to its live runs |
|---|---|
| You stopped it (`compose stop`, `down`, `restart`, a redeploy, Ctrl-C) | The agents are stopped. Each run becomes `failed` with `the worker was stopped; nudge this run to continue`. The checkout is kept, and a nudge reopens the run. |
| Crash, `kill -9`, out of memory | On the next start the worker removes the leftover sandbox, queues the run again and continues it in the kept checkout. The feed gets a notice. |
| A crash interrupts the same run a 3rd time | `failed` with `the worker crashed 3 times during this run; nudge it to continue`. A nudge resets the count. |

A crash counts against every run that was live, because the worker cannot tell which one caused it.

---

## What you get

### Commands in Claude

| Command | What it does |
|---|---|
| `/superlite:runs [all]` | List your cloud runs and your local runs. Admins can add `all` to see every run in the workspace |
| `/superlite:watch <run>` | Open a live view of the run in a pane to the right. It replays from the start if the run already finished. The pane has its own input line for nudges, `/approve` and `/cancel` |
| `/superlite:attach <run>` | Every line you type goes to the run. Start a line with `\` to talk to Claude instead |
| `/superlite:detach` | Leave attach mode. Attach mode also ends when the run ends |
| `/superlite:give <run> <email>` | Hand the run to a teammate. You give by email, so it can never go to the wrong person |

Typing `/superlite:attach` or `/superlite:watch` lists your live runs with their state, for example `/superlite:attach-login_fix  running · step 14 · claude`. A dropped connection reconnects on its own and resumes where it stopped.

### Server commands

| Command | What it does |
|---|---|
| `slcloud init [name] [--member <handle>]` | Create a workspace and print its admin token and invite |
| `slcloud operator add <handle>` | Make an existing enrolled admin the first operator (alias: `bootstrap`) |
| `slcloud token create <workspace> <role> --member <handle>` | Make a token for a member. The role is `admin` or `member` |
| `slcloud member ...`, `slcloud invite <handle>` | Manage members: lock them, rename them, invite them |
| `slcloud key set <provider>` | Store a provider key, read from stdin |
| `slcloud connect <agent>` | Print the command that connects an agent to this server |
| `slcloud sync` | Send new learning rows |
| `slcloud backup`, `slcloud restore` | Copy the database out, or put a copy back. Restore needs the server and worker stopped |
| `slcloud serve`, `slcloud worker` | Run the server or the worker (Compose does this for you) |

### Web app

The browser front end is a Next.js 15 service in `web/`, built to run in standalone server mode. The browser only talks to the server, on the same origin under `/web/api/*`. The server sends page requests to the web app, and the web app reaches the Python server to read and change data.

Compose runs it as the `web` service. It publishes no port, mounts no volume and holds no secret. Only the server reaches it. Two settings join the pieces:

| Setting | Read by | What it does |
|---|---|---|
| `SLCLOUD_WEB_URL` | the server | Where the server sends page requests. Compose sets `http://web:3000`, the default |
| `SLCLOUD_INTERNAL_URL` | the web app | Where the web app reaches the Python server. Compose sets `http://server:8787`, the default |

To work on the web app, run both halves on your machine. The web app serves on port 3000, and the server is pointed at it:

```sh
# terminal 1: the web app on http://localhost:3000
cd web
npm ci
SLCLOUD_INTERNAL_URL=http://localhost:8787 npm run dev

# terminal 2: the server, pointed at the web app
SLCLOUD_WEB_URL=http://localhost:3000 SLCLOUD_DATA=./data slcloud serve
```

Then open http://localhost:8787. Without `SLCLOUD_DATA` the server looks for its data in `/data`, so point it at a folder you own.

### Where data lives

Everything the server keeps lives under `SLCLOUD_DATA`: the database `slcloud.db` and a `backups/` folder. In Compose it is a host bind mount (`/srv/slcloud/data` by default), not a container volume, so it survives restarts, rebuilds and redeploys. The database is migrated on start. Before a version change or pending schema changes or backfills, even on the same package version, an existing database is copied to `backups/`. A no-op migration creates no backup.

### Operators

The first admin created by setup becomes an operator. For an existing installation with no operators, run `docker compose exec server slcloud operator add <handle>` locally against its data directory. Choose an active, enrolled workspace admin; the command invalidates that member's outstanding invites and refuses if any operator already exists. Access to the server and its data directory is privileged; do not expose this command to untrusted users. An operator can act on any workspace, through the operator routes, and an admin acts only on their own workspace. Deleting a workspace is a soft delete: it can be undone for 30 days, after which the purge removes it.

### Run credit

Commits from a run are authored with the login name and email of the person who started it. Add your email in Settings before you start a run. A run is refused until its starter has one, and it never falls back to a shared identity. For example, `chris` with `chris@example.com` shows up as the author of the commit.

### Configuration

Set these in `.env`. Provider keys are never set here: store them with `slcloud key set`.

| Setting | Default | What it does |
|---|---|---|
| `SLCLOUD_MASTER_KEY` | (required) | Encrypts stored provider keys. Generate with `openssl rand -hex 32` |
| `SLCLOUD_URL` | `http://localhost:8787` | The public URL agents and browsers use |
| `SLCLOUD_PORT` | `8787` | Host port the server listens on (loopback only). If you change it, also set `SLCLOUD_URL=http://localhost:<SLCLOUD_PORT>`: browser writes are refused unless their origin matches `SLCLOUD_URL` |
| `SLCLOUD_DOMAIN` | empty | Host name for the optional https profile (Caddy) |
| `SLCLOUD_WORK` | `/srv/slcloud/work` | Task workdir root, the same path on the host and in the worker |
| `SLCLOUD_SANDBOX` | `docker` | `docker`, or `process` to run agents on the host with no container (dev and test only, see SECURITY.md) |
| `SLCLOUD_GVISOR` | `0` | `1` runs sandboxes under gVisor (`runsc`) if it is installed |
| `SLCLOUD_DOCKER_BIN` | `docker` | The container CLI for sandboxes: `docker` or `podman` |
| `SLCLOUD_DOCKER_SOCK` | `/var/run/docker.sock` | Host socket mounted into the worker. For Podman: `/run/user/<uid>/podman/podman.sock` |
| `SLCLOUD_WORKER_IMAGE` | `slcloud-worker:0.1.0` | The sandbox image |
| `SLCLOUD_MAX_RUNS` | automatic | How many runs the worker runs at once, a whole number >= 1. Unset, the limit is at least 10, and more on bigger machines (CPUs / 2 or memory / 4 GB, whichever is lower). Each run may use up to 2 CPUs and 4 GB, so set it lower on a small machine. A bad value stops both the worker and the server at start. |
| `SLCLOUD_PREVIEW_DOMAIN` | `preview.<host of SLCLOUD_URL>` | Domain for run preview URLs, see "Run previews" |
| `SLCLOUD_SANDBOX_NETWORK` | empty (Compose sets `slcloud-sandbox`) | Container network sandboxes join, so the server can reach their dev servers |
| `SLCLOUD_SANDBOX_SUBNET` | empty (Compose sets `10.89.42.0/24`) | That network's subnet. The server refuses requests that come from it |

The worker periodically probes the configured sandbox image (or the worker host in process
mode) and publishes its agent versions in the shared data directory. The operator token page
reports inventory as unavailable when no recent worker report is available. If workers use
different sandbox images, the page reflects the most recent report, not a guarantee about
every worker.

Repository access checks ignore global Git and SSH configuration to prevent URL rewrites and
other Git settings from bypassing network safeguards. HTTPS checks honor the process
`HTTPS_PROXY`/`NO_PROXY` environment: when a proxy is selected, the check asks it to tunnel to
the already-resolved IP while Git keeps the repository hostname for TLS
certificate verification. A proxy that disallows CONNECT to IP literals cannot be used for
these checks. `NO_PROXY` routes directly, still to the verified IP. Private and internal Git hosts are
allowed; only webhooks refuse private addresses. HTTPS proxy TLS certificates must chain to the
system trust store. Credential helpers, custom SSH identities, and custom CA settings configured
in global Git/SSH configuration are unavailable to these checks.

### Run previews

An agent can publish a dev server it started in its sandbox by running `superlite-cli preview <port> [label]`. The run then shows a link, `https://<run id>-<port>.preview.<domain>/`, that only people who can view the run can open, operators included (they can view any workspace's runs). A preview is live while the run's sandbox is up; after that the link shows a "Preview stopped" page. The dev server must listen on `0.0.0.0`, not only on `localhost`.

Setup:

- DNS: point a wildcard record `*.preview.<domain>` at the same machine as `<domain>`. To use another name, set `SLCLOUD_PREVIEW_DOMAIN`.
- TLS: the `https` profile's Caddy issues each certificate on demand, after asking the server (`/internal/preview-ask`) whether the host is a real preview host. That is already in the `Caddyfile`. For one wildcard certificate instead, build Caddy with your DNS provider's module and use `tls { dns <provider> ... }` on the `*.preview.` site.
- Prefer a separate registrable domain for previews (for example `example-previews.net`, with `SLCLOUD_PREVIEW_DOMAIN` set to it) if you control one. Browsers then treat previews as a different site from the app. Under a subdomain of the app domain, previews are same-site with it; the session cookie is host-locked on https for that reason (see SECURITY.md).
- Local: `*.preview.localhost` resolves to your machine in most browsers, so `http://<run id>-<port>.preview.localhost:8787/` works with the defaults.
- Compose creates the `slcloud-sandbox` network (`10.89.42.0/24`) and starts sandboxes on it. Outside Compose, set `SLCLOUD_SANDBOX_NETWORK` and `SLCLOUD_SANDBOX_SUBNET` yourself.

### Using Podman

To run the whole stack under Podman, start the socket and use the override file:

```sh
systemctl --user start podman.socket
podman compose -f compose.yaml -f compose.podman.yaml up -d
```

Set `SLCLOUD_DOCKER_SOCK=/run/user/<uid>/podman/podman.sock` in `.env` first. The worker image has only the Docker CLI, which talks to the Podman API socket, so the override keeps `SLCLOUD_DOCKER_BIN=docker` for the worker. The override turns off SELinux labels for `server`, `web` and `worker` so they can read their bind mounts and the socket. Sandboxes the worker starts through the socket are still labeled, so on an SELinux-enforcing host label the data and work directories once. Compose reads `.env` but does not export it to your shell, so load it first; the fallbacks are the compose defaults. Rootless Podman maps root in the containers to your user and cannot create directories under `/srv`, so create the data and work directories and give them to the user who runs Podman:

```sh
set -a; . ./.env; set +a
sudo mkdir -p "${SLCLOUD_DATA:-/srv/slcloud/data}" "${SLCLOUD_WORK:-/srv/slcloud/work}"
sudo chown -R "$USER": "${SLCLOUD_DATA:-/srv/slcloud/data}" "${SLCLOUD_WORK:-/srv/slcloud/work}"
sudo chcon -R -t container_file_t "${SLCLOUD_DATA:-/srv/slcloud/data}" "${SLCLOUD_WORK:-/srv/slcloud/work}"
```

On macOS and Windows, Podman runs everything in one virtual machine, and all runs share its memory. Podman's default size is too small for parallel runs: when it is full, the kernel kills an agent and its run fails with exit 137. Give it at least 6 CPUs and 8 GB, more for more runs. Resizing restarts the machine, so wait until no run is live:

```sh
podman machine stop
podman machine set --cpus 6 --memory 8192
podman machine start
```

On Windows with WSL (Podman's default there), set the size in `%UserProfile%\.wslconfig` instead: `memory=8GB` and `processors=6` under `[wsl2]`, then run `wsl --shutdown` and start the machine again. This limit holds for every WSL distribution.

To use Podman only for sandboxes, set `SLCLOUD_DOCKER_BIN=podman` and point `DOCKER_HOST` at the Podman API socket, for example `DOCKER_HOST=unix:///run/user/1000/podman/podman.sock`. `podman info` prints the socket path. Sandboxes start with `--init`, which on Podman needs its init helper (`catatonit`) on the host. `DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `DOCKER_CERT_PATH` and `DOCKER_TLS_VERIFY` are passed through to the CLI. Job secrets are never passed to it except as `-e NAME` for the sandbox.

---

## FAQ

### Does watching a run cost tokens?

No. Your local Claude spends no tokens on it: nudges, approvals and the live view do not go through your local model.

### Where does the result go?

To a branch on origin, `superlite/sessions/<name>`, where `<name>` is the run's name with hyphens: `login_fix` gives `superlite/sessions/login-fix`. If the push fails, you get a bundle and the command to fetch it. For a GitHub or Bitbucket repo, if you connected that account, the server also opens a pull request when the run ends `done` and the branch is pushed. See [the sandbox and provider keys](https://iha2.github.io/superlite-cloud/run/sandbox-and-keys/).

### Which agents can it run?

Claude, Codex, Gemini and Cursor. Each needs its provider key, stored with `slcloud key set <provider>`.

### Can a finished run go on?

Yes. A nudge to a `done` or `failed` run reopens it. A `cancelled` run is final. See [the life of a run](https://iha2.github.io/superlite-cloud/run/lifecycle/).

### What can an agent reach from the sandbox?

Its own run folder, its provider key, your git token if you connected one, and the network. Prompt injection from repo content could send that key out, so prefer a spend-limited key. Read [SECURITY.md](SECURITY.md).

### Can I use Podman?

Yes, for the whole stack or only for the sandboxes. See [Using Podman](#using-podman).

---

## Docs

The full guide is on the [documentation site](https://iha2.github.io/superlite-cloud/): [install](https://iha2.github.io/superlite-cloud/start/install/) · [quickstart](https://iha2.github.io/superlite-cloud/start/quickstart/) · [concepts](https://iha2.github.io/superlite-cloud/start/concepts/) · [the life of a run](https://iha2.github.io/superlite-cloud/run/lifecycle/) · [configuration](https://iha2.github.io/superlite-cloud/server/configuration/) · [CLI](https://iha2.github.io/superlite-cloud/reference/cli/) · [MCP tools](https://iha2.github.io/superlite-cloud/reference/mcp/) · [REST routes](https://iha2.github.io/superlite-cloud/reference/rest/).

## Security

Read [SECURITY.md](SECURITY.md) before you expose the server. It covers how sandboxes are isolated, why the worker holds the Docker socket, and how keys are stored.

---

## Contribute

Read [AGENTS.md](AGENTS.md) first.

### Layout

- `src/slcloud/` is the package. The CLI entry point is `slcloud`.
- `src/slcloud/drivers/` holds one driver per agent CLI: Claude, Codex, Gemini and Cursor.
- `Dockerfile` builds the server image. `Dockerfile.worker` builds the worker and sandbox image, with the agent CLIs and superlite pinned by version.
- `compose.yaml` defines the `server`, `web` and `worker` services, plus an optional `caddy` https front (`Caddyfile`). `compose.podman.yaml` is the Podman override.

### Development

```sh
uv venv --python 3.12 && uv pip install -e '.[dev]'
.venv/bin/python -m pytest -q -m "not slow"
```

## License

MIT. See [LICENSE](LICENSE).
