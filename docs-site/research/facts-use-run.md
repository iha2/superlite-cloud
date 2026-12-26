# Facts: using it, and how a run works

Only facts with a source. Server paths are repo-root relative (`src/slcloud/...`). Client paths start with `plugin:` and mean the superlite plugin root (`$SUPERLITE`, v4.5.0), for example `plugin:skills/swarm/scripts/cloud.py:61`. The code wins over the README; where they differ the note says so. Sections map to pages.

## Login

- Command: `superlite-cli cloud login [--url U] [--token T]`. (src: plugin:skills/swarm/scripts/cloud.py:164-166)
- Lookup order for url and token, first value per key wins: command line args, project `.env`, `~/.superlite/.env` (or `$SUPERLITE_HOME/.env`), then the clipboard (token only). (src: plugin:skills/swarm/scripts/cloud_config.py:443-458)
- The keys are `SUPERLITE_CLOUD_URL` and `SUPERLITE_CLOUD_TOKEN`. (src: plugin:skills/swarm/scripts/cloud_config.py:363-364)
- A clipboard value counts only if it is a whole token: `slc_` plus 20 or more non-space characters. (src: plugin:skills/swarm/scripts/cloud_config.py:365, 455)
- Server tokens are `slc_` plus 32 hex characters. (src: src/slcloud/auth.py:49)
- Login calls `GET /api/me`; on success it saves url and token and prints `logged in as <handle> (<email>)`. (src: plugin:skills/swarm/scripts/cloud.py:50-60; src/slcloud/runs.py:107-112)
- The saved file is `cloud.json` in the superlite home, mode 0600. (src: plugin:skills/swarm/scripts/cloud_config.py:469-484)
- Login installs the status line command `superlite-cli cloud statusline` into Claude's `settings.json`; logout restores the previous one. (src: plugin:skills/swarm/scripts/cloud.py:56-59, 64-74)
- Login errors: no url or token prints `no cloud url or token: pass --url and --token, or set SUPERLITE_CLOUD_URL and SUPERLITE_CLOUD_TOKEN` (exit 2); a failed call prints `login failed: <error>` (exit 1). The token is replaced with `***` in errors. (src: plugin:skills/swarm/scripts/cloud.py:23-26, 44-52)
- Warnings printed as `warning: ...`: `project .env holds a token git is not ignoring`, and `plain http to a non-local address` (localhost, 127.0.0.1, ::1 are local). (src: plugin:skills/swarm/scripts/cloud_config.py:459-465)
- `superlite-cli cloud logout` prints `logged out`, removes the per-run entries, clears any attachment and deletes `cloud.json`. (src: plugin:skills/swarm/scripts/cloud.py:64-74)
- Any client command without a saved login prints `not logged in: run superlite-cli cloud login` (exit 2). (src: plugin:skills/swarm/scripts/cloud.py:14, 88-90)
- Server side, a request with no valid token gets HTTP 401 `{"error": "unauthorized"}`; only `/api/health` and `/setup` are public. (src: src/slcloud/auth.py:16, 113-114)
- A locked member's tokens stop working at once. (src: src/slcloud/auth.py:73)
- First token: `slcloud init [name] [--member H]` prints `token: <token>` and `invite: <code>`; with no `--member` the admin handle is `<name>-admin` (default name `team`). (src: src/slcloud/cli.py:179-192; src/slcloud/app.py:95-113)
- `slcloud init` exits 2 with `handle taken` or `invalid member: <why>`. (src: src/slcloud/cli.py:186-191)
- An invite code lasts 7 days; a spent or expired one fails with `invalid or expired invite`. (src: src/slcloud/accounts.py:17, 83)
- Server client commands read `SLCLOUD_URL` and `SLCLOUD_TOKEN`; when unset they print `set SLCLOUD_URL and SLCLOUD_TOKEN`. (src: src/slcloud/cli.py:57-62)

## Asking for a run

