# Feature: several runs at the same time

**Full suite at finish:** no, affected tests only

## Goal

For everyone who sends runs to a superlite-cloud server: one run never holds up another. A queued run starts as soon as a slot is free, and a worker restart no longer strands the runs that were live.

## What changes

**Running in parallel.** One worker process runs many agents at once, each in its own sandbox.
- New setting `SLCLOUD_MAX_RUNS`. A whole number >= 1 is used exactly as given.
- Unset, the limit is automatic: `max(10, min(CPUs / 2, memory / 4 GB))`, read from the container runtime when the worker starts. So it is always at least 10, and higher on bigger machines.
- The worker logs the limit and where it came from.
- A run waiting for plan approval or an answer holds no slot, as today.

**Nothing else blocks the queue.** Publishing plans, cleanup and sandbox sweeps move off the claiming loop. Today a slow `git fetch` in one run can hold the repo cache lock for up to 10 minutes, and publishing or cleanup waiting on that lock would stop new runs from starting.

**When the worker stops.**

| How it stopped | What happens to its live runs |
|---|---|
| You stopped it (`compose stop`, `down`, `restart`, redeploy, Ctrl-C) | Agents are stopped. Each run becomes `failed` with "the worker was stopped; nudge this run to continue". The checkout is kept, and a nudge reopens it. |
| Crash, kill -9, out of memory | On the next start the worker removes the leftover sandbox, puts the run back in the queue and continues it in the kept checkout. The feed gets a notice. |
| The same run is interrupted by a crash a 3rd time | `failed`, with the reason. A nudge resets the count. |

**Zombie processes.** Sandboxes start with `--init`, so orphaned processes are reaped and a run no longer hits "Cannot fork" at 512 pids.

## Architecture

Today the worker is one loop that runs one agent. It becomes one process with these parts; the server, the store and the repo cache stay as they are.

```mermaid
flowchart TD
  S[Server: saves runs in SQLite] --> L[Claim loop: takes a run when a slot is free]
  L --> P[Slot pool: one thread per run]
  P --> R1[Run 1]
  P --> R2[Run 2]
  P --> RN[Run N]
  R1 --> B1[Sandbox 1]
  R2 --> B2[Sandbox 2]
  RN --> BN[Sandbox N]
```

| Part of the worker | New? | Job | Shares |
|---|---|---|---|
| Claim loop | changed | Takes the oldest queued run, only when a slot is free | SQLite store |
| Slot pool | new | Runs each agent on its own thread, up to the limit | nothing |
| Housekeeping thread | new | Publishes plans, cleans up, sweeps dead sandboxes | SQLite store, repo cache |
| Crash recovery | new | At start and every minute, finds runs whose worker died | SQLite store, sandboxes |
| Stop handler | new | On a normal stop, ends live runs cleanly | slot pool |

Each run has its own sandbox (started with `--init`), checkout, agent home and credential dir. Runs on the same repo share one repo cache and take turns on its lock.

## How it works

**A run gets a slot.** Example with a limit of 2. Run C waits only until A or B ends.

```mermaid
sequenceDiagram
  participant Q as Queue
  participant L as Claim loop
  participant P as Slot pool
  participant X as Sandboxes
  Q->>L: run A, run B
  L->>P: start A and B
  P->>X: one sandbox each
  Q->>L: run C
  Note over L,P: no slot free, C stays queued
  X-->>P: A ends or waits for approval
  P-->>L: slot free
  L->>P: start C
  P->>X: sandbox for C
```

**You stop the worker.**

```mermaid
flowchart TD
  A[Stop signal] --> B[Stop claiming]
  B --> C[Stop the agents and remove their sandboxes]
  C --> D[Mark the runs failed, keep their checkouts]
  D --> E[Your nudge reopens a run]
```

**The worker crashes.**

```mermaid
flowchart TD
  A[Worker dies, its lock file is released] --> B[Worker starts again]
  B --> C[Finds running rows with no live worker]
  C --> D[Removes their leftover sandboxes]
  D --> E{Continued twice already?}
  E -->|no| F[Queued again, continues in its checkout]
  E -->|yes| G[Failed, your nudge reopens it]
```

**Why there is a limit of two automatic continues.** A run can itself be what crashes the worker, for example by using up all the memory. Continuing it without a limit would crash the worker again and again, and take the other live runs down each time. So each run is continued automatically at most twice. At the third crash it is marked failed and waits for your nudge, which resets its count.

Known weak spot: the worker cannot tell which run caused a crash, so a crash counts against every run that was live. A run that did nothing wrong can also reach the limit; a nudge continues it.

## Acceptance checks

