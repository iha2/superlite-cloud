# Feature: per-user git host credentials

**Spec:** `docs/plans/2026-12-21-git-host-credentials.spec.md` (the spec wins if this plan drifts)

## Goal

Cloud members (and admins) run agents against GitHub, Bitbucket and GitLab repos. Each run should act as the member who started it: the agent can commit, fetch and push with that member's own credential, and a run that ends done opens a PR/MR under their name. Today there is only one worker-wide git login, the sandbox has no git identity, and no PR is ever opened.

## What changes

**Web UI.** A new Settings tab, **Git hosts**, has one row per host: GitHub, Bitbucket and GitLab.
- **State.** Each row shows *Not connected*, or *Connected as `<login>`*, with last4, source (OAuth/token) and expiry.
- **Buttons.** **Connect** (only if that host's OAuth client is configured), **Paste token** (with the required scopes listed inline) and **Disconnect**.
- **Run view.** A run's feed shows a `pr` event with the PR/MR link. The run list and task row show a PR link when there is one.

**CLI** (`slcloud`, bearer, the same pattern as `key set`):
- `slcloud git-token set github|bitbucket|gitlab [--email E]` reads the token from stdin, validates it and prints `github: saved (…ab12, login octo)`. `--email` is for the Bitbucket API token login and defaults to the member's email.
- `slcloud git-token list` prints `host  login  last4  source  expires`.
- `slcloud git-token remove <host>`.

**Endpoints.** Each member can act on their own credential only.
- Bearer: `GET /api/git-hosts`, `PUT /api/git-hosts/{host}` `{token, email?}` → `{host, login, last4, works, message}`, `DELETE /api/git-hosts/{host}`.
- Cookie: `GET /web/api/git-hosts`, plus `PUT` and `DELETE` with the same shapes.
- OAuth: `GET /web/api/git-hosts/{host}/connect` (302 to the host with signed `state` + PKCE) and `GET /web/api/git-hosts/{host}/callback` (exchanges the code, validates, stores, then 302 to `/settings?tab=git-hosts`).

**Run sandbox.** These apply when the starter has a credential for the repo's host.
- **Git config.** Set through the `GIT_CONFIG_COUNT/KEY/VALUE` env vars, with no file needed: `user.name` and `user.email`, plus `credential.https://<host>.helper`, a script that reads a run-private token file.
- **Remote.** `origin` is repointed to the real host URL. The cache stays as the `cache` remote.
- **CLI auth.** `GH_TOKEN` (github) or `GITLAB_TOKEN` (gitlab) is set.
- **Commit author without a credential.** `user.name`/`user.email` are still set from the starter, so commits never fail on a missing identity.

**Worker image.** `Dockerfile.worker` installs `gh` (official apt repo) and `glab` (pinned GitLab release .deb), then `RUN gh --version && glab --version`. There is no Bitbucket CLI.

**On done.**
1. Push the branch with the starter's credential.
2. Resolve the base (`HEAD` becomes the remote default branch through `ls-remote --symref`).
3. Open or reuse a PR/MR over the host REST API.
4. Add a `pr` event `{host, url, number}`, and set `result.pr_url`.

**Fallback.** For no credential, an unsupported host, a refresh failure or a rejected push, run today's `safe_hand_back` path (worker login, then a bundle) and post a notice saying why.

## Acceptance checks

1. `echo $BAD | slcloud git-token set github` prints `rejected: …` and exits 1. With a valid fine-grained PAT it prints `github: saved (…last4, login <you>)`. `git-token list` shows it. The token itself never appears in output.
2. Settings → Git hosts: paste a GitLab PAT. The row shows *Connected as …* with last4. **Disconnect** clears it.
3. With `SLCLOUD_GITHUB_CLIENT_ID/SECRET` set for an OAuth App whose callback is `http://localhost:8788/web/api/git-hosts/github/callback`: **Connect GitHub** goes to GitHub and back, and the row shows *Connected (OAuth)*. With no client configured, the Connect button is absent.
4. Send a run on a GitHub repo as a connected member. In the run, `git commit` succeeds with your name and email, `git push` and `gh pr list` work, and when the run ends done the feed shows a PR link that opens a PR to the base branch authored by you.
5. Send a run as a member with no GitHub credential. It hands back as today, and the feed says `No GitHub credential for <handle>: pushed with worker credentials, no PR opened…`.
6. Grep the run's events, `result` and the worker log for the token: there is no match. If the agent `echo`es `$GH_TOKEN`, the feed shows `***last4`.
7. A second member cannot see or delete the first member's credential (API returns only their own rows; DELETE of another's = 404).

