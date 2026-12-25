# Parallel runs: integration build

**Goal:** one worker runs many agents at once, survives restarts, and never lets one run hold up another.
**Architecture:** the worker claims a run only when a slot is free and gives it its own thread. Publishing and upkeep get their own threads. Each worker process holds a lock file, so runs of a dead worker are found and continued.
**Tech stack:** Python 3.12, SQLite, pytest, Docker or rootless Podman.
**Review plan:** docs/plans/2026-12-22-parallel-runs.feature.md
**Spec:** docs/plans/2026-12-22-parallel-runs.feature.md
**Detail:** contracts
**Full suite:** no
**Target-min:** 30

## Global constraints

- FROZEN: `loop_once(deps) -> bool` runs one task inline; signatures of `run_task`, `publish_pending`, `Engine.claim`, `run_worker`; `/api` shapes, statuses, existing event kinds, `safe_hand_back`. Every existing test passes; only `test_argv_shape` and `test_worker_publishes_inventory_while_running_task` may change.
- Port ideas and tests from `.superlite/sandboxes/parallel-runs/parallel-runs/`; never import it or copy its stubs (`stage.py`, `demo.py`, `paths.py`, pid files).
- Never hold a database lock around a container or git call. Secret values never enter argv or labels.
- Texts, exact: STOPPED `the worker was stopped; nudge this run to continue`; CRASHED `the worker crashed 3 times during this run; nudge it to continue`.
- Never touch `~/.slcloud` or any `app-*` or `slcloud-*` container on this machine. Unit tests fake the container CLI.
- Tests first: write the tests named in Review Focus and the `e.g.` lines, see them fail, then implement. Tests wait on conditions with 30 s deadlines, never on fixed sleeps.
- Tests: `.venv/bin/python -m pytest -q -m "not slow"` with this worktree's `src` first on PYTHONPATH.

```mermaid
flowchart LR
  T1[capacity]
  T2[sandbox]
  T3[ownership]
  T4[pool]
  T5[worker stop and session]
  T6[worker upkeep and clone]
  T7[recovery]
  T8[supervisor]
  T9[deploy and docs]
  T10[acceptance]
  T11[engine]
  %% taskgraph
  T5 --> T6
  T1 --> T10
  T2 --> T10
  T3 --> T10
  T4 --> T10
  T6 --> T10
  T7 --> T10
  T8 --> T10
  T11 --> T10
```

## File structure

One module per task; `worker.py` has two tasks that run in order.

