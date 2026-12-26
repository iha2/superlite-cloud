# Done means done: integration plan

**Goal:** a run is done only when the build is proven finished, its PR is open and adversary has run on it; nothing starts that cannot be pushed.
**Architecture:** new pure modules (baseline, proof, waiting, adversary, prwatch) plus one PR module; the worker composes them; engine and SQLite carry the phase; API, MCP and web show it.
**Tech stack:** Python 3.12, FastAPI, SQLite, pytest; Next.js, TypeScript, vitest.
**Review plan:** docs/plans/2026-12-24-done-means-done.feature.md
**Detail:** contracts
**Full suite:** no
**Target-min:** 40
**Ignore:** web/node_modules/, web/.next/, *.db

**Global constraints**
- Read the feature plan sections that touch your task first. Port ideas from the prototype in `.superlite/sandboxes/done-means-done/done-means-done/`; never import or copy its fakes.
- FROZEN: the six statuses and which are terminal; every existing API field; `reopen`, `respond`, nudge behaviour; one writer per attempt (`_OWNED`); plan and question pauses. New API fields are additive.
- New gates act only when `settings.require_pr` is true (`getattr(settings, "require_pr", False)`); `load_settings` always sets it true and no env switches it off. Existing tests stay as they are and must pass.
- User-facing text: short, plain, says what is wrong and how to fix it. Never a token in text, logs, events or exceptions (`vault.mask`).
- HTTP goes through the injected `http(method, url, headers, body) -> (status, data)`; it raises `errors.Rejected` when the host is unreachable. No test touches the network.
- Python: `/Users/iheatuwogu/Projects/supers/superlite-cloud/.venv/bin/python -m pytest <files>`. Never touch Docker, `~/.slcloud`, or `git stash`.
- Match the style of the file you edit; type hints; line length up to 120.

```mermaid
flowchart LR
  API[submit: API, MCP, web] --> B[baseline]
  B --> E[(engine, SQLite)]
  E --> W[worker]
  W --> D[driver + waiting]
  W --> P[proof]
  W --> H[pullrequest]
  W --> A[adversary pass]
  U[upkeep] --> X[prwatch] --> E
  E --> V[views, web]
```

**File structure**
- `migrate.py`, `engine.py`, `config.py`: columns, phase, settings. `waiting.py`, `drivers/claude.py`: background limits.
- `proof.py`: superlite's records. `baseline.py`, `repos.py`: checks before a start, starting branch.
- `pullrequest.py`: open, draft, ready, read. `adversary.py`: prompt and checklist. `prwatch.py`: wake-ups.
- `worker.py`: the flow, spec in `.superlite/specs/worker.md`. `api.py`, `mcp_server.py`, `webapi/*`: refusals. `web/*`: labels and form.

```mermaid
flowchart LR
  T1[data and settings]
  T2[background waiting]
  T3[proof]
  T4[baseline check]
  T5[token save]
  T6[pull requests]
  T7[PR watch]
  T8[adversary module]
  T9[worker: finish and PR]
  T10[worker: adversary phase]
  T11[submit surfaces]
  T12[views and streams]
  T13[web: phase]
  T14[web: start form and repos]
  T15[docs]
  T16[end to end]
  %% taskgraph
  T1 --> T7
  T1 --> T9
  T2 --> T9
  T3 --> T9
  T4 --> T5
  T4 --> T9
  T4 --> T11
  T6 --> T9
  T1 --> T12
  T7 --> T10
  T8 --> T10
  T9 --> T10
  T10 --> T15
  T10 --> T16
  T11 --> T16
  T12 --> T16
```

Ruling: sequential - T1/T4/T6, T9, T10, T16 share worker.py or run each other's code - cost: about 12 min of critical path.

## Server core

