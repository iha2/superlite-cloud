# Done means done

**Full suite:** no

## Goal

For everyone who starts superlite-cloud runs. A run is done only when the build is really finished, its PR is open, and adversary has run on that PR, all without anyone asking.

## What changes

### What you see

| You see | API `status` | API `phase` (new field) | Meaning |
|---|---|---|---|
| building | `running` | `building` | The agent works, or waits for its own background work |
| complete | `running` | `complete` | PR open, adversary working |
| done | `done` | `done` | Adversary finished its pass |
| done, needs you | `done` | `done`, with `needs_you: 2` | Same, with questions left for you on the PR |
| failed | `failed` | `null` | With the reason in `error`; work kept, a nudge reopens it |

The six `status` values stay as they are. While a run is complete, `doing` says "PR open, adversary working", so today's runs TUI already shows it.

```mermaid
flowchart LR
  S[submit] --> K{"baseline check"}
  K -- "problems listed" --> X[refused]
  K -- ok --> Q[queued]
  Q -- "checked again" --> B[building]
  B --> P{"proof of review and tests?"}
  P -- yes --> PR[PR opens]
  P -- "no, after 2 reminders" --> D["draft PR, run reopened once"]
  D --> B
  D -- "still no proof" --> F[failed]
  PR -- "push or PR refused" --> F
  PR --> C["complete: adversary working"]
  C --> N[done]
  N -- "new comment or failed check" --> C
```

### 0. Baseline check: nothing starts that cannot be pushed

One check of the basics, run at submit and again right before each start (first start, answer, nudge), before the agent spends anything:

| Checked | Example of what the user is told |
|---|---|
| Git host is GitHub or Bitbucket Cloud | "gitlab.com is not supported: no PR can be opened there" |
| Starter has a git credential that still works | "No GitHub token for ada. Add one in Settings, Git hosts" |
| That credential can push to this repo | "Your GitHub token can read acme/web but not push. It needs Contents: write" |
| It can open a PR | "Your token cannot open pull requests. It needs Pull requests: write" |
| Repo and base branch exist, repo is not archived | "Branch develop does not exist in acme/web" |
| Starter has an email | "Add your email in Settings: commits need it" |
| Agent key, and an Anthropic key for adversary | "This workspace has no Anthropic key: adversary needs one" |

- **All problems at once:** the user gets the full list, each with what is wrong and how to fix it, not one per try.
- **At submit:** the run is refused and not created. The web form shows the list while the repo is being chosen, and Start stays off until it is clear. The API and MCP return the same list, also as plain text in `error`, so today's clients show it.
- **At start:** the run is failed before the agent starts, with the same list in `error` and in its feed. A nudge after the fix starts it.
- **Git host cannot be reached:** the run does not start. At submit the user is told to try again. At start it is retried for 10 minutes, then failed with that reason.
- **Cannot be told without writing:** if a host does not reveal the PR permission, the user is warned that it is unconfirmed. Push itself is always confirmed.

**Starting branch.** It is `develop` in some repos, not `main`:

- Each repo has a starting branch you set once. The web form fills it in, and API, MCP and `superlite send` runs use it when they name no branch. Not set: the host's default branch.
- The real name is stored at submit (`develop`, never `HEAD`). The start, the PR and adversary all use it.
- A branch that is not on the host refuses the run. It never falls back to `main`.

### 1. The build is really finished

- The end of a turn no longer ends the run while the agent's own background work (Bash, Monitor, subagents) is running. When that work ends, the agent gets its closing turn, and that turn's text is the result.
- After 15 minutes of only waiting, the agent is told what is still running and asked to stop anything that never exits. After 2 hours in total it gets one last turn and the work is stopped. Both are settings. Waiting does not count as "no output for 60 min".
- A turn that ends on a plan or a question still pauses at once.
- After the result, teardown gets 60 seconds, then the sandbox is killed. The result stands.

### 2. An honest finish

The server checks superlite's own records before it opens the PR. The agent's words do not count.