### T1 capacity · Complexity 2 · Est. context 26k
**Owns:** src/slcloud/capacity.py, src/slcloud/config.py, tests/test_capacity.py
**Components:** 1
**LOC owned:** 80
**Tests:** fast
**Model:** sonnet
**Produces:** capacity.limit(max_runs: int | None, machine: tuple | None) -> tuple
e.g. limit(2, (4, 4100000000)) -> (2, "SLCLOUD_MAX_RUNS")
e.g. limit(None, (4, 4100000000)) -> (10, "automatic, 4 CPUs and 4.1 GB")
e.g. limit(None, None) -> (10, "automatic, machine size unknown")
**Review Focus:** `test_bad_setting`: "0", "abc", "-1", "2.5" raise ValueError "SLCLOUD_MAX_RUNS must be a whole number >= 1"; `test_big_machine`: 64 CPUs and 256 GB give 32
**Notes:** `Settings.max_runs: int | None = None`, blank means None. Automatic: max(10, min(cpus // 2, memory // 4e9)).

### T2 sandbox · Complexity 5 · Est. context 42k
**Owns:** src/slcloud/sandbox.py, tests/test_sandbox.py, tests/test_sandbox_init.py
**Components:** 1
**LOC owned:** 150
**Tests:** fast
**Model:** sonnet
**Produces:** DockerRunner.machine() -> tuple | None · DockerRunner.labelled() -> list · DockerRunner.remove(name: str) -> bool
e.g. machine() -> (4, 4100000000)
e.g. labelled() -> [("slcloud-ab12", "t_1", "3f2a")]
e.g. remove("slcloud-ab12") -> True
**Review Focus:** `test_argv_shape`: `--init` follows `--rm`; `test_labels_in_argv`: Job.labels {"slcloud.run": "t_1"} gives `--label slcloud.run=t_1`; `test_bad_label_refused`: a value with a newline or "=" raises ValueError; `test_labelled_raises_when_cli_fails`; `test_remove_missing_is_true`: a container already gone counts as removed; `test_init_reaps_orphans` (marked slow, real container): 20 orphans leave 0 zombies and exit code 7 passes through
**Notes:** `Job.labels: dict[str, str]`, default empty. machine tries the Docker then the Podman `info` format with the same docker_bin, 10 s timeout, None on failure. labelled: `ps -a --filter label=slcloud.run`, then `inspect` for the labels, which works in both CLIs. ProcessRunner gets the same three methods over its own live processes (machine gives None). The slow test uses SLCLOUD_DOCKER_BIN, a throwaway container name, and skips when no runtime answers; do not run it, the coordinator does.

### T3 ownership · Complexity 4 · Est. context 26k
**Owns:** src/slcloud/ownership.py, tests/test_ownership.py
**Components:** 1
**LOC owned:** 70
**Tests:** fast
**Model:** sonnet
**Produces:** ownership.hold(data_dir: str) -> str · ownership.alive(data_dir: str, worker: str | None) -> bool
e.g. hold("/data") -> "3f2a"
e.g. alive("/data", "3f2a") -> True
e.g. alive("/data", None) -> False
**Review Focus:** `test_dead_worker_not_alive`: kill -9 a child that holds; `test_forked_child_does_not_keep_lock`; `test_two_probes_agree`: two probes of a dead worker at once both give False
**Notes:** lock files live in `<data>/workers/`; hold deletes those of dead workers.

### T11 engine · Complexity 5 · Est. context 30k
**Owns:** src/slcloud/engine.py, src/slcloud/migrate.py, tests/test_engine_recovery.py
**Components:** 1
**LOC owned:** 120
**Tests:** fast
**Model:** sonnet
**Produces:** Engine.unclaim(task_id: str) -> bool · Engine.recover(task_id: str, worker: str | None, retain_until: str | None) -> str | None
e.g. unclaim("t_1") -> True
e.g. recover("t_1", "3f2a", None) -> "queued"
e.g. recover("t_gone", "3f2a", None) -> None
**Review Focus:** `test_claim_records_worker`; `test_third_crash_fails`: two recovers give queued, the third failed with CRASHED; `test_reopen_and_answer_reset_count`; `test_recover_is_compare_and_set`: a cancelled run or another worker's run gives None and no event; `test_upgrade_adds_columns`: an old database gets `worker` and `recoveries`
**Notes:** `Engine.worker_id: str | None = None` is an attribute; claim writes it. recover queues with reopens+1, recoveries+1 and answer = "the worker crashed during this run; continue where you left off" before any earlier answer (added once), adds a status and a notice event, and notifies after the commit. Neither column is in PUBLIC. A claim whose row fails to load must not strand it.

### T4 pool · Complexity 3 · Est. context 26k
**Owns:** src/slcloud/pool.py, tests/test_pool.py
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Model:** sonnet
**Produces:** pool.Pool(size: int) -> Pool · Pool.wait_free(timeout: float) -> bool · Pool.run(task: object, fn: object) -> None · Pool.drain(timeout: float) -> bool
e.g. wait_free(0.1) -> True
e.g. drain(5) -> True
**Review Focus:** `test_slot_freed_on_error`; `test_slot_freed_when_thread_cannot_start`; `test_same_task_twice_holds_two_slots`; `test_wakes_when_slot_frees`: within 0.2 s
**Notes:** `len(pool)` gives the runs now live. BadTransition is expected after a stop: log nothing.

### T5 worker stop and session · Complexity 6 · Est. context 62k
```mermaid
sequenceDiagram
  Supervisor->>Worker: stop_attempts(deps)
  Worker->>Worker: close the start gate
  Worker->>Store: every live run failed, with session and usage
  Worker->>Sandboxes: then kill them, in parallel
```
**Owns:** src/slcloud/worker.py, tests/test_worker_stop.py
**Components:** 1
**LOC owned:** 150
**Tests:** fast
**Model:** sonnet
**Produces:** worker.stop_attempts(deps: object) -> list
e.g. stop_attempts(deps) -> ["red", "blue"]
**Review Focus:** `test_all_recorded_before_any_kill`; `test_no_agent_starts_after_stop`: a run in its clone starts no sandbox; `test_session_saved_as_soon_as_reported`: the row has it while the agent still runs; `test_stop_keeps_session_usage_and_checkout`; `test_stop_during_hand_back_leaves_done_alone`; `test_cancelled_run_stays_cancelled`
**Notes:** Deps gains `worker_id`, a start gate and a registry of live attempts that run_task fills. Every Job of a run gets labels slcloud.run and slcloud.worker. Record through `_fail` so session, usage and retention go in one write. The early session save is guarded by status running and the reopen generation.

### T6 worker upkeep and clone · Complexity 5 · Est. context 62k
**Owns:** src/slcloud/worker.py, tests/test_worker_upkeep.py, tests/test_worker_githosts.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Produces:** worker.upkeep(deps: object) -> None
e.g. upkeep(deps) -> None
**Review Focus:** `test_busy_cache_is_skipped_then_published`: with one repo's cache locked, publish_pending serves another repo at once and the first on a later pass; `test_half_clone_is_not_reused`: a clone cut short is cloned again on reopen; `test_kept_checkout_on_other_branch_is_reused`: uncommitted work survives; `test_checkout_from_before_upgrade_is_reused`; `test_loop_once_unchanged`
**Notes:** upkeep is the part of loop_once before publishing, moved out; loop_once calls it. A `cloning` file under `<data>/gitstate/<id>/` is written before the clone and removed after `session create`; while it exists the checkout is never reused, session or not. Publishing uses `RepoCache.try_lock`.

### T7 recovery · Complexity 5 · Est. context 36k
**Owns:** src/slcloud/recovery.py, tests/test_recovery.py
**Components:** 1
**LOC owned:** 120
**Tests:** fast
**Model:** sonnet
**Consumes:** DockerRunner.labelled() -> list (T2) · DockerRunner.remove(name: str) -> bool (T2) · ownership.alive(data_dir: str, worker: str | None) -> bool (T3) · Engine.recover(task_id: str, worker: str | None, retain_until: str | None) -> str | None (T11)
**Produces:** recovery.recover(deps: object) -> list · recovery.remove_own(deps: object, timeout: float) -> bool
e.g. recover(deps) -> [("red", "queued")]
e.g. remove_own(deps, 15) -> True
**Review Focus:** `test_sandbox_removed_before_requeue`; `test_not_requeued_while_sandbox_remains`: remove gives False, the row stays running; `test_ended_run_sandbox_swept`: a stop cut short leaves none; `test_live_worker_untouched`; `test_unlabelled_sandbox_from_before_upgrade_removed` (from the `sandboxes` table); `test_runtime_down_raises`; `test_one_bad_run_does_not_stop_others`
**Notes:** first remove every labelled sandbox whose worker is dead, whatever its run's status, then move the running rows of dead workers. remove_own removes this worker's sandboxes in parallel and lists again until none is left.

### T8 supervisor · Complexity 6 · Est. context 48k
**Owns:** src/slcloud/supervisor.py, src/slcloud/app.py, tests/test_supervisor.py, tests/regression/test_worker_inventory.py
**Components:** 1
**LOC owned:** 170
**Tests:** fast
**Model:** sonnet
**Consumes:** capacity.limit(max_runs: int | None, machine: tuple | None) -> tuple (T1) · DockerRunner.machine() -> tuple | None (T2) · ownership.hold(data_dir: str) -> str (T3) · Engine.unclaim(task_id: str) -> bool (T11) · Pool.wait_free(timeout: float) -> bool (T4) · Pool.drain(timeout: float) -> bool (T4) · worker.stop_attempts(deps: object) -> list (T5) · worker.upkeep(deps: object) -> None (T6) · recovery.recover(deps: object) -> list (T7) · recovery.remove_own(deps: object, timeout: float) -> bool (T7)
**Produces:** supervisor.serve(deps: object, poll: float, stop: object) -> None
**Review Focus:** `test_no_claim_before_recovery_succeeds`: recover raises twice, then the first claim; `test_slow_publish_and_upkeep_do_not_block_claims`; `test_claim_error_retries`; `test_claimed_during_stop_is_unclaimed`; `test_sigterm_stops_cleanly`: handlers restored; `test_stop_fits_grace`: with a hung runtime, serve returns within 25 s; `test_thread_failure_fails_the_run`
**Notes:** run_worker keeps the inventory thread and calls serve. stop() is called once per loop pass (test_e2e expects exactly 3). Threads: publish every poll, upkeep every poll with recover once a minute. Log the limit and its reason, each start, each recovered run and the stop. Signal handlers only in the main thread.

### T9 deploy and docs · Complexity 2 · Est. context 34k
**Owns:** compose.yaml, .env.example, README.md, docs-site/src/content/docs/server/configuration.mdx, docs-site/src/content/docs/run/lifecycle.mdx, docs-site/src/content/docs/server/podman.mdx, tests/test_compose_worker.py
**Components:** 1
**LOC owned:** 70
**Tests:** fast
**Model:** sonnet
**Produces:** none
**Review Focus:** `test_stop_grace_period`: the worker service has `stop_grace_period: 30s`
**Notes:** document SLCLOUD_MAX_RUNS and the automatic default, that each run may use 2 CPUs and 4 GB so a small machine should set it lower, the stop and crash table from the feature plan, that all workers share one host, and that `--init` on Podman needs its init helper (`catatonit`) on the host.

### T10 acceptance · Complexity 5 · Est. context 50k
**Owns:** tests/test_parallel_e2e.py
**Components:** 1
**LOC owned:** 170
**Tests:** fast
**Model:** sonnet
**Consumes:** supervisor.serve(deps: object, poll: float, stop: object) -> None (T8)
**Produces:** none
**Review Focus:** the acceptance checks, each with its own data folder: `test_ten_at_once_by_default`: 10 run together, the 11th waits; `test_limit_two_queues_third`; `test_bad_limit_refused`; `test_cancel_and_nudge_hit_one_run`; `test_busy_repo_does_not_block_other`; `test_stop_then_nudge_continues`; `test_crash_continues_twice_then_fails`
**Steps:** 1 write the tests, 2 run them on the real modules, 3 report a wrong module instead of editing it
**Notes:** a real worker process under the process runner, a fake `claude` that ends when its stdin closes, and the local remote helpers of tests/test_e2e.py. The file runs in under 60 s.

## Review Focus

- App type: concurrency and CLI. Categories: state (races, partial writes, crash points), protocol (signals, settings).
- Specific risks: two agents in one checkout, a run claimed twice, a row stuck in `running`, a slot never freed, lost uncommitted work, a container that is not ours removed.

**Probe entry:** call=slcloud.capacity.limit

## Self-review

- Prototype scope: done and approved, only its lessons are used (T10 ports its checks). Goal, What changes, Architecture, How it works, Decisions, Code map and Integration outline: T1 to T11. Acceptance checks 1 to 7: T10; check 8: T2's slow test, run by the coordinator on Podman and on Docker.
- Ruling: sandboxes carry their worker's label and only a dead worker's are removed - this replaces the prototype's per-run lock - two workers on one host stay safe.
- Ruling: a "cloning" marker, not a branch check, decides whether a checkout is reused - an agent may switch branch - none.
- Ruling: a bad SLCLOUD_MAX_RUNS also stops the server, which reads the same settings - same as SLCLOUD_RETAIN_HOURS today - a typo is noticed on both.
- Ruling: usage of a crashed attempt is not counted - only the dead process knew it - that run's cost reads low.
- Ruling: 11 tasks - one per touched module, worker.py split in two that run in order - none.