### T1 data and settings · Complexity 5 · Est. context 45k
**Owns:** src/slcloud/migrate.py, src/slcloud/engine.py, src/slcloud/config.py, src/slcloud/operator.py, tests/test_phase_engine.py, tests/test_engine.py, tests/test_migrate.py
**Components:** 1
**LOC owned:** 190
**Tests:** fast
**Model:** sonnet
**Est. time:** 5 min
**Consumes:** nothing
**Produces:** Engine.set_phase(task_id: str, phase: str, *, attempt: tuple | None = None) -> bool
**Produces:** Engine.save_result(task_id: str, result: dict, *, attempt: tuple | None = None) -> bool
**Produces:** Engine.reopen(task_id: str, member: str, text: str, *, phase: str | None = None, auto: bool = False) -> Task
e.g. reopen("t_1", "server", "comment by ada", phase="complete") -> Task(status="queued", phase="complete")
**Review Focus:** `test_phase_life`: submit null, claim "building", set_phase "complete", done "done"; `test_failed_and_cancelled_have_no_phase`; `test_recover_keeps_complete`: a run recovered in phase complete is claimed in phase complete; `test_reopen_wake_vs_human`: phase="complete" is kept through claim, no phase gives "building"; `test_auto_reopen_counts_once`: auto sets auto_reopens 1 and keeps proof_since, a human reopen sets 0 and NULL; `test_old_done_row_reads_done`
**Notes:** read `.superlite/specs/tasks.md`, section T1, first: it is binding.

### T2 background waiting · Complexity 6 · Est. context 45k
**Owns:** src/slcloud/waiting.py, src/slcloud/drivers/claude.py, src/slcloud/drivers/base.py, tests/test_waiting.py
**Components:** 1
**LOC owned:** 190
**Tests:** fast
**Model:** sonnet
**Est. time:** 5 min
**Consumes:** nothing
**Produces:** BackgroundWait.turn_ended() -> None
**Produces:** BackgroundWait.line() -> None
**Produces:** BackgroundWait.tick() -> None
**Review Focus:** `test_no_background_closes_stdin_at_turn_end`; `test_open_while_background_runs`: stdin stays open, a nudge is written; `test_background_over_without_a_turn_closes_stdin`; `test_reminder_once_names_what_runs`; `test_limit_stops_tasks_then_asks_for_a_last_turn`; `test_waiting_time_adds_up_over_turns`; `test_teardown_grace_kills`; `test_stop_task_failure_still_ends`
**Notes:** read `.superlite/specs/tasks.md`, section T2, first: it is binding.

### T3 proof · Complexity 5 · Est. context 32k
**Owns:** src/slcloud/proof.py, tests/test_proof.py
**Components:** 1
**LOC owned:** 170
**Tests:** fast
**Model:** sonnet
**Est. time:** 4 min
**Consumes:** nothing
**Produces:** proof.missing(run_dir: str, names: list[str], since: float, *, reviews: bool = True) -> list[str]
**Produces:** proof.reminder(gaps: list[str]) -> str
**Produces:** proof.reopen_text(gaps: list[str]) -> str
**Review Focus:** `test_green_and_reviewed`: []; `test_red_suite`; `test_code_changed_after_tests`; `test_docs_only_exempt`; `test_no_test_command_needs_review_only`; `test_review_before_since_does_not_count`; `test_changes_requested_needs_later_tests`; `test_symlink_fifo_and_huge_files_ignored`: a record that is a symlink, a FIFO or over 2 MB is skipped without blocking; `test_archived_run_folder`; `test_bad_json`
**Steps:** 1 failing tests, 2 run: FAIL, 3 implement, 4 run: PASS
**Notes:** port `proof.py` of the prototype. The checkout is written by an untrusted agent: open with O_NOFOLLOW|O_NONBLOCK, regular files only, no path component under .superlite may be a symlink, cap size and count. `names` are the changed paths, relative; never follow one out of run_dir (lstat). reviews=False skips the review. reminder() names each gap and exactly how to close it: `bash /opt/superlite/skills/swarm/scripts/superlite-cli run_tests --affected --base <base>`, then a `superlite:final-reviewer` subagent whose stop is recorded only when `.superlite/orchestrator.json` exists (`superlite-cli orchestrator set ai` when there is none; never change an existing one).

