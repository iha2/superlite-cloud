# Integration plan 2: the product backend

**Goal:** the backend behind the prototype's product screens: repos, model keys and factory tokens, webhooks, lessons, the operator role, run credit in git, run metrics with cost, and analytics. All of it is served under `/web/api`, plus `/api/analytics` for bearer clients.
**Review plan:** docs/plans/2026-12-11-runs-dashboard-int.review.md
**Spec:** docs/plans/2026-12-10-runs-dashboard-react.feature.md
**Architecture:** FastAPI modules in `src/slcloud/`, one per concern, over the SQLite store migrated by plan 1 (`migrate.py`: repos, factory_tokens, model_prices, operators, run_metrics, audit, tasks.started_by, workspaces.deleted_at/purge_at). Routes live in two new webapi modules that `make_router` mounts.
**Tech stack:** Python 3.12, FastAPI 0.163, SQLite, cryptography (Fernet vault), pytest.
**Detail:** contracts
**Full suite:** no
**Target-min:** 11
**Ignore:** web/, .next/, node_modules/, docs/plans/, Dockerfile.web, compose.yaml, .dockerignore, .github/, test_api.py, test_mcp.py, test_stream.py, test_webauth.py, test_tokens_page.py, test_setup.py, accounts.py, app.py, config.py, engine.py, files_api.py, mcp_server.py, members.py, runs.py, setup.py, store.py, stream.py, webauth.py, tokens_page.py, migrate.py, runviews.py, webproxy.py, common.py, account.py, src/slcloud/webapi/runs.py, test_final_front.py, test_packaging.py, test_ci_workflow.py, test_migrate.py, test_run_shares.py, test_run_levels.py, test_runviews.py, test_stream_web.py, test_webapi_account.py, test_webapi_runs.py, test_webproxy.py, Dockerfile.web, README.md

## Global constraints

- **Contract:** the shipped clients `web/lib/apiWorkspace.ts`, `apiOperator.ts`, `apiFactory.ts`, `apiAnalytics.ts`, `apiRuns.ts` and `types.ts`. Match their paths, methods and JSON shapes exactly.
- **Tests:** `PYTHONPATH=src /Users/iheatuwogu/Projects/supers/superlite-cloud/.venv/bin/python -m pytest -q <files>`. Build apps with `slapp.build(s, runner=object())`.
- **Secrets never leave the server:** a key or token is returned only as `{"provider", "tail": last 4 chars, "set_at"}`. It is never logged, never in an error, and never in audit rows.
- Every delete or role change writes an `audit` row: who, what, target and when.
- **Errors:** `errors.ApiError` subclasses only. Unknown or out-of-scope targets → 404; bad input → 400; state conflicts → 409; role → 403.
- **Workspace scope:** admins act on their own workspace. Operators act on any workspace, and only through T20's routes.

## Main diagram

```mermaid
flowchart LR
  WEB["/web/api product + operator routes"] --> MOD["repos, keys, webhooks, learning, operator, analytics"]
  MOD --> DB[(slcloud.db)]
  WK["worker"] --> KEYS["keys.resolve_key"] & MET["metrics.record_run"]
  DRV["drivers usage"] --> WK
  WK --> GIT["git: author = starter email"]
```

## Task graph

```mermaid
flowchart LR
  T11[repos]
  T12[keys and factory tokens]
  T13[metrics and prices]
  T14[worker credit and key precedence]
  T15[driver usage]
  T16[analytics]
  T17[webhooks admin]
  T29[lessons admin]
  T18[operator]
  T19[webapi product routes]
  T20[webapi operator routes]
  %% taskgraph
  T11 --> T19
  T15 --> T14
  T12 --> T19
  T16 --> T19
  T17 --> T19
  T12 --> T20
  T13 --> T20
  T18 --> T20
```

## Domain modules

### T11 repos · Complexity 3 · Est. context 26k
**Owns:** src/slcloud/repos.py, tests/test_repos.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** repos.list_repos(store, workspace: str) -> list[dict]
  e.g. repos.list_repos(s, "demo") -> [{"url": "https://github.com/acme/app", "added_by": "chris", "runs": 3, "last_run": "2026-12-11T09:00:00Z", "source": "added"}]
  e.g. a repo seen only in tasks.repo history -> {"url": ..., "added_by": None, "runs": 1, "last_run": ..., "source": "history"}
