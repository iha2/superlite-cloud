---
title: slcloud commands
description: Every slcloud command, its arguments and what it prints.
sidebar:
  order: 1
---

:::tip[TL;DR]
`slcloud` runs on the server for admin work and on your machine for keys, connect and sync. Client commands need `SLCLOUD_URL` and `SLCLOUD_TOKEN`. Any other input prints usage and exits 2.
:::

```text
slcloud init [name] --member H
slcloud operator bootstrap <handle>
slcloud token create <ws> <role> --member H [--email E]
slcloud member list | rename | email | role
slcloud invite H [--email E]
slcloud backup FILE | restore FILE
slcloud key set <provider>
slcloud connect <agent>
slcloud sync
slcloud serve | worker
```

## Commands

| Command | What it does |
|---|---|
| `slcloud init [name] [--member <handle>]` | Creates a workspace (default name `team`) and its admin member, then prints `token:` and `invite:`. Without `--member` the handle is `<name>-admin`. |
| `slcloud operator bootstrap <handle>` | Locally promotes an active, enrolled admin when no operator exists; invalidates their outstanding invites. |
| `slcloud token create <workspace> <role> --member <handle> [--email <email>]` | Prints a new token. The role is `admin` or `member`; the workspace is its id or name. A new handle needs `--email`. |
| `slcloud member list [--workspace W]` | Prints `handle  email  role` for each member. |
| `slcloud member rename <handle> <new>` | Renames a member. |
| `slcloud member email <handle> <email>` | Sets a member's email. |
| `slcloud member role <handle> <role>` | Changes a member's role. |
| `slcloud invite <handle> [--email E] [--workspace W]` | Prints `invite: <code>`, setting the email first if given. An invite lasts 7 days. |
| `slcloud key set <provider>` | Reads the key from stdin and stores it on the server. Prints `<provider> key ending <last4> stored; works: True`. |
| `slcloud connect <agent>` | Prints the MCP connect command for `claude`, `codex`, `gemini` or `cursor`. |
| `slcloud sync` | Sends new learning rows to the server. Prints `synced N rows` or `nothing to sync`. |
| `slcloud backup FILE` | Writes a copy of the database and prints `backup written`. |
| `slcloud restore FILE` | Puts a copy back and prints `restored`; exits 2 with `refused: ...` when it cannot. |
| `slcloud serve` | Runs the server on `0.0.0.0:8787`. |
| `slcloud worker` | Runs the task worker loop; it polls every 2 seconds when idle. |

## Good to know

- `member` commands take `--workspace` when more than one workspace exists.
- `key set` accepts the providers `anthropic`, `openai`, `gemini` and `cursor`. A key the provider rejects is not stored.
- `sync` keeps a per-server offset in `~/.config/slcloud/sync.json`, so a row is sent once.
- `key set`, `connect` and `sync` fail with `set SLCLOUD_URL and SLCLOUD_TOKEN` when either is empty.
- Errors print the exception type only, never a secret.
- `serve` and `worker` take no further arguments.

## Next

- Run the server commands in [Server commands](/superlite-cloud/server/commands/).
- Back up and restore in [Back up and restore](/superlite-cloud/server/backup/).
- See every setting in [Configuration](/superlite-cloud/server/configuration/).