### T4 baseline check · Complexity 7 · Est. context 50k
**Owns:** src/slcloud/baseline.py, src/slcloud/repos.py, src/slcloud/errors.py, tests/test_baseline.py
**Components:** 1
**LOC owned:** 260
**Tests:** fast
**Model:** sonnet
**Est. time:** 6 min
**Consumes:** nothing
**Produces:** baseline.for_submit(store: Store, vault: Vault, ws: str, member: str, repo: str, agent: str, base: str, *, adversary: bool, http: Callable) -> tuple[str, list[Problem]]
e.g. for_submit(store, vault, "w1", "m1", "acme/web", "claude", "HEAD", adversary=True, http=http) -> ("develop", [])
**Produces:** baseline.for_run(store: Store, vault: Vault, task: Task, *, adversary: bool, http: Callable) -> list[Problem]
e.g. for_run(store, vault, task, adversary=True, http=http) -> [Problem("no_email", "You have no email, and commits need one", "Add it in Settings", True)]
**Produces:** baseline.token_access(store: Store, ws: str, cred: RunCred, http: Callable) -> tuple[bool, str]
e.g. token_access(store, "w1", cred, http) -> (False, "This token can read acme/web but not push")
**Produces:** baseline.text(problems: list[Problem]) -> str
**Produces:** repos.set_start_branch(store: Store, workspace: str, url: str, branch: str | None) -> None
**Review Focus:** `test_all_problems_at_once`: read-only token, missing branch, no email, no agent key, no Anthropic key give 5; `test_read_only_403`; `test_token_rejected_401`; `test_host_down_is_unreachable`; `test_other_host_refused`; `test_archived`; `test_branch_order`: named, then the repo's start_branch, then the host default; `test_missing_develop_never_falls_back`; `test_branch_with_slash_and_odd_characters_is_quoted`; `test_fine_grained_token_warns_only`; `test_removed_starter`; `test_token_access_some_and_none`; `test_no_token_in_any_text`
**Notes:** read `.superlite/specs/tasks.md`, section T4, first: it is binding.

### T5 token save · Complexity 4 · Est. context 35k
**Owns:** src/slcloud/githosts.py, src/slcloud/githost_routes.py, src/slcloud/webapi/githosts.py, src/slcloud/app.py, tests/test_token_access.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Est. time:** 4 min
**Consumes:** baseline.token_access(store: Store, ws: str, cred: RunCred, http: Callable) -> tuple[bool, str] (T4)
**Produces:** GitCreds.save(member: str, host: str, token: str, email: str | None = None, source: str = "pat") -> dict
**Review Focus:** `test_read_only_everywhere_refused_and_not_stored`; `test_read_only_on_some_saved_and_named`; `test_no_repos_says_not_checked`; `test_oauth_connect_checks_too`; `test_old_token_kept_when_new_one_is_refused`
**Notes:** read `.superlite/specs/tasks.md`, section T5, first: it is binding.

### T6 pull requests · Complexity 6 · Est. context 45k
**Owns:** src/slcloud/pullrequest.py, tests/test_pullrequest.py, tests/test_pr_host.py
**Components:** 1
**LOC owned:** 260
**Tests:** fast
**Model:** sonnet
**Est. time:** 5.5 min
**Consumes:** nothing
**Produces:** pullrequest.hand_off(cred: RunCred | None, host: str | None, handle: str, repo_url: str, branch: str, base: str, pushed: bool, push_msg: str, http: Callable, worker_pushed: bool = True, *, gaps: list[str] = ()) -> HandOff
**Produces:** pullrequest.read_pr(cred: RunCred, repo_url: str, number: int, since: float, http: Callable) -> dict
**Review Focus:** `test_403_is_failed_with_reason`; `test_draft_and_body_name_the_gaps`; `test_drafts_unavailable_opens_not_finished_title`: GitHub 422 on draft; `test_reused_draft_marked_ready`: GraphQL markPullRequestReadyForReview, Bitbucket PUT draft false; `test_reused_pr_other_base_kept`; `test_read_pr_roles`: OWNER true, MEMBER by collaborator permission, NONE false, unreadable permission false; `test_read_pr_pages`; `test_read_pr_bitbucket_public_repo_only_starter`; `test_failed_checks_and_statuses`
**Steps:** 1 failing tests, 2 run: FAIL, 3 implement, 4 run: PASS
**Notes:** `HandOff(events: list[tuple[str, dict]], failed: str | None, pr: PR | None, draft: bool)`; it iterates as `events` so old callers and fakes work. `failed` carries what to do next ("Fix the token in Settings, Git hosts, then nudge this run"). GitHub error text (`message`, `errors[].message`) is included, masked and capped at 200. read_pr returns `{"state": "open"|"merged"|"closed", "head": sha, "comments": [{"id","url","author","bot","may_wake","body","at": epoch}], "failed_checks": [name]}` with issue comments, review comments and reviews with a body or CHANGES_REQUESTED since `since`; Bitbucket: private repo commenters may wake, on a public one only the credential's own account. Raises PRError or Rejected.