- The run is submitted by the agent through the MCP tool `submit_task(repo, prompt, agent="claude", base="HEAD")`. It returns `{task_id, status}`; the status is `queued`. (src: src/slcloud/mcp_server.py:43-46)
- REST equivalent: `POST /api/tasks` with `repo` and `prompt` required, `agent` (default `claude`), `base` (default `HEAD`) and optional `name`. A missing field is `400 {"error": "missing field: <f>"}`. (src: src/slcloud/api.py:63-78)
- The owner is always the caller; an `owner` in the body is ignored. (src: src/slcloud/api.py:70)
- Valid agents: `claude`, `codex`, `gemini`, `cursor`; an unknown agent or a bad name is a 400. (src: src/slcloud/adapters.py:85, 109, 132, 145; src/slcloud/api.py:73-77)
- A new run starts `queued`, then the worker claims it and it is `running`. The agent plans first and stops for approval. (src: src/slcloud/engine.py:96-100; src/slcloud/mcp_server.py:44)
- The plan is recognised by the marker text `Reply approve to start` in the agent's final message. (src: src/slcloud/adapters.py:9, 21; src/slcloud/worker.py:250)
- The run then goes `waiting`, with the plan saved on the task. Approve with `respond` (`approve`), `/approve` in a watch pane or attach mode, or `POST /api/tasks/<run>/respond {"answer": ...}`. (src: src/slcloud/worker.py:250-253; src/slcloud/mcp_server.py:59-62; src/slcloud/api.py:115-120)
- Approving only works on a `waiting` run: otherwise the reply is `respond needs waiting, task is <status>` (HTTP 409). (src: src/slcloud/engine.py:185-189; src/slcloud/api.py:35-37)
- Approve puts the run back to `queued` with the answer; the worker resumes the same agent session. (src: src/slcloud/engine.py:189; src/slcloud/worker.py:192-194)
- A prompt that begins with `-` is passed after `--` so it cannot act as an option. (src: src/slcloud/adapters.py:36-38)
- `base` is a git ref; one that is empty, starts with `-`, or has whitespace or control characters fails the run with `invalid base`. (src: src/slcloud/worker.py:189-190)
- `fetch_command(task_id)` returns the git command to fetch a finished branch, or `{"error": "task is not done"}`. (src: src/slcloud/mcp_server.py:71-83)
- Other MCP tools: `get_task`, `list_tasks`, `respond`, `cancel_task`, `list_runs`, `give_run(run, email)`, `status`, `team_lessons`. (src: src/slcloud/mcp_server.py:49-110)
- MCP tool errors come back as `{"error": "not found"}`, `{"error": "no such member"}` or the engine message. (src: src/slcloud/mcp_server.py:28-36)

## Commands

