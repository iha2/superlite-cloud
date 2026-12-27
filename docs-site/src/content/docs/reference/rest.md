---
title: REST routes
description: Every HTTP route the server answers, and who may call it.
sidebar:
  order: 3
---

:::tip[TL;DR]
Every route needs a Bearer token except `GET /api/health` and the sign-in pages. Admin routes answer 403 `admin only` to members. A run you do not own is a 404.
:::

```text
Authorization: Bearer slc_…
```

## Who may call

- **Bearer**: any valid token.
- **Owner or admin**: the run's owner, or an admin. Others get 404.
- **View, owner or admin**: also a member the run is shared with. Others get 404.
- **Admin**: role `admin`, else 403 `admin only`.

## Routes

| Route | Who | Notes |
|---|---|---|
| `GET /api/health` | Anyone | Returns `{"ok": true}`; no token. |
| `POST /api/tasks` | Bearer | Body `repo`, `prompt`; optional `agent`, `base`, `name`. You are the owner. A run that could not be pushed is 400 with `error` and `problems`, a list of `{code, what, fix}`, and nothing is queued. |
| `GET /api/tasks` | Bearer | Your runs. `?all=1` lists the workspace and needs admin. |
| `GET /api/tasks/{ref}` | Owner or admin | One run. Runs carry `phase` (`building`, `complete`, `done` or null) and `needs_you`, the number of pull request items left for you. |
| `GET /api/tasks/{ref}/events` | Owner or admin | Events as JSON. |
| `GET /api/tasks/{ref}/bundle` | Owner or admin | The bundle file; 404 if none. |
| `POST /api/tasks/{ref}/respond` | Owner or admin | Body `answer`. |
| `POST /api/tasks/{ref}/cancel` | Owner or admin | Cancels the run. |
| `GET /api/me` | Bearer | Who the token belongs to. |
| `GET /api/status` | Bearer | Returns `{notices, runs}`; does not mark notices seen. Each run has `phase` and `needs_you`. |
| `POST /api/runs/{ref}/give` | Owner or admin | Body `email`. |
| `GET /api/runs/{ref}/attach` | Owner or admin | Returns `{run, id, status}`. |
| `GET /api/runs` | Bearer | Every run you may see: yours, shared with you, and your team's, newest `updated` first. Each row has `ref`, `name`, `status`, `phase`, `needs_you`, `waiting_on`, `owner_handle`, `created`, `updated`, `repo`, `access`, `url`. A run not shared with you shows the summary only. Header `X-Last-Event-Id` is the id to pass to `/api/events`. |
| `GET /api/events` | Bearer | Server-sent status changes for every run in your workspace, each with `phase` and `needs_you`. `?after=N` or `Last-Event-ID` resumes; with neither it starts now. Closes when the member is locked. |
| `GET /api/runs/{ref}/plan` | View, owner or admin | Returns `{plans: [{path, markdown, kind}]}`; secrets masked. |
| `POST /api/learn/rows` | Bearer | Body `rows`. |
| `GET /api/learn/totals` | Bearer | Learning totals. |
| `GET /api/lessons` | Bearer | Lessons. |
| `POST /api/lessons` | Bearer | Body `text`. |
| `POST /api/lessons/{lesson_id}/approve` | Admin | Approves a lesson. |
| `POST /api/lessons/{lesson_id}/withdraw` | Admin | Withdraws a lesson. |
| `POST /api/webhooks` | Admin | Body `url` (http or https), `secret`. |
| `POST /mcp` | Bearer | The MCP endpoint; see [MCP tools](/superlite-cloud/reference/mcp/). |
| `GET /api/runs/{ref}/events` | Owner or admin | Server-sent events. `?after=N` or `Last-Event-ID` resumes. Closes at a terminal state or when the member is locked. |
| `POST /api/runs/{ref}/nudge` | Edit permission | Body `text`. Returns 202 `{id, status: "queued"}`. On a `done` or `failed` run it reopens the run and returns 202 `{"id": null, "status": "reopened"}`. 409 `<name> was cancelled; cancelled runs are final` for a cancelled run, and 409 `name in use` when a live run holds the name. |
| `GET /api/agents` | Bearer | Version info for the four agent CLIs. |
| `POST /api/agents/{name}/check` | Bearer | 404 for an unknown agent. |
| `GET /api/keys` | Bearer | Provider and last 4 characters for the workspace. |
| `PUT /api/keys/{provider}` | Admin | Body `key`. Tests the key and stores it only if it works. |
| `GET /api/git-hosts` | Bearer | Your connected git hosts as a bare list of `{host, last4, login, source, expires_at, set_at}`; `expires_at` is null for tokens without an expiry and `set_at` is when the token was saved. Never the token. |
| `PUT /api/git-hosts/{host}` | Bearer | Body `token`, plus `email` for `bitbucket`. Checks the token with the host, and that it can push to the workspace's repos there, and stores it only if it works (a note in `message` names repos it cannot push to). Answers 200 `{host, login, last4, works, message}`; when the host rejects it, `works` is false, `message` says why and nothing is stored. A missing `token` is 422. A Bitbucket save without a non-empty `email` is rejected the same way (`works` false, `Bitbucket needs your Atlassian account email`, nothing stored); a non-text `email` is 422. GitHub ignores any body `email` and commits as your member email. A successful save or delete writes an audit row with the host only. `host` is `github` or `bitbucket`; any other is 404. |
| `DELETE /api/git-hosts/{host}` | Bearer | Removes your token. |
| `GET /api/connect` | Bearer | `?agent=claude` returns `{command}`. |