### T7 PR watch · Complexity 5 · Est. context 32k
**Owns:** src/slcloud/prwatch.py, tests/test_prwatch.py
**Components:** 1
**LOC owned:** 170
**Tests:** fast
**Model:** sonnet
**Est. time:** 4 min
**Consumes:** pullrequest.read_pr(cred: RunCred, repo_url: str, number: int, since: float, http: Callable) -> dict (T6) · Engine.reopen(task_id: str, member: str, text: str, *, phase: str | None = None, auto: bool = False) -> Task (T1)
**Produces:** prwatch.sweep(engine: Engine, vault: Vault, http: Callable, now: float, *, limit: int = 20) -> int
**Review Focus:** `test_owner_comment_wakes_in_phase_complete`; `test_stranger_and_own_marked_reply_do_not`; `test_reviewer_trigger_comment_does_not`: a bare "@codex review"; `test_failed_check_wakes_once_per_head`; `test_merged_closed_and_14_days_stop`; `test_ten_wakes_then_says_so`; `test_only_done_runs`: a running or failed run is not woken; `test_two_workers_check_a_pr_once`; `test_unreadable_pr_kept_and_tried_later`; `test_comment_already_on_the_checklist_does_not_wake`
**Notes:** read `.superlite/specs/tasks.md`, section T7, first: it is binding.

### T8 adversary module · Complexity 5 · Est. context 35k
**Owns:** src/slcloud/adversary.py, src/slcloud/sandboxgit.py, tests/test_adversary.py, tests/test_sandboxgit.py
**Components:** 1
**LOC owned:** 190
**Tests:** fast
**Model:** sonnet
**Est. time:** 4.5 min
**Consumes:** nothing
**Produces:** adversary.prompt(task: Task, pr_url: str, plans: list[str], *, again: str = "", why: str = "") -> str
**Produces:** adversary.read(run_dir: str, pr_url: str, head: str) -> Verdict
**Produces:** adversary.restore(run_dir: str, pr_url: str, text: str) -> None
**Review Focus:** `test_all_checked_at_head_ok`; `test_older_head_not_ok`; `test_open_comment_not_ok`; `test_needs_me_counts`: 2 items give needs_you 2 and ok; `test_no_contract_not_ok`; `test_missing_damaged_symlinked_or_huge_list`; `test_pending_checks_do_not_hold`; `test_request_in_prompt_is_fenced`; `test_bitbucket_env`
**Steps:** 1 failing tests, 2 run: FAIL, 3 implement, 4 run: PASS
**Notes:** `Verdict(ok, needs_you, why, synced_at, failed_checks, text)`. File format and stale-criterion rule: `/Users/iheatuwogu/.claude/plugins/cache/superlite-dev/superlite/4.6.1/skills/swarm/scripts/adversary_list.py` (`parse`, `Checklist.state`, `path_for` incl. the `~hash` name); re-implement the reading, do not import it. Same safe file reading as T3. prompt(): say that the user asked for `/superlite:adversary` on this PR; one full pass (skill steps 1 and 2), then stop: no watch, no Monitor, no waiting for other reviewers or CI; never merge; work in this checkout on its current branch, no worktree; contract = the approved plan file(s) when given, else the request and later instructions as `--source -`; finish with every criterion audited at the pushed head. git_env for Bitbucket also sets BITBUCKET_TOKEN and BITBUCKET_EMAIL.

