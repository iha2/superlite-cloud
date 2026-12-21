# Feature: Bitbucket credentials for runs (adds to git host credentials)

**Builds on:** docs/plans/2026-12-21-git-host-credentials.feature.md (GitHub, committed f74e4c3). Same spec: docs/plans/2026-12-21-git-host-credentials.spec.md.
**Branch:** feature/git-host-credentials (same worktree, same PR).

## Goal

A run on a bitbucket.org repo acts as the member who started it, as GitHub runs already do. The run uses the member's Bitbucket API token: commits carry their name, the push goes out as them, a PR opens when the run ends done, and `bkt` in the sandbox is logged in as them. With no Bitbucket credential, the run falls back to today's behaviour and the feed says so, as for GitHub.

## What changes

- **CLI.** `slcloud git-token set bitbucket --email <atlassian email>` reads the API token from stdin, validates it, and prints `bitbucket: saved (…last4, login <username>)`. `--email` is required for Bitbucket and rejected for GitHub.
- **Web, Settings → Git hosts.** A Bitbucket row with **Paste token**, which asks for the Atlassian email and the token, and **Disconnect**. There is no Connect button for Bitbucket (see Decisions).
- **API.** `PUT /api/git-hosts/bitbucket` and `/web/api/git-hosts/bitbucket` take `{token, email}`. A missing email gives `works:false` with "Bitbucket needs your Atlassian account email".
- **Sandbox.**
  - git helper for `https://bitbucket.org`, with username `x-bitbucket-api-token-auth`.
  - `user.name` set to the Bitbucket display name. `user.email` set to the member's cloud email (the earlier decision).
  - `BKT_HOST=https://bitbucket.org`, `BKT_TOKEN`, `BKT_USERNAME=<atlassian email>`, so `bkt` works with no login.
- **Worker image.** `bkt` is pinned to v0.43.1. The `.deb` is checked against a sha256 hard-coded in the Dockerfile, which matches the release's `checksums.txt`. Then `RUN bkt --version`.
- **PR on done.** The Bitbucket REST call reuses an open PR for the branch, otherwise it creates one. A `HEAD` base resolves to the repo's `mainbranch`. The feed shows a `pr` event; the task row links to `https://bitbucket.org/<ws>/<repo>/pull-requests/<n>`.
- **Redaction.** Atlassian API tokens (`ATATT…`) show as `***last4` in events and logs, like GitHub tokens.
- **Docs.**
  - CLI, REST, sandbox and configuration pages.
  - The five token scopes: `read:user:bitbucket`, `read:repository:bitbucket`, `write:repository:bitbucket`, `read:pullrequest:bitbucket`, `write:pullrequest:bitbucket`.
  - Where to create the token: "Create API token with scopes", app Bitbucket.

## Acceptance checks

1. `echo $TOKEN | slcloud git-token set bitbucket --email you@co` prints `bitbucket: saved (…last4, login <you>)`. A token without the scopes prints `rejected: bitbucket: token lacks a required scope (read:user:bitbucket …)`, stores nothing and exits 1.
2. Settings → Git hosts → Bitbucket → Paste token (email + token) shows *Connected as <you> (…last4)*. **Disconnect** clears it.
3. A run on a bitbucket.org repo that ends done shows a "Pull request #N" link on the feed and the task row. The commit author is your Bitbucket display name with your cloud email.
4. In the sandbox, `bkt pr list` works and `git push` works with no prompt.
5. Without a Bitbucket credential, the run pushes as today and the feed says "No Bitbucket credential for <you>: pushed with worker credentials, no PR opened."
6. Grep the run's events, `result` and the worker log for the token: there are no matches. `echo $BKT_TOKEN` shows `***last4`.
7. `podman build -f Dockerfile.worker` passes `RUN bkt --version`.

## Decisions (please confirm)

| Decision | Why | Cost if wrong |
|---|---|---|
| Bitbucket connects by API token only (CLI and web paste). There is no OAuth button in this change. | Bitbucket OAuth access tokens expire after 2 hours and need refresh handling. Refresh is still the deferred spec item 6. | You paste a token once instead of clicking Connect. OAuth can be added with refresh later. |
| The CLI is `bkt` (avivsinai/bitbucket-cli, MIT, last release 2026-12-18), pinned and checksum-verified. | Atlassian ships no Bitbucket CLI; `acli` has no Bitbucket commands. `bkt` is the most active gh-style tool and runs from env alone. | It's a third-party binary in the image. Pinning plus the sha256 check limit that risk, and the PR-on-done path doesn't depend on it. |
| The Atlassian email is stored with the credential and used only for API Basic auth and `BKT_USERNAME`. Commits use the member's cloud email. | Bitbucket API tokens need `email:token`. The commit email decision stands. | If the two emails differ, the commits show the cloud email. |
| Git over HTTPS uses username `x-bitbucket-api-token-auth`. | This is Atlassian's documented static username for API tokens. | Push fails. I'll check it with your real token at try-out. |

## Integration outline

Ten tasks on the existing modules, each a small additive change. The GitHub behaviour and every frozen interface stay as they are.

- `githosts` and `hostapi`: Bitbucket host, validation, scope message.
- Routes, CLI and cookie routes: `--email`, and no OAuth for Bitbucket.
- `sandboxgit`: helper and `BKT_*`.
- `pullrequest`: Bitbucket PR.
- `worker`: host detection, commit email.
- `adapters`/`capture`: `ATATT` redaction.
- `Dockerfile.worker`: `bkt`.
- Web: Bitbucket row with email, and Bitbucket PR links in `RunFeed`, `RunsTable` and `runviews`.
- Docs.
- An e2e test with a fake Bitbucket.

Ported from the approved prototype's Bitbucket code. Affected tests only at finish.

## Not verified until try-out

A real Bitbucket push and PR. Your current token still returns 403 for missing scopes, so a new token with the five scopes is needed.
