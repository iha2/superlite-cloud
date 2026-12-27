---
title: MCP tools
description: The ten tools the server offers to your agent at /mcp.
sidebar:
  order: 2
---

:::tip[TL;DR]
The server offers ten tools at `/mcp` over streamable HTTP. Every call needs your Bearer token. A failure comes back as `{"error": ...}`.
:::

```mermaid
flowchart LR
  A["Your agent"] -->|"Bearer token"| M["/mcp"]
  M --> T["10 tools"]
  T --> R["Your runs"]
```

## Tools

| Tool | Parameters | What it does |
|---|---|---|
| `submit_task` | `repo`, `prompt`, `agent` (default `claude`), `base` (default `HEAD`) | Queues a run. The agent plans first and waits for your approval. Returns `{task_id, status}`; you own it. A run that could not be pushed returns `{"error", "problems"}`. `HEAD` means the repo's starting branch, else its default branch. |
| `get_task` | `task_id` | Returns one run, if you own it or are an admin. |
| `list_tasks` | none | Lists your runs, newest first. |
| `list_runs` | none | Returns the same list and marks your notices as seen. |
| `respond` | `task_id`, `answer` | Answers a waiting run, for example `approve`. |
| `cancel_task` | `task_id` | Cancels a run. |
| `fetch_command` | `task_id` | Returns the git command that fetches the branch of a finished run, or of a failed run whose work was handed back. Otherwise `{"error": "task is not done"}`. |
| `give_run` | `run`, `email` | Hands a run to another member by email. |
| `status` | none | Returns `{"notices": [...]}`, such as runs given to you. |
| `team_lessons` | none | Returns the lessons the team approved. |

## Good to know

- A run reference is a name, `handle/name`, or a task id starting `t_`.
- Only the owner or an admin reaches a run. Anything else is "not found".
- `give_run` needs an unlocked member of the same workspace, or it answers `no such member`.
- For a bundle result, `fetch_command` also returns `bundle_url`.

## Next

- Connect an agent with `slcloud connect` in [slcloud commands](/superlite-cloud/reference/cli/).
- See the same actions over HTTP in [REST routes](/superlite-cloud/reference/rest/).
- Learn who may touch a run in [Ownership](/superlite-cloud/use/ownership/).
