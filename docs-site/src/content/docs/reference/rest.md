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
| `POST /api/tasks` | Bearer | Body `repo`, `prompt`; optional `agent`, `base`, `name`. You are the owner. |
| `GET /api/tasks` | Bearer | Your runs. `?all=1` lists the workspace and needs admin. |
| `GET /api/tasks/{ref}` | Owner or admin | One run. |
| `GET /api/tasks/{ref}/events` | Owner or admin | Events as JSON. |
| `GET /api/tasks/{ref}/bundle` | Owner or admin | The bundle file; 404 if none. |
| `POST /api/tasks/{ref}/respond` | Owner or admin | Body `answer`. |
| `POST /api/tasks/{ref}/cancel` | Owner or admin | Cancels the run. |
| `GET /api/me` | Bearer | Who the token belongs to. |
| `GET /api/status` | Bearer | Returns `{notices, runs}`; does not mark notices seen. |
| `POST /api/runs/{ref}/give` | Owner or admin | Body `email`. |
| `GET /api/runs/{ref}/attach` | Owner or admin | Returns `{run, id, status}`. |
| `GET /api/runs` | Bearer | Every run you may see: yours, shared with you, and your team's, newest `updated` first. Each row has `ref`, `name`, `status`, `waiting_on`, `owner_handle`, `created`, `updated`, `repo`, `access`, `url`. A run not shared with you shows the summary only. Header `X-Last-Event-Id` is the id to pass to `/api/events`. |
| `GET /api/events` | Bearer | Server-sent status changes for every run in your workspace. `?after=N` or `Last-Event-ID` resumes; with neither it starts now. Closes when the member is locked. |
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
| `GET /api/connect` | Bearer | `?agent=claude` returns `{command}`. |

## Web pages

These use a cookie session, not a Bearer token. A POST is refused unless its `Origin` matches `SLCLOUD_URL`.

| Route | Who | Notes |
|---|---|---|
| `GET /signin`, `POST /signin` | Anyone | Handle and password; success goes to `/tokens`. |
| `GET /register`, `POST /register` | Invite holder | `?code=`; password of 12 or more characters. |
| `POST /signout` | Anyone | Ends the session. |
| `GET /setup` | Signed-in member | Redirects to `/signin` otherwise. |
| `GET /tokens`, `POST /tokens` | Signed-in member | List and create your tokens; shown once. |
| `POST /tokens/{token_id}/revoke` | Member, or admin in the workspace | Revokes a token. |
| `GET /members` | Admin | Lists members. |
| `POST /members/{member_id}/lock` | Admin | Same workspace only; runs stay. |
| `POST /invites` | Admin | Form field `member`; same workspace only. |

## Good to know

- A missing or wrong token gets 401 `unauthorized` with `WWW-Authenticate: Bearer`.
- Errors map as: not found 404, bad transition 409, handle taken 409, rejected 400, forbidden 403.
- Unknown HTTP methods get 501 `not implemented`.

## Next

- Sign in and get a token in [Login](/superlite-cloud/use/login/).
- Watch events live in [Live events](/superlite-cloud/run/live-events/).