## Code map

**Stand-up.**
- `app.build(settings)` (`src/slcloud/app.py:74`) has two FastAPI apps behind `_Front` (:57). `/web/api` is the cookie app, `PAGE_TREES` (:45) go to the Next proxy, and everything else is the bearer app.
- `webapi/__init__.py` auto-mounts any module that exports `router` and runs `check_origin` on unsafe methods.
- Local: `podman compose` in the main checkout at `http://localhost:8788` (needs `SLCLOUD_URL=http://localhost:8788`).
- Tests: `python -m pytest -q -m "not slow"`, flat `tests/test_<module>.py`, plus `web/tests/*` (vitest). No linter is configured.

**Touched, with seams.**

| Area | Files | Seam |
|---|---|---|
| Storage | `migrate.py` `TABLES` (:18), `vault.py` `seal/unseal/mask/_tail` | new table `git_credentials`; reuse `Vault.seal` |
| Domain | **new** `githosts.py` | host registry, validate, store/list/delete, refresh, resolve-for-run |
| Bearer API | `setup.py` `make_router` (:30) | add `/api/git-hosts` routes beside `/api/keys` |
| Cookie API | **new** `webapi/githosts.py` | auto-mounted; uses `need_session` (`common.py:67`) |
| OAuth | **new** `oauth.py`; `config.py` (`public_url` :35) | client id/secret settings; state signed with the vault key |
| CLI | `cli.py` `main` (:373), `_key_set` (:103) pattern | `git-token` subcommand |
| Worker | `worker.py` `starter_env` (:299), `_run_task` (:388), done path (:540-549) | inject sandbox git env; PR step after `safe_hand_back` |
| Sandbox | `sandbox.py` `Job`/`DockerRunner.argv` (:180) | extra mount for the token file; env stays `-e NAME` |
| PR | **new** `pullrequest.py` | REST create/reuse per host |
| Redaction | `adapters.redact` (:34), `capture.py:23` | add `github_pat_ gh[ousr]_ glpat- gloas- ATBB ATCTT` |
| Image | `Dockerfile.worker`; `tests/test_packaging.py` (ARG pins, curl retry rule) | gh + glab + version check |
| Web | `web/app/settings/page.tsx:72`, **new** `web/components/GitHosts.tsx`, `web/lib/apiWorkspace.ts`, `web/lib/types.ts`, `RunFeed.tsx` | Astryx (`@astryxdesign/core`), the same as `ModelKeys.tsx` |
| Docs | `docs-site/.../reference/cli.md`, `reference/rest.md`, `run/sandbox-and-keys.mdx`, `server/configuration.mdx` | `tests/test_docs.py` |

**Frozen.**
- `/api/keys` and `/web/api/provider-keys`.
- `safe_hand_back(...)`'s signature and the `HandBack` fields. `result` only gains an optional `pr_url`.
- Existing event kinds.
- `starter_env` return keys (only additions).
- `Principal`, the `members` schema.
- Env values stay out of argv (`test_env_values_not_in_argv`).

**Conventions.**
- Admin-only writes on workspace keys. Git credentials are self-only.
- `mask()` runs over every message that carries a secret.
- curl lines use `--retry 3 --connect-timeout 20`.
- Migrations add entries to the `TABLES`/`COLUMNS` dicts.

**Parallel work.** `run-preview-urls` and `reopen-ended-runs` also touch `worker.py`, `sandbox.py`, `migrate.py`, `config.py`, `Dockerfile.worker`, `RunFeed.tsx` and `types.ts`. New logic lives in new modules, and those shared files get small additive hooks only, to keep rebases cheap.