- **Tests:** the newest `run_tests` record is green, covers the full suite or the affected tests, and is newer than the last code change.
- **Review:** a reviewer's stop record with a verdict exists for this attempt: the final reviewer, or the package reviewer for a small run. If it asked for changes, green tests must come after it.
- **Exempt:** a change to documents only. A repo where `run_tests` finds no test command needs the review only, and the run says "no tests found".
- **Proof missing:** the agent is told exactly what is missing, up to two times. Then a draft PR opens naming what is missing, and the run is reopened once, by itself, in a fresh session. Proof found: the draft becomes a normal PR. Still missing: failed, with the draft PR kept.

### 3. No PR, not done

- A refused push or PR makes the run failed, with the host's reason in `error`. The branch or bundle and the checkout are kept, and the fetch command is still shown.
- A run that changed nothing is done without a PR and says "changed nothing". Adversary does not run.
- Saving a token checks push access against the workspace's repos on that host, without writing anything. Read-only on all of them: refused. On some: saved, with those repos named. No repos yet: saved as "not checked yet".

### 4. Adversary

- It starts by itself in the same slot after the PR opens, as a fresh Claude session. Its contract is the run's approved plan, or the request and later instructions when there is no plan.
- It makes one full pass: audit, comments, fixes with tests, push, replies. It never merges and does not stay to watch.
- The run is done when the server reads from adversary's checklist that every criterion was checked at the PR's newest commit and no comment is left unhandled. Items it is not sure about are counted in `needs_you`. Slow CI or a missing human approval does not hold the run.
- Adversary crashes or leaves no checklist: one retry, then failed. The PR stays open.
- **After done:** the server looks at each open PR every 5 minutes, with no agent and no slot. A new comment, review or failed check puts the run back in the queue as complete, for one more pass. It stops at merge, close, or 14 days.
- **Limits on waking:** only people with write access to the repo and known AI reviewers can wake it, never a stranger on a public repo. Adversary's own replies do not wake it. At most 10 wake-ups per run, then it says so.

## Acceptance checks

- A run whose agent says "the suite is still running in the background" stays building until the suite ends, and its result is the closing message.
- A run that leaves a dev server running still ends, and the feed says the server was stopped.
- An agent that skips the final review is told so; if it never does it, a draft PR names the gap, the run reopens once, then fails.
- A run whose suite stopped at a failure never becomes done.
- A run whose PR is refused with 403 is failed with that reason; after a new token, a nudge finishes it.
- Submitting with a read-only token and no Anthropic key is refused with both problems listed, each with its fix, on the web page, the API and MCP.
- A GitLab repo is refused. So is any run while the git host cannot be reached.
- With `develop` set for a repo, a run that names no branch starts from `develop` and its PR goes into `develop`. A branch named on the run wins. If `develop` is not on the host, the run is refused.
- A token revoked while a run is queued or waiting: the agent never starts, and the run says why.
- Saving a read-only token is refused.
- A normal run shows building, complete, then done, with nobody typing anything.
- A comment on the PR of a done run wakes adversary, which answers it; a stranger's comment does not.
- While the server only watches a PR, the slot is free for another run.

## Code map