**Produces:** repos.add_repo(store, workspace: str, url: str, by: str) -> dict
  e.g. repos.add_repo(s, "demo", "https://github.com/acme/app", "m1") -> {"url": "https://github.com/acme/app", "added_by": "chris", "runs": 0, "last_run": None, "source": "added"}
**Produces:** repos.remove_repo(store, workspace: str, url: str) -> None
  e.g. repos.remove_repo(s, "demo", "https://nope") -> raises errors.NotFound
**Review Focus:** encoding, state.
- `url_validated`: only `https://` or `git@host:path` URLs; `file://`, `ext::` and leading `-` raise 400.
- `dedupe_trailing`: `…/app` and `…/app.git/` are the same repo.
- `scoped`: another workspace's repos never appear.
**Test code:** the named tests above.

### T12 keys and factory tokens · Complexity 4 · Est. context 32k
**Owns:** src/slcloud/vault.py, src/slcloud/keys.py, tests/test_keys.py
**Components:** 1
**LOC owned:** 130
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** keys.list_model_keys(store, vault, workspace: str) -> list[dict]
  e.g. keys.list_model_keys(s, v, "demo") -> [{"provider": "openai", "tail": "x9Qz", "set_at": "2026-12-11T09:00:00Z", "source": "workspace"}]
**Produces:** keys.set_model_key(store, vault, workspace: str, provider: str, key: str, by: str) -> dict
  e.g. keys.set_model_key(s, v, "demo", "openai", "sk-…x9Qz", "m1") -> {"provider": "openai", "tail": "x9Qz", "set_at": "2026-12-11T09:00:00Z", "source": "workspace"}
**Produces:** keys.remove_model_key(store, vault, workspace: str, provider: str, by: str) -> None
  e.g. keys.remove_model_key(s, v, "demo", "openai", "m1") -> None, and resolve_key then falls back to the factory token
**Produces:** keys.set_factory_token(store, vault, provider: str, token: str, by: str) -> dict
  e.g. keys.set_factory_token(s, v, "anthropic", "sk-ant-…a1B2", "op1") -> {"provider": "anthropic", "tail": "a1B2", "set_at": "2026-12-11T09:00:00Z", "source": "factory"}
**Produces:** keys.list_factory_tokens(store, vault) -> list[dict]
  e.g. keys.list_factory_tokens(s, v) -> [{"provider": "anthropic", "tail": "a1B2", "set_at": "2026-12-11T09:00:00Z", "source": "factory"}]
**Produces:** keys.remove_factory_token(store, vault, provider: str, by: str) -> None
  e.g. keys.remove_factory_token(s, v, "gemini", "op1") with none set -> raises errors.NotFound
**Produces:** keys.resolve_key(store, vault, workspace: str, provider: str) -> str | None
  e.g. keys.resolve_key(s, v, "demo", "openai") with a workspace key -> "sk-…x9Qz"
  e.g. keys.resolve_key(s, v, "demo", "anthropic") with only a factory token -> "sk-ant-…a1B2"
**Review Focus:** security, state.
- `never_echoed`: no return value, exception text or audit row holds the full key.
- `vault_delete`: `Vault.delete(name)` removes the ciphertext, and a later `get` returns None.
- `provider_allowlist`: the providers are `adapters.py`'s known set; others raise 400.
- `precedence`: workspace key, then factory token, then None.
**Test code:** the named tests above.
**Notes:** reuse the existing vault naming. Providers come from adapters.py's key env vars.

