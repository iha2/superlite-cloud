# Spec: git-host-credentials

## Intent

Today a cloud run can only use the worker's single, host-wide git login. The agent in the sandbox has no git identity (its commit failed), no host login and no `gh`. Runs hand back by pushing `superlite/sessions/<slug>` and never open a PR. Each run should act as the member who started it: commits, pushes and the PR show that member's name, using the member's own host credential, stored encrypted.

**Scope (2026-12-21, after the prototype try-out):** this change ships **GitHub (github.com) and Bitbucket (bitbucket.org)**. Bitbucket connects by API token only (no OAuth until refresh lands, Done 6), uses `bkt` in the sandbox, and stores the Atlassian email for Basic auth (review plan: `2026-12-21-git-host-bitbucket.feature.md`). GitLab follows in a later change through the same host registry. The prototype already proved their API shapes, including Basic `email:token` auth for Bitbucket API tokens. Until then, repos on those hosts get the fallback (Done 5). Items below that name Bitbucket or GitLab apply to that later change.

## Goals

- Store one git host credential per member per host (github.com, bitbucket.org, gitlab.com), sealed with the existing vault.
- Connect a host from the web UI with OAuth, or from the terminal by pasting a token. Validate every credential on save. Never print or return a token; show only the last 4 characters.
- In the sandbox, give the run's repo host a git credential helper that uses the starter's credential, and set git `user.name`/`user.email` from the starter's account. With that the agent can commit, fetch and push.
- Install `gh` and `glab` in the worker image, authenticated through `GH_TOKEN` / `GITLAB_TOKEN`.
- When a run ends **done**, push its branch as the starter and open a PR/MR against the base branch. Post the link on the run feed and the task row.
- Fall back to today's behavior when the starter has no credential for the host, and say so on the feed.

## Non-goals

- Self-hosted GitLab, GitHub Enterprise, any other host (they get the fallback).
- GitHub App installs, org-level or workspace-shared git credentials.
- A Bitbucket CLI in the image (there is no maintained official one; PRs are opened over REST).
- Changing the superlite plugin's factory commands (`slcloud` is the CLI home).
- Removing worker-level git credentials.

## Constraints

- A token never appears in: event data, task `result`, hand-back logs, audit rows, process argv, API responses, CLI output or exception text. Only `last4` is shown.
- A credential is visible to and manageable by its owner only. Admins cannot read another member's token.
- The OAuth callback URL is derived from `SLCLOUD_URL`. It works on `http://localhost:<port>` and on an https domain.
- Existing interfaces stay unchanged: `/api/keys`, `/web/api/provider-keys`, `safe_hand_back` callers, the `HandBack` fields, and the event kinds already in use.
- A missing, expired or revoked credential never fails a run that would succeed today.

## Done looks like

1. `slcloud git-token set github` reads a token from stdin, validates it against the host, stores it, and prints `github: saved (…last4, login <login>)`. A bad token prints `rejected: <reason>`, stores nothing, and exits non-zero. `git-token list` shows host, login, last4, source and expiry. `git-token remove <host>` deletes the credential.
2. Settings → **Git hosts** lists the three hosts with their state. **Connect** (shown only when that host's OAuth client is configured) goes to the host and back, then shows *Connected as <login> (…last4)*. **Paste token** and **Disconnect** work the same as in the CLI.
3. In a run started by a connected member, `git commit` in the sandbox succeeds with author `<host name or handle> <member email>`. `git push` to the real host and `gh pr list` / `glab mr list` work.
4. A run that ends done on a connected host pushes `superlite/sessions/<slug>` as the member and opens a PR/MR to the base branch. If one already exists for the branch, it is reused. A `pr` event with the URL appears on the feed, and the task row shows the PR link.
5. A run on a host the member has not connected, or on an unsupported host, behaves as today, plus a notice: `No <Host> credential for <handle>: pushed with worker credentials, no PR opened. Connect it in Settings → Git hosts.`
6. Expiring OAuth tokens (GitLab, Bitbucket) are refreshed before a run starts and before the PR is opened. A refresh failure triggers the fallback (5) with the reason. *(Later change: GitHub OAuth App tokens do not expire. In this change, a revoked or rejected GitHub token triggers the fallback (5) with the reason.)*
7. A token printed by the agent, or present in a git error, shows as `***last4` in events and logs. Tests assert the raw value never appears in events, `result`, logs or API output.

## Decided

| Item | Value |
|---|---|
| Hosts | `github` (github.com), `bitbucket` (bitbucket.org), `gitlab` (gitlab.com) |
| GitHub OAuth | OAuth App, scope `repo` (+ `read:user`); tokens do not expire |
| GitHub PAT | Fine-grained: Contents RW, Pull requests RW, Metadata R |
| GitLab | PAT scopes `api`, `write_repository`; OAuth scopes `api read_user`, 2h access token + refresh |
| Bitbucket | API token scopes `read:user`, `read:repository`, `write:repository`, `read:pullrequest`, `write:pullrequest` (Basic `email:token`); OAuth consumer scopes `account repository:write pullrequest:write`, 2h access + refresh |
| Commit identity | name = host profile name, else login, else member handle; email = member's cloud email |
| Worker-level login | Kept: repo cache clone/fetch, plus the fallback push |
| OAuth config | `SLCLOUD_{GITHUB,GITLAB,BITBUCKET}_CLIENT_ID` / `_CLIENT_SECRET`; callback `${SLCLOUD_URL}/web/api/git-hosts/<host>/callback` |
| CLI | `slcloud git-token set|list|remove <host>`, token from stdin |

## Left to the builder / plan

Table and module layout, how the sandbox helper gets the token (env or a mounted file), the refresh margin, the PR title/body text, the web component layout inside the Astryx set.

## Diagrams

```mermaid
flowchart LR
  UI[Settings: Git hosts] -->|OAuth / paste| API[/web/api/git-hosts/]
  CLI[slcloud git-token] -->|bearer| BAPI[/api/git-hosts/]
  API --> V[(git_credentials, sealed)]
  BAPI --> V
  W[worker: run start] -->|refresh, unseal| V
  W -->|helper + identity + GH_TOKEN| S[sandbox agent]
  W -->|done| P[push as user + open PR]
  P -->|pr event, result.pr_url| F[run feed / task row]
  W -->|no credential| FB[today's push + notice]
```