- **Stood up as:** server and worker from `compose.yaml`; the worker runs `slcloud worker` (`supervisor.py`), one pool thread per slot, sandboxes from `Dockerfile.worker` (claude 2.1.325, superlite 4.6.1, loaded for Claude only).
- **Turn end:** `drivers/claude.py` `_track` and `_line_events`; `drivers/base.py`; the read loop, teardown and `_Watchdog` in `worker.py`. Checked live on claude 2.1.358: background Bash, Monitor and subagents all send `task_started` with `is_backgrounded: true`, then `task_notification`, then a new turn; `background_tasks_changed` lists what still runs. The worker's pinned version must be checked too.
- **Finish:** `worker.py` `_run_task_inner`, `_hand_off`, `_end`; `gitops.safe_hand_back`; `pullrequest.py`.
- **Proof records:** `.superlite/tests/summary.json`, `.superlite/metrics.jsonl`, `.superlite/runs/<id>/`. They carry no commit, so "newer" is judged by file times.
- **Credentials:** `hostapi.validate`, `githosts.py`, `githost_routes.py`, `webapi/githosts.py`; submits in `api.py`, `webapi/runs.py`, `mcp_server.py`. Push access can be asked with git's own `info/refs?service=git-receive-pack`, which writes nothing.
- **Status readers:** `engine.py`, `runviews.py`, `stream.py`, `webhooks.py`, `metrics.py`, `recovery.py`; web `types.ts`, `sse.ts`, `RunsTable.tsx`, `RunView.tsx`, `RunFeed.tsx`. The live web feed drops `pr` events today; that is fixed here.
- **Must not change:** the six statuses and which are terminal, existing API fields, `reopen`, `respond` and nudge behaviour, one writer per attempt (`_OWNED`), the plan and question pauses.
- **Conventions:** Python 3.12, pytest, SQLite with additive migrations in `migrate.py`; the web app is Next.js with vitest and the repo's own components.
- **Tests that pin the old behaviour and will change:** no-credential and refused-PR runs ending done (`test_worker_githosts.py`, `test_githost_e2e.py`, `test_githost_bitbucket_e2e.py`, `test_pullrequest.py`), token saving on `/user` alone (`test_hostapi.py`), submits without a credential (`test_submission_repo_allowlist.py`).

## Decisions

- Decided (you): "complete" once the PR is open, "done" once adversary has finished its pass; later comments reopen it.
- Decided (you): no proof gives a draft PR and a reopen. Assumption: the reopen is automatic, and happens once.
- Decided (you): unsure items mean done, marked "needs you". Other git hosts are refused at submit.
- Decided (you): a baseline check blocks any run the cloud cannot push for, and tells the user everything that is missing.
- Decided (you): the starting branch can be `develop`; it is a setting per repo, fixed at submit.
- Assumption: where drafts are not available, a normal PR titled "Not finished:" opens instead.
- Ruling: adversary always runs in Claude, because superlite is loaded only there. A Codex, Gemini or Cursor run needs an Anthropic key in the workspace, else submit is refused. Their proof is the tests only, because they have no superlite reviewer.
- Ruling: runs already done before the upgrade are not watched. Runs in flight follow the new rules.
- Ruling: `SLCLOUD_ADVERSARY=off` turns adversary off for a whole install; runs are then done when the PR opens.
- Prototype decides: wording of the messages, and whether a missing PR permission can be found without writing to the host.

## Prototype scope

Level L1. A terminal demo, `demo.py <scenario>`, prints a run's timeline as clients would see it. It uses the real driver, engine and store. Stubbed: the agent (recorded Claude streams), the git host (a local fake) and the containers. Scenarios: background suite, dev server, skipped review, red suite, refused PR, several baseline problems at once, git host down, normal run, needs you, later comment, stranger's comment. It touches no container and nothing in `~/.slcloud`.

## Integration outline

1. Driver: count all background work, the wait and its limits.
2. Proof check, as a module that reads superlite's records.
3. Git hosts and the baseline check: push and PR rights, repo and branch, draft PRs, reading comments and checks.
4. Data: new columns for phase, adversary result and PR watch.
5. Worker: reminders, draft and reopen, failed hand-off, adversary pass, crash recovery in each phase.
6. Upkeep: the PR watch and wake-ups.
7. Baseline check at every submit and every start; token check on save.
8. API and web: baseline problems in the start form, phase, needs-you count, PR link, live `pr` events.
9. Docs, then end-to-end tests against the fake host.

## For the superlite repo (listed, not changed here)

- `runs_render.py`, `run_detail.py`: labels, colours and header counts for complete and needs you.
- `runs_model.py`: keep `phase`, and treat a phase change as a change.
- `runs_app.py`: a status event with the same status but a new phase is dropped today, so the label would lag until a reload.
- `cloud_status.py`, `event_render.py`: print the phase.
- `superlite send`: pass the branch you are on. Today it sends none unless you give `--base`.
- Adversary: a "one pass, no watch" flag. Until then the server's prompt asks for it.
- Final review: record the reviewer's verdict in its stop record. Today that field is often the task description, so the cloud can prove a review ran, and reads "changes requested" only when it is written there.