1. Send 3 runs together. All 3 show `running` at once, and a short one finishes while a long one is still working.
2. With `SLCLOUD_MAX_RUNS=2`, send 3 runs. Two run, one stays `queued`, and it starts within about 2 seconds of a slot freeing.
3. With the setting empty, the worker log shows a limit of at least 10. With `SLCLOUD_MAX_RUNS=0` or `abc`, the worker refuses to start and names the setting.
4. With 3 runs live, cancel one and nudge another. Only the cancelled one stops, and only the nudged one gets the nudge.
5. While one run holds a repo's cache lock, a queued run on another repo still starts.
6. Stop the worker normally with 2 runs live. Both become `failed` with the "nudge this run to continue" message, no sandbox is left, and a nudge continues each one.
7. `kill -9` the worker with 2 runs live, then start it. Both continue by themselves with their earlier file changes still there. After the 3rd crash a run fails instead of looping.
8. In a sandbox, 20 orphaned processes leave 0 zombies.

## Code map

**Stand-up.** `slcloud worker` -> `cli.py:462` -> `app.run_worker` (`app.py:235`) -> `worker.loop_once` -> `Engine.claim` -> `worker.run_task`. The live stack is rootless Podman; this feature does not touch it.

**Touched.**

| Area | Files | Change |
|---|---|---|
| Limit | `config.py`, `sandbox.py` | the setting; read CPUs and memory from `docker info` |
| Slots | **new** `pool.py`, `app.py` `run_worker` | claim only with a free slot; one thread per run; wake when a slot frees |
| Housekeeping | `worker.py` `loop_once`, `publish_pending` | own thread; publishing skips a busy cache (`RepoCache.try_lock`) and retries |
| Ownership | `migrate.py` `COLUMNS`, `engine.py` `claim` | new `tasks.worker` and `tasks.recoveries` |
| Restart | **new** `recovery.py`, `engine.py`, `worker.py` | find runs whose worker is gone; requeue or fail |
| Stop | `app.py`, `worker.py` | SIGTERM and SIGINT handling |
| Sandbox | `sandbox.py` `argv` | `--init`, plus a run label so leftovers can be found |
| Deploy, docs | `compose.yaml`, `.env.example`, `README.md`, docs site `configuration.mdx`, `lifecycle.mdx`, `podman.mdx` | the setting, `stop_grace_period: 30s`, restart behaviour |

**Shared state, checked.**

| Item | Result |
|---|---|
| SQLite store | One connection behind a re-entrant lock; transactions are short. Safe. |
| Claim | Compare-and-set. Safe with many slots and many workers. |
| Repo cache | Thread lock plus file lock. Safe, but runs on the *same* repo take turns for clone and hand-back (usually seconds). |
| Lock order | Always cache, then store. No deadlock found. |
| Credential dirs | One per attempt, held by a file lock. Safe. |
| Preview ports, sandbox names | Each sandbox has its own address; names are random. Safe. |
| Agent home, checkout | One per run. Safe. |
| Dead-sandbox sweep | Skips live and young rows. Safe. |
| Cancel, nudges | Threads per run, keyed by run id. Safe. |
| Restart | **Gap:** nothing recovers `running` rows, and SIGTERM is not handled. Fixed here. |

**Frozen.** `loop_once(deps) -> bool` runs one task inline (13 test files use it); `run_task`, `publish_pending`, `Engine.claim()` with no arguments, `/api` shapes, statuses, existing event kinds, `safe_hand_back`. Secret values stay out of argv.

**Conventions.** Flat `tests/test_<module>.py`; `python -m pytest -q -m "not slow"`; container tests are marked `slow`; new columns go in `migrate.py`. `test_argv_shape` pins the exact sandbox arguments, so it changes with `--init`.

## Decisions

- Decided: the default is at least 10 and grows with the machine; an explicit setting always wins, also below 10.
- Decided: a stop by you fails the runs and a nudge reopens them; a crash continues them automatically.
- Ruling: at most 2 automatic continues per run, reset by a nudge (reason and weak spot under "How it works").
- Ruling: a run belongs to a worker through a lock file the worker process holds, so a crash is detected with no timeout. This needs all workers on one host, as credential dirs already do.
- Ruling: threads in one worker, not more worker containers, because one setting then controls the limit.
- Ruling: a continued run resumes the agent's own session when its id was saved, else a fresh session starts from the run's brief.
- Assumption: runs already `running` when you upgrade count as crashed, so they continue.

## Prototype scope

Level L1, in the sandbox folder. Keep the real engine, store, repo cache and worker code. Stub the agent (a script that works for a set time) and use the process runner and a local git remote, with no containers. One demo command queues runs, prints a live status table, and can stop or `kill -9` the worker. It covers checks 1 to 7. Check 8 is already shown on rootless Podman: 20 orphans left 20 zombies without `--init` and 0 with it, and exit codes still pass through.

## Integration outline

1. Setting and automatic limit. 2. `--init` and the run label. 3. Columns and claim ownership. 4. Slot pool and `run_worker`. 5. Housekeeping thread and non-blocking publish. 6. Crash recovery. 7. Stop handling. 8. Compose and docs. 9. End-to-end test, plus a slow container test for `--init` run on Podman and Docker.