## Web pages

These use a cookie session, not a Bearer token. A POST is refused unless its `Origin` matches `SLCLOUD_URL`.

| Route | Who | Notes |
|---|---|---|
| `GET /signin`, `POST /signin` | Anyone | Handle and password; success goes to `/tokens`. |
| `GET /register`, `POST /register` | Invite holder | `?code=`; password of 12 or more characters. |
| `POST /signout` | Anyone | Ends the session. |
| `POST /web/api/me/password` | Signed-in member | Change your own password, from Settings > Account. Body `current`, `password` (12 or more characters) and `confirm`. A short or unmatched new password is 400 and does not count as a try. A wrong `current` is 403 `current password is wrong` and counts against the same limit as sign-in: after 5 wrong tries in a row, from either place, the handle waits 15 minutes. During the wait this route answers 429, and sign-in keeps answering 401 `wrong handle or password`. A new password with characters that cannot be stored is 400. Success returns `{}`, signs out your other web sessions, closes their open event streams and cancels your unused invites. This browser stays signed in on a new session cookie, so a copy of the old cookie stops working. If the session or account changed while the request ran (you signed out, another change won, or the member was locked), the answer is 409 and does not count as a try. API tokens keep working. Passwords are never logged or returned. |
| `POST /web/api/runs/check` | Signed-in member | Body `repo`; optional `agent`, `base`. Returns `{base, problems}`: the starting branch a new run would get, and a list of `{code, what, fix, blocks}`. A problem with `blocks` false is a warning. Queues nothing. |
| `PUT /web/api/repos/{name}/start-branch` | Admin | Body `branch`, or null to clear it. The branch runs start from when none is named. Returns `{repo}`, which has `start_branch`. |
| `GET /setup` | Signed-in member | Redirects to `/signin` otherwise. |
| `GET /tokens`, `POST /tokens` | Signed-in member | List and create your tokens; shown once. |
| `POST /tokens/{token_id}/revoke` | Member, or admin in the workspace | Revokes a token. |
| `GET /members` | Admin | Lists members. |
| `POST /members/{member_id}/lock` | Admin | Same workspace only; runs stay. |
| `GET /web/api/git-hosts`, `PUT` and `DELETE /web/api/git-hosts/{host}` | Signed-in member | The same calls for the Git hosts tab in settings. `PUT` takes `token` and, for `bitbucket`, `email`. `GET` lists every supported host as `{host, connected, oauth}` plus `login`, `last4` and `source` when connected, and `oauth` is true only for GitHub when the OAuth App is configured, so Bitbucket always shows `oauth: false`. |
| `GET /web/api/git-hosts/github/connect` | Signed-in member | Starts the GitHub OAuth sign-in. |
| `GET /web/api/git-hosts/github/callback` | None, then signed-in member | GitHub returns here with `code` and `state`. The session cookie is `SameSite=Strict`, so this first visit needs no session: it returns a small no-store page that reloads the same path with `finish=1` from this origin. That second visit needs the session, checks that `state` belongs to it, stores the token and sends you back to settings. |
| `GET /web/api/git-hosts/bitbucket/connect` and `.../bitbucket/callback` | Signed-in member | 404. Bitbucket has no OAuth; paste an API token and your Atlassian email instead. |
| `POST /invites` | Admin | Form field `member`; same workspace only. |

## Good to know

- A missing or wrong token gets 401 `unauthorized` with `WWW-Authenticate: Bearer`.
- Errors map as: not found 404, bad transition 409, handle taken 409, rejected 400, forbidden 403.
- Unknown HTTP methods get 501 `not implemented`.

## Next

- Sign in and get a token in [Login](/superlite-cloud/use/login/).
- Watch events live in [Live events](/superlite-cloud/run/live-events/).