### T9 worker: finish and PR · Complexity 9 · Est. context 78k
**Owns:** src/slcloud/worker.py, tests/test_worker_finish.py, tests/test_worker_background.py
**Components:** 1
**LOC owned:** 330
**Tests:** fast
**Model:** sonnet
**Est. time:** 6 min
**Consumes:** Engine.save_result(task_id: str, result: dict, *, attempt: tuple | None = None) -> bool (T1) · BackgroundWait.tick() -> None (T2) · proof.missing(run_dir: str, names: list[str], since: float, *, reviews: bool = True) -> list[str] (T3) · baseline.for_run(store: Store, vault: Vault, task: Task, *, adversary: bool, http: Callable) -> list[Problem] (T4) · pullrequest.hand_off(cred: RunCred | None, host: str | None, handle: str, repo_url: str, branch: str, base: str, pushed: bool, push_msg: str, http: Callable, worker_pushed: bool = True, *, gaps: list[str] = ()) -> HandOff (T6)
**Produces:** worker._agent_turns(task: Task, deps: Deps, box: dict, *, prompt: str, session: str | None, remember: bool = True) -> Turns
**Review Focus:** `test_blocked_start_never_runs_the_agent`; `test_unreachable_retries_then_fails`; `test_reminded_then_proven`; `test_draft_and_one_reopen_then_failed`; `test_changed_nothing_is_done_without_pr`; `test_nudge_with_no_new_commit_keeps_the_pr`; `test_refused_pr_fails_keeps_fetch_and_a_nudge_finishes`; `test_push_refused_fails`; `test_cancel_and_stop_during_a_reminder`; `test_usage_adds_up_over_processes`; `test_without_require_pr_nothing_changes`
**Notes:** read `.superlite/specs/tasks.md`, section T9, first: it is binding.

### T10 worker: adversary phase · Complexity 8 · Est. context 75k
**Owns:** src/slcloud/worker.py, tests/test_worker_adversary.py, tests/test_worker_upkeep.py
**Components:** 1
**LOC owned:** 260
**Tests:** fast
**Model:** sonnet
**Est. time:** 5.5 min
**Consumes:** worker._agent_turns(task: Task, deps: Deps, box: dict, *, prompt: str, session: str | None, remember: bool = True) -> Turns (T9) · prwatch.sweep(engine: Engine, vault: Vault, http: Callable, now: float, *, limit: int = 20) -> int (T7) · adversary.read(run_dir: str, pr_url: str, head: str) -> Verdict (T8)
**Produces:** worker.upkeep(deps: Deps) -> None
**Review Focus:** `test_complete_then_done`; `test_needs_you_saved`; `test_one_retry_then_failed_pr_kept`; `test_adversary_session_is_not_the_runs_session`; `test_crash_in_complete_resumes_the_pass_only`; `test_wake_after_the_checkout_expired`; `test_someone_pushed_to_the_pr_branch`; `test_adversary_off_done_when_pr_opens`; `test_cancel_during_the_pass`; `test_slot_free_while_watching`; `test_sweep_never_blocks_upkeep`
**Notes:** read `.superlite/specs/tasks.md`, section T10, first: it is binding.

## Surfaces

### T11 submit surfaces · Complexity 5 · Est. context 48k
**Owns:** src/slcloud/api.py, src/slcloud/mcp_server.py, src/slcloud/webapi/runs.py, src/slcloud/webapi/common.py, src/slcloud/webapi/product.py, tests/test_submit_baseline.py
**Components:** 1
**LOC owned:** 180
**Tests:** fast
**Model:** sonnet
**Est. time:** 5 min
**Consumes:** baseline.for_submit(store: Store, vault: Vault, ws: str, member: str, repo: str, agent: str, base: str, *, adversary: bool, http: Callable) -> tuple[str, list[Problem]] (T4)
**Produces:** product.set_start_branch(request: Request, name: str) -> dict
**Review Focus:** `test_api_refused_lists_all_and_creates_no_run`: 400 `{"error": text, "problems": [{"code","what","fix"}]}`; `test_mcp_refused_same_list`; `test_web_check_and_create`; `test_develop_setting_used_and_stored`; `test_named_branch_wins`; `test_start_branch_admin_only_and_clearable`; `test_fetch_command_for_failed_run_with_work`; `test_check_needs_session`
**Notes:** read `.superlite/specs/tasks.md`, section T11, first: it is binding.

### T12 views and streams · Complexity 5 · Est. context 45k
**Owns:** src/slcloud/runviews.py, src/slcloud/runs.py, src/slcloud/stream.py, src/slcloud/webhooks.py, src/slcloud/metrics.py, tests/test_phase_views.py
**Components:** 1
**LOC owned:** 130
**Tests:** fast
**Model:** sonnet
**Est. time:** 4.5 min
**Consumes:** Engine.set_phase(task_id: str, phase: str, *, attempt: tuple | None = None) -> bool (T1)
**Produces:** runs.phase_of(row: dict) -> str | None
e.g. phase_of({"status": "running", "phase": "complete"}) -> "complete"
**Review Focus:** `test_doing_says_pr_open_adversary_working`; `test_summary_and_status_event_carry_phase_and_needs_you`; `test_webhook_complete_event_once`; `test_repeated_running_event_keeps_metrics`: running minutes are not counted twice or lost; `test_delete_run_drops_pr_row`; `test_phase_hidden_from_no_access_like_doing`
**Notes:** read `.superlite/specs/tasks.md`, section T12, first: it is binding.