- `/superlite:runs [all]`: prints one line per run, `<owner>/<name>  <status>  <agent>` (`<owner>` is the owner's member id such as `m_e278244f`, not the handle), plus a mark: `new · given by <who>` for an unread handed-over run. With no runs it prints `no runs`. (src: plugin:skills/swarm/scripts/cloud_hook.py:208-220; plugin:skills/swarm/scripts/cloud.py:77-82)
- The terminal form `superlite-cli cloud runs [--all]` prints `<name>  <status>` plus the same mark. (src: plugin:skills/swarm/scripts/cloud.py:108-111)
- `all` (or `--all`) calls `GET /api/tasks?all=1`, which is admin only (`403 admin only`); without it only your own runs come back, newest first. (src: src/slcloud/api.py:79-86, 53; src/slcloud/engine.py:142-147)
- `/superlite:watch <run>`: with `HERDR_ENV=1` it splits a pane to the right and prints `watching <run> in a pane on the right`; otherwise it prints `run this in another terminal: bash <cli> cloud watch <run>`. With no run it prints `usage: /superlite:watch <run>`. (src: plugin:skills/swarm/scripts/cloud_hook.py:228-240)
- The pane runs `superlite-cli cloud watch <run> [--after N]`. Lines typed in it: `/approve` sends `approve`, `/cancel` cancels, anything else is a nudge. (src: plugin:skills/swarm/scripts/cloud_watch.py:62-71, 96-100)
- The watch stream replays from the first event (`after` 0), so a finished run replays whole. It ends after a terminal status. (src: plugin:skills/swarm/scripts/cloud_watch.py:99; src/slcloud/stream.py:30-47)
- The watch pane prints only these event kinds: `nudge` as `nudge from <by>: <text>`, `rename` as `renamed <from> to <to>: <why>`, `given` as `<name> given to <to> (<email>)`, `status` as `<run> <to>`, and `result` as `result: <text>`. `text`, `tool`, `file`, `notice` and `handback` events are not printed. (src: plugin:skills/swarm/scripts/cloud_watch.py:34-59). NOTE: the README calls the pane a "live view"; the code prints no agent text or tool lines.
- A dropped stream reconnects on its own with the last event id, backoff `min(10, 0.5 * 2^(n-1))` seconds, and gives up after 8 retries with `<run>: stream lost after 8 retries (<url>)`. (src: plugin:skills/swarm/scripts/cloud_stream.py:242-260)
- A 404 on the stream prints `<run>: not found`. (src: plugin:skills/swarm/scripts/cloud_stream.py:234-237)
- `/superlite:attach <run>`: calls `GET /api/runs/<run>/attach`, saves the attachment, prints `attached <name>`; an already finished run prints `<name> has ended` and does not attach. With no run: `usage: /superlite:attach <run>`. (src: plugin:skills/swarm/scripts/cloud_hook.py:228-250; src/slcloud/api.py:109-113)
- While attached, a plain line goes to the run: as a nudge when the run is `running`, as an answer (`respond`) otherwise. The hook prints `→ <run>` for a sent line. (src: plugin:skills/swarm/scripts/cloud_hook.py:149, 302-308)
- While attached: `/approve` sends `approve` and `/cancel` prints `cancelled <run>`. Other `/` commands go to Claude as normal. (src: plugin:skills/swarm/scripts/cloud_hook.py:292-301)
- A line starting with a backslash is passed to Claude with its first character removed. (src: plugin:skills/swarm/scripts/cloud_hook.py:274-275, 324)
- If the attached run ends, the next line prints `<run> has ended; detached` as context, and the attachment is cleared. (src: plugin:skills/swarm/scripts/cloud_hook.py:305-307)
- If the attached run is no longer yours (404 or 403, for example after you gave it away) the line prints `<run> is no longer available to you; detached`. (src: plugin:skills/swarm/scripts/cloud_hook.py:284-287)
- `/superlite:detach` clears the attachment and prints `detached`. (src: plugin:skills/swarm/scripts/cloud_hook.py:205-207)
- `>> text` nudges the current run (attached, else your newest running run). `>>name text` targets a named run when the first word is a run you can see. A send prints `→ <run>`; failures print `nudge not sent: <error>`. (src: plugin:skills/swarm/scripts/cloud_hook.py:134-149, 178-200, 290-291)
- `>>` errors: `no run to nudge: attach one with /superlite:attach <run>` and `nothing to send: write the message after >>`. (src: plugin:skills/swarm/scripts/cloud_hook.py:197-199)
- Hook lines are blocked before they reach Claude, so a `>>` nudge costs no tokens. (src: plugin:skills/swarm/scripts/cloud_hook.py:130-131, 315-320)
- `/superlite:give <run> <email>`: prints `<name> given to <handle> (<email>)`; with no email, `usage: /superlite:give <run> <email>`. (src: plugin:skills/swarm/scripts/cloud_hook.py:121-127, 221-227)
- Giving a run you are attached to clears the attachment. (src: plugin:skills/swarm/scripts/cloud_hook.py:107-118)
- Per-run entries: `/superlite:runs` syncs one `attach` and one `watch` slash entry per run, named `superlite:attach-<name>` and `superlite:watch-<name>`, with the description `<status> · step <n> · <agent>` (`step ?` when unknown). An admin sees other owners' runs as `<owner>.<name>`, which maps to the API ref `<owner>/<name>`. (src: plugin:skills/swarm/scripts/cloud_entries.py:19-43, 54-77)
- The status line shows, in order: `ATTACHED <run>` (plus ` · new: <text>`), else `new: <text>` for an unread notice, else `<name> running · step <n> · <doing>` for the first running run, else `<name> <status>` of the newest run. (src: plugin:skills/swarm/scripts/cloud_status.py:133-154)
- The status line data comes from `GET /api/status`: `{notices, runs}`; each run has `name`, `status`, `step`, `doing`, `agent`, for non-terminal runs only. Reading status does not mark notices seen. (src: src/slcloud/api.py:93-96; src/slcloud/runs.py:123-140)
- `doing` is the tool and target (`Edit api.py`) of the newest event that has a step, or its text or path. (src: src/slcloud/runs.py:115-120, 131-138)
- NOTE: the status line has a `renamed <from> to <to>` branch fed by a `last_event` field; `GET /api/status` does not send `last_event`, so that branch is never reached. (src: plugin:skills/swarm/scripts/cloud_status.py:141-144; src/slcloud/runs.py:139)

## Ownership

- Members have a handle and an email. A handle is lowercase `a-z`, `0-9` and `-`; it is unique across all workspaces. Error: `handle must be a-z, 0-9 and -`, or `409 handle taken`. (src: src/slcloud/members.py:16, 23; src/slcloud/errors.py:45-50; src/slcloud/api.py:39-41)
- Email is lowercased and must look like `x@y.z`; otherwise `invalid email`. Emails are unique (`email already in use`). (src: src/slcloud/members.py:30-34, 53)
- Roles: `admin` and `member`. Every token belongs to one member and carries the member's role. (src: src/slcloud/members.py:15; src/slcloud/auth.py:46-52)
- Changing a role updates all of the member's tokens too. (src: src/slcloud/members.py:105-108)
- A run belongs to one owner. `get_run` shows a run only to its owner or to an admin; anything else is `not found` (HTTP 404), the same as a run that does not exist. (src: src/slcloud/runs.py:37-52; src/slcloud/api.py:26-29)
- Run reference forms: a run name (yours), `handle/name` (another owner's), or a task id `t_...`. A name matches your newest run of that name, a live one first. (src: src/slcloud/runs.py:29-52)
- Every owner-only action goes through `get_run`: watch (events), nudge, attach, approve (`respond`), cancel, give, and `GET /api/tasks/<run>`. (src: src/slcloud/api.py:109-141; src/slcloud/stream.py:70-103)
- Give: `POST /api/runs/<run>/give {"email": ...}`. The target must be an unlocked member of the same workspace, else `404 {"error": "no such member"}`. A non-string or missing email is `missing field: email`. (src: src/slcloud/api.py:98-108; src/slcloud/runs.py:60-64)
- Giving to the current owner is a no-op that returns the run. (src: src/slcloud/runs.py:65-66)
- On give, one transaction changes the owner, adds a `given` event `{from, to, to_email, name}`, and adds a notice for the new owner with the text `given by <giver> to <handle> (<email>)`. (src: src/slcloud/runs.py:67-91)
- The run name may gain a number suffix on give if the same workspace and repo already has a live run with it. (src: src/slcloud/runs.py:69-73)
- If two gives race, the loser gets `not found` because it no longer owns the run. (src: src/slcloud/runs.py:77-81)
- The new owner's status line shows `new: given by <giver> to <handle> (<email>)`; in `/superlite:runs` the mark is `new · given by <handle> (<email>)`. Notices are marked seen when the owner lists runs, watches, attaches or nudges the run. (src: plugin:skills/swarm/scripts/cloud_status.py:134; plugin:skills/swarm/scripts/cloud.py:77-82; src/slcloud/runs.py:98-104). NOTE: the README example `new: login_fix from chris` does not match the server text, which is `given by chris to pat (pat@example.com)`.
- Admins can list, watch, nudge, approve, cancel and give every run in the workspace. (src: src/slcloud/runs.py:50; src/slcloud/api.py:79-83)
- Locking a member deletes their tokens, web sessions and invites. A locked member cannot receive a run and their open event stream closes. (src: src/slcloud/members.py:113-120; src/slcloud/runs.py:63; src/slcloud/stream.py:83-87)
- Accounts: a member registers on the server sign-in page with an invite code; a new invite comes from `slcloud invite <handle>`. (src: src/slcloud/accounts.py:51-60, 79-91; src/slcloud/cli.py:253-265)

## Run lifecycle

- Statuses: `queued`, `running`, `waiting`, `done`, `failed`, `cancelled`. (src: src/slcloud/engine.py:16-23)
- Allowed moves: queued to running or cancelled; running to waiting, done, failed or cancelled; running back to queued when its worker crashed (`Engine.recover`) or stopped before starting it (`Engine.unclaim`); waiting to queued or cancelled; done, failed and cancelled are final. Any other move is rejected with `<from> -> <to>` (HTTP 409). (src: src/slcloud/engine.py:16-23, 173-174; src/slcloud/api.py:35-37)
- Terminal statuses are `done`, `failed`, `cancelled`. (src: src/slcloud/stream.py:27; src/slcloud/runs.py:17)
- Submit: the run is inserted as `queued` and a `status` event `{"to": "queued"}` is written. (src: src/slcloud/engine.py:96-100, 68-70)
- Claim: the worker takes the oldest `queued` run and moves it to `running`; only one worker can win a given run. (src: src/slcloud/engine.py:149-163)
- Plan: when the agent ends its turn with the plan marker, a `result` event is added and the run moves to `waiting` with `session` and `plan` saved. The run directory is kept. (src: src/slcloud/worker.py:250-253, 65-72)
- Resume: after approve the run is `queued` again with an `answer`; the worker resumes the saved session in the kept run directory and sends the answer as the prompt. (src: src/slcloud/worker.py:192-194)
- Build ends: the branch is handed back, a `handback` event `handed back on <branch>` and a `result` event are added, and the run moves to `done` with the result `{branch, sha, pushed, bundle, fetch}`. (src: src/slcloud/worker.py:270-277; src/slcloud/gitops.py:25-30)
- Fail: any error moves the run to `failed` with `error` set to the masked message, last 2000 characters. A worker exception reads `<ExceptionType>: <message>`. (src: src/slcloud/worker.py:56-60, 278-279)
- Known failure messages: `no <provider> key` (no key stored for the agent's provider), `invalid base`, `timed out` (a sandbox job passed its time limit), `agent failed`. (src: src/slcloud/worker.py:185, 190, 242, 248)
- The time limit of one sandbox job is 3600 seconds. (src: src/slcloud/sandbox.py:29)
- Cancel: `POST /api/tasks/<run>/cancel` or `/cancel` moves the run to `cancelled`. The worker polls, sees it, kills the agent and sandbox, and changes and emits nothing more. (src: src/slcloud/engine.py:191-193; src/slcloud/worker.py:44-53, 144-149)
- Nothing is written after `cancelled`: live events are inserted only while the run is not cancelled. (src: src/slcloud/engine.py:200-206)
- Cancelling a `done` or `failed` run is rejected: `done -> cancelled`. (src: src/slcloud/engine.py:173-174)
- Every status change writes a `status` event `{"to": <status>}` and notifies the workspace webhooks. (src: src/slcloud/engine.py:68-70, 72-77, 180-182)
- The run directory is deleted when the run is not `waiting` after the worker is done with it. (src: src/slcloud/worker.py:63-73)
- Hand-back push: the branch is `superlite/sessions/<name with - for _>`. If the push to origin succeeds the result has `pushed: true` and `fetch` is `git fetch origin <branch>`. (src: src/slcloud/gitops.py:89, 131-142)
- If the push fails or origin is unreachable, a bundle `<task id>.bundle` is written under the data directory and the result has `pushed: false`, `bundle` set and `fetch` as `git fetch <bundle-url> refs/runs/<id>:refs/heads/<branch>`. (src: src/slcloud/gitops.py:143-147, 123-125)
- `fetch_command` swaps `<bundle-url>` for `<SLCLOUD_URL>/api/tasks/<id>/bundle`; that route returns the file or 404. (src: src/slcloud/mcp_server.py:71-83; src/slcloud/api.py:131-137)
- Secret-looking files are never committed on hand-back: `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`, `.npmrc`, `.netrc`, `.pypirc`, `credentials*.json`. (src: src/slcloud/worker.py:26-29)
- Nudge delivery: an accepted nudge is `queued`, then `delivered` (a `nudge` event `{by, text}` appears) or `unsupported`. If the agent cannot take nudges the run gets a `notice` event `nudges are off`. (src: src/slcloud/stream.py:103-117; src/slcloud/worker.py:150-172)
- Nudging a finished run is `409 {"error": "<name> has ended"}`; empty text is `400 text required`. (src: src/slcloud/stream.py:109-114)

Diagram (run states):

```mermaid
stateDiagram-v2
  [*] --> queued: submit_task
  queued --> running: worker claims
  queued --> cancelled: cancel
  running --> waiting: plan ready
  running --> done: branch handed back
  running --> failed: error, timeout
  running --> cancelled: cancel
  running --> queued: worker crashed
  waiting --> queued: approve
  waiting --> cancelled: cancel
  done --> [*]
  failed --> [*]
  cancelled --> [*]
```

## Repo cache

- The server keeps one bare git repo per workspace and repo at `<data>/repos/<workspace>/<first 16 hex of sha256(repo url)>.git`. (src: src/slcloud/repocache.py:123-125, 36-41)
- Before each run the worker fetches `+refs/heads/*:refs/heads/*` with `--prune` from origin, so only new commits travel, then points the cache's HEAD at origin's default branch so base `HEAD` resolves. (src: src/slcloud/repocache.py:62-77; src/slcloud/worker.py:200-201)
- The run directory is a light clone: `git clone --shared --no-checkout` of the cache, then `checkout <base>`. (src: src/slcloud/repocache.py:79-83; src/slcloud/worker.py:202)
- Fetch, clone and hand-back for one repo run under a lock (a thread lock plus a file lock `<cache>.lock`), so two runs on the same repo do not collide. (src: src/slcloud/repocache.py:43-54; src/slcloud/worker.py:200)
- Git runs with `core.hooksPath=/dev/null` and `core.fsmonitor=` so a repo cannot run its own hooks on the server; prompts are off (`GIT_TERMINAL_PROMPT=0`). (src: src/slcloud/repocache.py:13, 17)
- Each git call has a 600 second timeout; a timeout is `git <cmd> timed out`. (src: src/slcloud/repocache.py:12, 19-22)
- The cache is mounted read-only into the sandbox at the same path (a shared clone needs its objects). (src: src/slcloud/worker.py:87)
- After a run the worker removes caches idle more than 14 days (by modified time) that no live run uses, along with their lock files. (src: src/slcloud/repocache.py:128-148; src/slcloud/worker.py:282-290)
- Pushes use `--force-with-lease=refs/heads/<branch>:<expected sha>` so a branch another client created after the check is never advanced; an owned branch must also fast-forward. (src: src/slcloud/repocache.py:96-112)
- The session inside the run directory is created with `superlite-cli session create --slug <name with -> --base <base> --branch-name superlite`. (src: src/slcloud/worker.py:203-204)

## Names

- A run name is 1 to 3 words of `a-z0-9` joined by `_`; otherwise `name must be 1-3 words of a-z0-9 joined by _`. (src: src/slcloud/names.py:9, 26-29)
- With no name given, the name is made from the prompt: lowercase words; drop the stop words `the a an for of to in on and with my our`. (src: src/slcloud/names.py:6, 12-20)
- If the first word is one of the verbs `fix add remove update make build change refactor improve rename delete support`, the name is `<first content word after the verb>_<verb>`, for example "Fix the login redirect" becomes `login_fix`; with nothing after the verb the name is the verb. (src: src/slcloud/names.py:7-23)
- Otherwise the name is the first two content words joined by `_`; an empty prompt gives `run`. (src: src/slcloud/names.py:15, 24)
- The session name is the run name with `_` replaced by `-` (`login_fix` is `login-fix`), and the branch is `superlite/sessions/<that>`. (src: src/slcloud/names.py:32-33; src/slcloud/gitops.py:89, 131)
- Names are unique among live runs of the same workspace and repo. A clash adds a number: `login_fix` becomes `login_fix_2`, then `_3`; a three-word name gets the number glued on (`a_b_c2`). (src: src/slcloud/engine.py:91-95; src/slcloud/names.py:36-50)
- Once a run is `done`, `failed` or `cancelled` its name can be reused. (src: src/slcloud/engine.py:93)
- Hand-back checks origin: if `superlite/sessions/<name>` already exists on origin, the run is renamed to the next free name and the session is renamed too. The user sees a `rename` event `{from, to, why: "branch taken on origin"}` and a `notice` `renamed <old> to <new>: branch taken on origin`. (src: src/slcloud/gitops.py:111-118; src/slcloud/worker.py:255-259)
- The replacement name avoids both origin's branches and other live runs. (src: src/slcloud/gitops.py:114; src/slcloud/engine.py:113-119)
- If origin cannot be reached, the notice is `origin unreachable, keeping <name> locally: <error>` and the work goes to the bundle. (src: src/slcloud/gitops.py:120-125)
- The client refreshes the attached run's name from the server by task id after a rename. (src: src/slcloud/stream.py:78; plugin:skills/swarm/scripts/cloud_hook.py:73-104)

## Sandbox and keys

- Settings: `SLCLOUD_SANDBOX` is `docker` (default) or `process`; `SLCLOUD_GVISOR` `1`, `true` or `yes` adds `--runtime runsc`; `SLCLOUD_WORKER_IMAGE` defaults to `slcloud-worker:0.1.0`. (src: src/slcloud/config.py:15-17, 26-36; src/slcloud/sandbox.py:182)
- A docker sandbox runs `docker run --rm -i` with 2 CPUs, 4 GB memory, `--pids-limit 512`, `--cap-drop ALL` and `--security-opt no-new-privileges`. (src: src/slcloud/sandbox.py:30-31, 179-182)
- The run directory is mounted at `/work` and is the working directory. (src: src/slcloud/sandbox.py:183)
- The only environment variables passed in are the job's: the one provider key for the agent's provider (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` or `CURSOR_API_KEY`), passed by name with `-e` so the value is not on the command line. (src: src/slcloud/worker.py:188; src/slcloud/sandbox.py:187-188; src/slcloud/adapters.py:85, 109, 132, 145)
- Only the docker settings needed to find the daemon (`DOCKER_HOST`, `DOCKER_CONTEXT`, `DOCKER_CONFIG`, `DOCKER_CERT_PATH`, `DOCKER_TLS_VERIFY`) pass through to the docker CLI, never job secrets. (src: src/slcloud/sandbox.py:147-149, 159-165)
- No network flag is set, so a sandbox has network access. (src: src/slcloud/sandbox.py:179-188; SECURITY.md:15)
- The agent's own state (`/root/.claude`, `/root/.codex`, `/root/.gemini`, `/root/.cursor`, `/root/.config/cursor`) is mounted from a folder beside the checkout, never inside it, so it is never committed. It is removed with the run directory. (src: src/slcloud/sandbox.py:221-262, 243-245)
- Each step (the agent turn, creating the session, committing, renaming) is its own container named `slcloud-<12 hex>`, all sharing the run directory and state. NOTE: the README's "one container per run" is loose; the code comment says "per-turn containers of one run". (src: src/slcloud/sandbox.py:190-193, 221; src/slcloud/worker.py:89-104)
- The Claude command is `claude -p --bare --plugin-dir /opt/superlite --output-format stream-json --verbose --permission-mode acceptEdits`. `--bare` skips hooks, plugin sync and project auto-discovery. (src: src/slcloud/adapters.py:88-90; SECURITY.md:13)
- The worker image pins the agent CLIs (Claude 2.1.325, Codex 0.169.0, Gemini 0.68.0, Cursor 2026.11.13-eacade1) and the superlite plugin tag `v4.6.2` as build args. (src: Dockerfile.worker:24-29)
- Providers are `anthropic`, `openai`, `gemini`, `cursor`; agent `claude` uses `anthropic`, `codex` uses `openai`, `gemini` uses `gemini`, `cursor` uses `cursor`. (src: src/slcloud/vault.py:13; src/slcloud/adapters.py:85, 109, 132, 145)
- Keys are one per workspace and provider, encrypted with a Fernet key derived as the SHA-256 of `SLCLOUD_MASTER_KEY`. (src: src/slcloud/vault.py:23-35; SECURITY.md:19)
- Only an admin can store a key: `PUT /api/keys/<provider>` with `{"key": ...}`; others get `403 admin only`; an unknown provider is `404 unknown provider`. (src: src/slcloud/setup.py:86-91)
- The key is tested with the provider before it is stored. `slcloud key set <provider>` reads it from stdin and prints `<provider> key ending <last4> stored; works: <works>`; a rejected key prints `<provider> key rejected by provider; nothing stored (<why>)`; an empty stdin prints `no key on stdin`. (src: src/slcloud/setup.py:96-103; src/slcloud/cli.py:102-120)
- A key of 4 characters or fewer shows no last 4. Everywhere else only the last 4 characters show, as `***<last4>`. (src: src/slcloud/vault.py:54-67)
- With the wrong master key, reading a key fails with `cannot decrypt key: wrong master key`. (src: src/slcloud/vault.py:44-46)
- Keys never reach events or errors: they are masked with the run's key, and `sk-`, `key-`, `AIza`, `ghp_` patterns become `[redacted]`. (src: src/slcloud/worker.py:56-60; src/slcloud/adapters.py:25-29; src/slcloud/capture.py:50-54)
- A missing key fails the run with `no <provider> key` before any sandbox starts. (src: src/slcloud/worker.py:183-185)

## Live events

- The stream is Server-Sent Events at `GET /api/runs/<run>/events?after=N`; the `Last-Event-ID` header overrides `after`. (src: src/slcloud/stream.py:70-81)
- Each frame is `id: <n>`, `event: <kind>`, `data: <json>`; the data always carries `run: <name>` first. (src: src/slcloud/stream.py:49-53)
- A `: keep-alive` comment is sent after 15 quiet seconds. (src: src/slcloud/stream.py:31, 55-57)
- Event kinds: `status` (`{to}`), `text`, `tool`, `file`, `result` (`{text}`), `nudge` (`{by, text}`), `notice` (`{text}`), `rename` (`{from, to, why}`), `handback` (`{text}`), `given` (`{from, to, to_email, name}`). (src: src/slcloud/engine.py:68-70; src/slcloud/capture.py:20, 68; src/slcloud/worker.py:137, 172, 251, 259, 273; src/slcloud/runs.py:83)
- `text`, `tool` and `file` events carry a running `step` number (1, 2, 3, ...); `text` is stored whole, `thinking` is cut to 4000 characters, other fields to 500; paths under `/work/` are shown relative (`/work/api.py` shows `api.py`). (src: src/slcloud/capture.py:11, 15-18, 57, 84-86)
- Text events are throttled to one per 0.25 seconds and held back if the tail might be the start of a secret. (src: src/slcloud/capture.py:28, 36-48, 80)
- The stream ends after the first terminal `status` event, once the remaining events are flushed. (src: src/slcloud/stream.py:43-47, 52-53)
- The stream also ends if the member is locked or removed, or the run is no longer visible. (src: src/slcloud/stream.py:83-91)
- The run is pinned by task id when the stream opens, so a rename or give does not retarget it. (src: src/slcloud/stream.py:78)
- An unknown or invisible run on the stream is `404 {"error": "not found"}`. (src: src/slcloud/stream.py:73-75)
- Events can also be read as a list with `GET /api/tasks/<run>/events`. (src: src/slcloud/api.py:127-129)
- Order for a plan run: `status queued`, `status running`, `text`/`tool`/`file` events with steps, `result` (the plan), `status waiting`; after approve, `status queued`, `status running`, more steps, `handback`, `result`, `status done`. (src: src/slcloud/engine.py:96-100, 160, 180; src/slcloud/worker.py:250-277)