## Decisions

- Decided: GitHub uses an OAuth App (`repo` scope, non-expiring). Fine-grained PAT is the narrow alternative.
- Decided: hosts are github.com, bitbucket.org and gitlab.com only. Other hosts get the fallback with a notice.
- Decided: commit email is the member's cloud email. The name is the host profile name, else login, else handle.
- Decided: the worker-level login stays for cache clone/fetch and for the fallback push.
- Decided: CLI home is `slcloud git-token` (same repo as the server). No plugin change.
- Ruling: the token reaches the sandbox as a 0400 file in a run-private tmp mount read by the helper, plus a `GH_TOKEN`/`GITLAB_TOKEN` env var (because the file can be refreshed mid-run for 2h OAuth tokens, while env vars can't; CLI env tokens may lapse after 2h on GitLab OAuth).
- Ruling: refresh when within 15 min of expiry, at run start, every 30 min while the run is live, and before the PR. A refresh failure triggers the fallback.
- Ruling: OAuth `state` is HMAC'd with the vault key and bound to the session id, expires after 10 min, and uses PKCE (S256) where the host supports it. The callback lives under `/web/api` (no middleware change). Each deployment registers its own OAuth apps with callback `${SLCLOUD_URL}/web/api/git-hosts/<host>/callback`. Localhost http is accepted by all three hosts.
- Ruling: deleting a member deletes their git credentials. A locked member's runs don't start anyway.
- Decided: run only the affected tests at finish (from project memory: avoid full suites for now).
- Decided (2026-12-21, after the try-out): **integrate GitHub only.** The Settings tab lists GitHub. Bitbucket and GitLab follow later through the same host registry. This drops `glab`, GitLab/Bitbucket OAuth and token refresh from this build: GitHub OAuth App tokens don't expire, and a revoked token gets the fallback. Proven in the try-out: a real `gh auth token` validated as `iha2` with no token leak. The real Bitbucket rejection path also worked.
- Prototype learned: Bitbucket REST needs Basic `email:token`, so `RunCred` carries an `email` (kept for later). The list endpoints return a bare list, like `/api/keys`. The commit name is the host profile name (e.g. "Iheatu Wogu").

## Prototype scope (L1)

**Keep:** `vault.py`, `migrate.py`/`store.py` (temp SQLite), `cli.py` `main`, the setup router, `webapi/common.py`, and `GitHosts.tsx` against the real Astryx set.

**Build in the sandbox:** `githosts.py` (validate through an injectable HTTP fake that returns the real hosts' JSON shapes), the bearer routes, the CLI `git-token`, the sandbox git env builder plus the helper script (run against a local bare repo), `pullrequest.py` against the fake REST, the OAuth connect/callback against a fake host, and a redaction check.

**Stub:** real hosts, Docker, the worker loop, the Next proxy. A small FastAPI app serves the endpoints and a static page, so the screen can be tried at `localhost:8799`.

## Integration outline

GitHub only. The machine plan is `docs/plans/2026-12-21-git-host-credentials.md`.

1. `git_credentials` migration + `githosts.py` store/validate/refresh. Tests: `test_githosts.py`, `test_migrate.py`.
2. Bearer routes in `setup.py` + `slcloud git-token`. Tests: `test_setup.py`, `test_cli.py`, `test_cli_security.py`.
3. Cookie routes + OAuth (`webapi/githosts.py`, `oauth.py`, `config.py`). Tests: `test_webapi_githosts.py`, `test_oauth.py`.
4. Sandbox git env + token mount (`worker.py` hook, `sandbox.py` mount). Tests: `test_worker.py`, `test_sandbox.py`.
5. PR on done + fallback notice (`pullrequest.py`, worker done path). Tests: `test_pullrequest.py`, `test_worker.py`.
6. Redaction patterns + no-leak tests across events, result and logs.
7. `Dockerfile.worker` gh/glab + version check. Tests: `test_packaging.py`.
8. Web: `GitHosts.tsx`, settings tab, PR link in feed and run row. Tests: `web/tests`.
9. Docs pages + seam check: an end-to-end worker test with a fake host, from credential to PR event.