### T13 web: phase · Complexity 4 · Est. context 45k
**Owns:** web/lib/types.ts, web/lib/sse.ts, web/components/RunsTable.tsx, web/components/RunView.tsx, web/components/RunFeed.tsx, web/components/LiveRunCard.tsx, web/components/Webhooks.tsx, web/tests/phase.test.tsx
**Components:** 1
**LOC owned:** 150
**Tests:** fast
**Model:** sonnet
**Est. time:** 5 min
**Consumes:** nothing
**Produces:** runLabel(run: { status: Status; phase?: string | null; needs_you?: number }) -> string
**Review Focus:** `building, complete, done and done, needs you (2)`; `an old server without phase still shows its status`; `pr events reach the feed live`; `a failed run shows its fetch command and PR link`; `a phase change updates the row without a reload`
**Notes:** read `.superlite/specs/tasks.md`, section T13, first: it is binding.

### T14 web: start form and repos · Complexity 4 · Est. context 42k
**Owns:** web/app/runs/new/page.tsx, web/lib/apiRuns.ts, web/lib/apiWorkspace.ts, web/app/repos/page.tsx, web/app/repos/[...name]/page.tsx, web/components/GitHosts.tsx, web/tests/start-check.test.tsx, web/tests/newrun-repos.test.tsx
**Components:** 1
**LOC owned:** 170
**Tests:** fast
**Model:** sonnet
**Est. time:** 5 min
**Consumes:** nothing
**Produces:** runsApi.check(input: { repo: string; agent: string; base: string }) -> Promise<RunCheck>
**Review Focus:** `lists every problem with its fix and keeps Start off`; `a warning alone leaves Start on`; `fills in the repo's starting branch, else the default`; `a slow older check never overwrites a newer one`; `a failed check keeps Start off and can be retried`; `an admin sets and clears the starting branch`
**Notes:** read `.superlite/specs/tasks.md`, section T14, first: it is binding.

### T15 docs · Complexity 2 · Est. context 32k
**Owns:** docs-site/src/content/docs/run/lifecycle.mdx, docs-site/src/content/docs/run/sandbox-and-keys.mdx, docs-site/src/content/docs/run/live-events.mdx
**Components:** 1
**LOC owned:** 120
**Tests:** fast
**Model:** sonnet
**Est. time:** 3 min
**Consumes:** nothing
**Produces:** nothing
**Review Focus:** `tests/test_docs.py` and `tests/test_docs_githost.py` pass
**Notes:** read `.superlite/specs/tasks.md`, section T15, first: it is binding.

### T16 end to end · Complexity 6 · Est. context 60k
**Owns:** tests/test_done_means_done_e2e.py
**Components:** 1
**LOC owned:** 180
**Tests:** slow
**Model:** sonnet
**Est. time:** 6 min
**Consumes:** worker.upkeep(deps: Deps) -> None (T10) · runs.phase_of(row: dict) -> str | None (T12)
**Produces:** nothing
**Review Focus:** one test per acceptance check of the feature plan, by its words, through the real API app, engine, worker, git and a fake claude and fake host, with `require_pr=True`; `test_load_settings_turns_the_gates_on` and the supervisor's Deps get those settings
**Notes:** read `.superlite/specs/tasks.md`, section T16, first: it is binding.

**Probe entry:** call=slcloud.proof.missing · call=slcloud.adversary.read

## Review Focus
- HTTP service and worker: protocol, encoding, state, security. App risks: a checkout written by an untrusted agent is read on the host (symlink, FIFO, huge file); PR text from strangers; tokens in messages; two attempts of one run writing at once; a crash between two writes; a wake loop that spends money.

## Self-review
Acceptance checks map to T2 (1, 2), T3/T9 (3, 4), T6/T9 (5), T4/T11/T14 (6-8, develop), T5 (token), T10/T12/T13 (phases, comments, slot), T16 (all).