### T13 metrics and model prices · Complexity 4 · Est. context 30k
**Owns:** src/slcloud/metrics.py, tests/test_metrics.py
**Components:** 1
**LOC owned:** 130
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** metrics.record_run(store, task_id: str, usage: dict | None) -> dict
  e.g. metrics.record_run(s, "t1", {"model": "gpt-5", "input_tokens": 1000, "output_tokens": 200, "cost_usd": None}) with price 2.0/8.0 per Mtok -> {"task": "t1", "model": "gpt-5", "input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.0036, "cost_source": "price"}
  e.g. usage with cost_usd 0.05 -> cost_source "reported", cost kept
  e.g. usage None -> a row with zero tokens, cost_usd None, cost_source "none"
**Produces:** metrics.list_prices(store) -> list[dict]
  e.g. metrics.list_prices(s) -> [{"model": "gpt-5", "input_per_mtok": 2.0, "output_per_mtok": 8.0, "updated_by": "op", "updated_at": "2026-12-11T09:00:00Z"}]
**Produces:** metrics.set_price(store, model: str, input_per_mtok: float, output_per_mtok: float, by: str) -> dict
  e.g. metrics.set_price(s, "gpt-5", -1, 8, "op1") -> raises errors.BadRequest
**Review Focus:** numeric, state.
- `cost_rounding`: costs are rounded to 6 decimal places, never negative.
- `unknown_model`: no price and no reported cost → cost_usd None, not 0.
- `idempotent_record`: recording the same task twice updates one row.
- `price_change_not_retroactive`: rows already recorded keep their cost.
**Test code:** the named tests above.
**Notes:** the run row also records duration_s, status, workspace and started_by, read from tasks at record time.

### T14 worker: run credit and key precedence · Complexity 4 · Est. context 36k
**Owns:** src/slcloud/worker.py, src/slcloud/gitops.py, tests/test_credit.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Consumes:** keys.resolve_key(store, vault, workspace: str, provider: str) -> str | None (T12) · metrics.record_run(store, task_id: str, usage: dict | None) -> dict (T13)
**Produces:** none
**Review Focus:** security, state.
- `author_is_starter`: commits are authored by the starter's login email and display name, committed by the factory identity, with a `Started-by: <handle> <email>` trailer.
- `no_email_refused`: a run whose starter has no email fails before cloning with a clear error, and never falls back to the factory.
- `key_precedence`: the env key comes from `keys.resolve_key`; a missing key fails the run with "no key for <provider>".
- `metrics_on_every_end`: done, failed and cancelled runs all call `record_run` once.
- `env_injection`: a name or email with a newline or `=` is rejected.
**Test code:** the named tests above, with fakes returning the producers' examples.
**Notes:** usage comes from T15's `drivers.base.usage_of(result)` (real code, saved first). Remove the hardcoded `_GIT_ENV` author (worker.py:24, gitops.py:14) in favour of per-run env.

### T15 driver usage capture · Complexity 4 · Est. context 34k
**Owns:** src/slcloud/drivers/base.py, src/slcloud/drivers/claude.py, src/slcloud/drivers/codex.py, src/slcloud/drivers/cursor.py, src/slcloud/drivers/gemini.py, tests/test_driver_usage.py
**Components:** 1
**LOC owned:** 120
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** drivers.base.usage_of(result: object) -> dict | None
  e.g. a Claude result event with total_cost_usd 0.0412 and usage 1500/300 -> {"model": "claude-sonnet-5-5", "input_tokens": 1500, "output_tokens": 300, "cost_usd": 0.0412}
  e.g. a codex run with token counts and no cost -> {"model": "gpt-5", "input_tokens": 900, "output_tokens": 120, "cost_usd": None}
  e.g. a driver output with no usage -> None
**Review Focus:** encoding.
- `malformed_lines`: non-JSON or truncated stream lines are skipped, never raise.
- `claude_cost_kept`: claude.py stops ignoring `total_cost_usd` (drivers/claude.py:67).
- `fixtures_per_driver`: one recorded fixture line per driver.
**Test code:** the named tests above.

### T16 analytics · Complexity 4 · Est. context 30k
**Owns:** src/slcloud/analytics.py, tests/test_analytics.py
**Components:** 1
**LOC owned:** 130
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** analytics.query(store, who, frm: str | None, to: str | None, group_by: str | None, fmt: str = "json", since: str | None = None) -> dict | str
  e.g. analytics.query(s, admin, "2026-12-01", "2026-12-11", "person") -> {"groups": [{"key": "chris", "runs": 4, "done": 3, "failed": 1, "cost_usd": 0.42, "input_tokens": 9000, "output_tokens": 1200, "minutes": 31.5}], "from": "2026-12-01", "to": "2026-12-11"}
  e.g. analytics.query(s, member, None, None, None) -> {"runs": [...only the member's own rows...]}
  e.g. fmt "csv" -> "task,started_by,model,status,cost_usd,...\n"
**Review Focus:** numeric, encoding, security.
- `role_scope`: a member sees only their own runs, an admin their workspace, an operator everything.
- `group_by_allowlist`: only person, repo, model, day and workspace (operator only); others → 400.
- `csv_injection`: cells starting with `= + - @` are prefixed with `'`.
- `since_cursor`: `since` returns rows recorded after it, ordered, for incremental pulls.
**Test code:** the named tests above.

### T17 webhooks admin · Complexity 3 · Est. context 26k
**Owns:** src/slcloud/webhooks.py, tests/test_webhooks_admin.py
**Components:** 1
**LOC owned:** 80
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** webhooks.list_hooks(store, workspace: str) -> list[dict]
  e.g. webhooks.list_hooks(s, "demo") -> [{"id": "h1", "url": "https://hooks.example.com/x", "events": ["run.done"], "created": "2026-12-11T09:00:00Z"}]
**Produces:** webhooks.remove_hook(store, workspace: str, hook_id: str, by: str) -> None
  e.g. webhooks.remove_hook(s, "demo", "nope", "m1") -> raises errors.NotFound
**Produces:** webhooks.test_hook(store, workspace: str, hook_id: str) -> dict
  e.g. webhooks.test_hook(s, "demo", "h1") -> {"ok": True, "status": 200}
**Review Focus:** security.
- `secret_hidden`: the list never returns a hook's signing secret.
- `test_ssrf`: test_hook reuses the existing URL guard (no private, loopback or link-local hosts) and has a 5 s timeout.
**Test code:** the named tests above.

### T29 lessons admin · Complexity 2 · Est. context 20k
**Owns:** src/slcloud/learning.py, tests/test_lessons_admin.py
**Kind:** mechanical
**Model:** haiku
**Components:** 1
**LOC owned:** 40
**Tests:** fast
**Consumes:** none
**Produces:** learning.all_lessons(store, workspace: str) -> list[dict]
  e.g. learning.all_lessons(s, "demo") -> [{"id": "l1", "text": "Pin actions by SHA", "status": "pending", "by": "chris"}]
  e.g. learning.all_lessons(s, "other") -> []
**Review Focus:** state.
- `all_statuses`: pending, approved and withdrawn lessons are all listed, newest first.
- `scoped`: another workspace's lessons never appear.
**Test code:** `tests/test_lessons_admin.py` asserts the two named tests above.

### T18 operator · Complexity 4 · Est. context 32k
**Owns:** src/slcloud/operator.py, tests/test_operator.py
**Components:** 1
**LOC owned:** 140
**Tests:** fast
**Model:** sonnet
**Consumes:** none
**Produces:** operator.is_operator(store, member_id: str) -> bool
  e.g. operator.is_operator(s, "m1") after grant -> True
**Produces:** operator.grant(store, member_id: str, by: str) -> None
  e.g. operator.grant(s, "m2", "m2") by a non-operator -> raises errors.Forbidden
**Produces:** operator.revoke(store, member_id: str, by: str) -> None
  e.g. revoking the last operator -> raises errors.Conflict
**Produces:** operator.list_workspaces(store) -> list[dict]
  e.g. operator.list_workspaces(s) -> [{"name": "demo", "members": 3, "runs": 12, "deleted_at": None, "purge_at": None}]
**Produces:** operator.delete_workspace(store, name: str, by: str) -> dict
  e.g. operator.delete_workspace(s, "demo", "op1") -> {"name": "demo", "deleted_at": "2026-12-11T09:00:00Z", "purge_at": "2027-01-10T09:00:00Z"}
**Produces:** operator.undo_delete(store, name: str, by: str) -> dict
  e.g. after purge_at has passed -> raises errors.Conflict
**Produces:** operator.purge_due(store, now: str) -> list[str]
  e.g. operator.purge_due(s, "2027-01-11T00:00:00Z") -> ["demo"]
**Review Focus:** security, state.
- `bootstrap`: the first admin created by setup is an operator.
- `deleted_ws_locked`: sign-in and bearer calls into a soft-deleted workspace return 404.
- `purge_keeps_metrics`: a purge removes tasks and members, but run_metrics rows stay, anonymised.
**Test code:** the named tests above.

## Routes

### T19 webapi product routes · Complexity 5 · Est. context 40k
**Owns:** src/slcloud/webapi/product.py, src/slcloud/api.py, tests/test_webapi_product.py
**Components:** 1
**LOC owned:** 150
**Tests:** fast
**Model:** sonnet
**Consumes:** repos.list_repos(store, workspace: str) -> list[dict] (T11) · keys.list_model_keys(store, vault, workspace: str) -> list[dict] (T12) · analytics.query(store, who, frm: str | None, to: str | None, group_by: str | None, fmt: str = "json", since: str | None = None) -> dict | str (T16) · webhooks.list_hooks(store, workspace: str) -> list[dict] (T17)
**Produces:** product.register(router, deps: dict) -> None
**Review Focus:** security, protocol.
- `admin_routes_403`: a member calling key, webhook or lesson-admin writes gets 403.
- `new_run_needs_email`: POST /web/api/runs without an email on the login → 409 `{"error": "add your email in Settings first"}`, and the run is not queued.
- `bearer_analytics`: GET /api/analytics works with a bearer token, with the same scoping as the web route.
- `csv_headers`: format=csv returns text/csv with `Content-Disposition: attachment`.
**Test code:** the named tests above.
**Notes:** product.register is called from webapi/__init__.py by T20.

### T20 webapi operator routes · Complexity 4 · Est. context 36k
**Owns:** src/slcloud/webapi/operator_routes.py, src/slcloud/webapi/__init__.py, tests/test_webapi_operator.py
**Components:** 1
**LOC owned:** 130
**Tests:** fast
**Model:** sonnet
**Consumes:** keys.list_factory_tokens(store, vault) -> list[dict] (T12) · metrics.list_prices(store) -> list[dict] (T13) · operator.list_workspaces(store) -> list[dict] (T18)
**Produces:** none
**Review Focus:** security, protocol.
- `operator_only`: every route returns 403 to admins and members, and 401 with no session.
- `audit_rows`: delete, undo, grant, revoke, token set or remove, and price set each write one audit row.
- `mounts_product`: make_router also calls product.register, so the product routes answer.
**Test code:** the named tests above.
**Notes:** dispatch only after plan 1's run-routes task has been checkpointed, because it edits webapi/__init__.py.

## Review Focus

HTTP service and auth: protocol, encoding, numeric, state, security. **An Opus security review is required** for T12, T14, T18, T19 and T20 (keys, credit, operator, deletes).
**Probe entry:** serve=slcloud.app.build

## Self-review

Covered spec sections: Added at try-out (repos, keys, webhooks, lessons, operator, deletes, credit, analytics), Decisions (git author = login email, cost for every model), Data survives redeploys (plan 1 migrations). Edges run only where route tests use real modules.

## Fix tasks

### T30 integration gap fixes (F-T18-1) · Complexity 2 · Est. context 15k
**Status:** draft
**Owns:** src/slcloud/errors.py, src/slcloud/auth.py, tests/test_worker.py, tests/test_e2e.py, tests/e2e/__init__.py, tests/e2e/conftest.py, tests/e2e/test_real_stack.py, tests/e2e/test_redeploy.py
**Kind:** mechanical
**Model:** haiku
**Components:** 1
**LOC owned:** 30
**Tests:** fast
**Consumes:** none
**Produces:** none
**Review Focus:** security.
- `recorded`: holds the unowned files F-T18-1 changed; coordinator-recorded, never dispatched.
**Test code:** tests/regression/test_int_gaps.py.
