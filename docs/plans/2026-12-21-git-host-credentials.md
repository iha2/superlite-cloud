# Integration: per-user git host credentials (GitHub)

**Goal:** Each run acts as its starter on GitHub: their sealed credential (PAT or OAuth App), git identity and helper in the sandbox, `gh` in the image, a PR opened when the run ends done, and today's fallback with a notice otherwise.
**Architecture:** New modules `githost_types`, `githosts`, `hostapi`, `githost_routes`, `oauth`, `webapi/githosts`, `sandboxgit` and `pullrequest`, ported from the approved prototype (`.superlite/sandboxes/git-host-credentials/git-host-credentials/proto/`). Port the code; never copy the prototype's fakes. Shared files (`worker.py`, `gitops.py`, `repocache.py`, `migrate.py`, `config.py`, `app.py`, `Dockerfile.worker`) get small additive hooks only.
**Tech stack:** Python 3.13, FastAPI, pytest (`/mnt/c/Users/CWogu/source/repos/superlite-cloud/.venv/bin/python -m pytest -q <files>`, from the worktree root with `PYTHONPATH=src`). Web: Next 15 + Astryx (`@astryxdesign/core`), vitest (`cd web && npx vitest run <file>`).
**Spec:** docs/plans/2026-12-21-git-host-credentials.spec.md
**Review plan:** docs/plans/2026-12-21-git-host-credentials.feature.md
**Detail:** contracts
**Full suite:** no
**Target-min:** 11
**Ignore:** .superlite/, web/node_modules/, web/.next/, *.sqlite

## Global constraints

- Host keys: `github` only in this change. `githosts.HOSTS = ("github",)`. Any other host gives `Rejected("unsupported host: <x>")` or a 404 at the API. A repo on another host gets the fallback notice.
- **FROZEN:**
  - `/api/keys` and `/web/api/provider-keys`.
  - `safe_hand_back`'s positional parameters and the `HandBack` fields. Only an optional keyword is added, and `result` only gains an optional `pr_url`.
  - The existing event kinds. One new kind, `pr`, is added.
  - The `starter_env` return keys. Keys may be added, never removed.
  - `Principal` and the `members` schema.
  - `test_env_values_not_in_argv`.
- A token never appears in events, `result`, logs, audit rows, argv, API responses, CLI output or exception text. Show `last4` via `vault._tail`. Mask messages with `vault.mask(msg, [token])`.
- Http seam: `http(method: str, url: str, headers: dict, body: dict | None) -> tuple[int, dict | list]`. Only `hostapi.py`, `oauth.py` and `pullrequest.py`'s default use urllib.
- Git username `x-access-token`. Commit name = GitHub profile name, else login, else handle. Commit email = member email.
- List endpoints return a bare list, like `/api/keys`.
- Spec coverage: Intent, Goals, Constraints, Done looks like (1-5, 7; 6 is the later change), Decided → T1-T16. Non-goals, Left to the builder / plan and Diagrams bound the design. Scope: GitHub only (spec "Scope").
- Web tests need `web/node_modules`. The coordinator runs `cd web && npm ci` once before T13/T14.

## Main diagram

```mermaid
flowchart LR
  CLI["slcloud git-token"] --> BR["githost_routes /api/git-hosts"]
  UI["GitHosts.tsx"] --> WR["webapi/githosts + oauth"]
  BR --> GC["githosts.GitCreds"]
  WR --> GC
  GC --> V[("git_credentials sealed")]
  GC --> HA["hostapi.validate"]
  W["worker._run_task"] -->|for_run| GC
  W --> SG["sandboxgit.git_env"]
  W -->|done| HB["gitops.safe_hand_back git_env"]
  W --> PR["pullrequest.hand_off"]
  PR --> F["pr event + result.pr_url"]
  F --> RF["RunFeed / RunsTable"]
```

## Task graph

```mermaid
flowchart LR
  T0[types skeleton]
  T1[githosts store]
  T2[hostapi]
  T3[bearer routes]
  T4[cli]
  T5[oauth]
  T6[cookie routes]
  T7[sandboxgit]
  T8[pullrequest]
  T9[gitops push env]
  T10[worker wiring]
  T11[redaction]
  T12[image gh]
  T13[web tab]
  T14[web pr link]
  T15[docs]
  T16[e2e seam]
  %% taskgraph
  T10 --> T16
  T1 --> T16
  T8 --> T16
```

## Package A: credentials · HTTP service + auth

**Probe entry:** call=slcloud.hostapi.host_for_repo · serve=slcloud.app.build

### T0 Wave 0 skeleton types · Complexity 1 · Est. context 18k
**Owns:** src/slcloud/githost_types.py, tests/test_githost_types.py
**Kind:** mechanical
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Model:** haiku
**Produces:** githost_types.RunCred(host: str, token: str, login: str, name: str, username: str, email: str | None = None) -> RunCred
e.g. repr(RunCred("github","ghp_good1234","octo","Octo Cat","x-access-token")) -> "RunCred(host='github', token='***1234', login='octo', name='Octo Cat', username='x-access-token', email=None)"
**Review Focus:** `test_runcred_repr_masks`: the token is absent and `***1234` is present. `test_account_fields`: `Account("octo","Octo Cat",[],None).login == "octo"`. `test_pr_fields`: `PR("github","https://github.com/o/r/pull/7",7,False).number == 7`.
**Notes:** Port `proto/types.py` (`Account`, `RunCred`, `PR`).

### T1 githosts store · Complexity 4 · Est. context 32k
**Owns:** src/slcloud/githosts.py, src/slcloud/migrate.py, src/slcloud/members.py, tests/test_githosts.py
**Components:** 1
**LOC owned:** 140
**Tests:** fast
**Model:** sonnet
**Produces:** githosts.GitCreds(store, vault, validate).save(member: str, host: str, token: str, email: str | None = None, source: str = "pat") -> dict
e.g. save("m1","github","ghp_good1234") -> {"host":"github","login":"octo","last4":"1234","source":"pat","expires_at":None}
**Produces:** GitCreds.list(member: str) -> list[dict] · GitCreds.delete(member: str, host: str) -> bool · GitCreds.for_run(member: str, host: str) -> RunCred | None
e.g. list("m1") -> [{"host":"github","login":"octo","last4":"1234","source":"pat","expires_at":None,"set_at":"2026-12-21T02:40:00+00:00"}]; for_run("m2","github") -> None
**Review Focus:** `test_cross_member_isolation`, `test_bad_token_stores_nothing`, `test_no_plaintext_in_db`, `test_upsert_replaces`, `test_source_oauth_kept`, `test_member_removed_deletes_credentials` (`members` removal calls `GitCreds.delete_all(member)`), `test_migrate_creates_git_credentials` (a fresh and an upgraded DB both have the table).
**Notes:**
- Port `proto/githosts.py`.
- Add `"git_credentials": "git_credentials(member TEXT NOT NULL, host TEXT NOT NULL, ciphertext TEXT NOT NULL, last4 TEXT, login TEXT, name TEXT, email TEXT, source TEXT, expires_at TEXT, set_at TEXT, PRIMARY KEY(member, host))"` to `migrate.TABLES`.
- `delete_all(member)` is called from the members removal path. That is a one-line hook in `members.py`.

### T2 hostapi · Complexity 3 · Est. context 26k
**Owns:** src/slcloud/hostapi.py, tests/test_hostapi.py
**Components:** 1
**LOC owned:** 100
**Tests:** fast
**Model:** sonnet
**Produces:** hostapi.host_for_repo(url: str) -> str | None
e.g. host_for_repo("https://github.com/o/r.git") -> "github"; host_for_repo("git@github.com:o/r.git") -> "github"; host_for_repo("https://gitlab.com/o/r") -> None
**Produces:** hostapi.validate(host: str, token: str, email: str | None, http) -> Account · hostapi.urllib_http(method: str, url: str, headers: dict, body: dict | None) -> tuple[int, dict | list]
e.g. validate("github","ghp_good1234",None,fake) with GET https://api.github.com/user -> 200 {"login":"octo","name":"Octo Cat"} -> Account("octo","Octo Cat",[],None)
**Review Focus:** `test_github_401_rejected` (`Rejected("github rejected the token (HTTP 401)")`), `test_rejected_message_has_no_token`, `test_urllib_http_unreachable` (`Rejected("cannot reach api.github.com")`), `test_owner_name_shorthand` (`host_for_repo("o/r")` uses `repos.expand_shorthand`, giving `"github"`).
**Notes:** Port `proto/hostapi.py`, GitHub branch only. Use `repos._parse`.

### T3 bearer routes · Complexity 3 · Est. context 28k
**Owns:** src/slcloud/githost_routes.py, src/slcloud/app.py, tests/test_githost_routes.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Consumes:** githosts.GitCreds(store, vault, validate).save(member: str, host: str, token: str, email: str | None = None, source: str = "pat") -> dict (T1) · GitCreds.list(member: str) -> list[dict] (T1) · GitCreds.delete(member: str, host: str) -> bool (T1)
**Produces:** githost_routes.make_router(creds, whoami) -> APIRouter
e.g. PUT /api/git-hosts/github {"token":"ghp_good1234"} -> 200 {"host":"github","login":"octo","last4":"1234","works":true,"message":"connected as octo"}
**Review Focus:** `test_put_rejected_works_false`, `test_unknown_host_404`, `test_missing_token_422`, `test_delete_absent_404`, `test_response_never_contains_token`, `test_member_role_allowed`, `test_list_bare_list`.
**Notes:** Port `proto/routes.py`. In `app.build`, include it on the bearer app with `whoami` = `auth.current_principal`, plus a one-line lookup of the member's email.

### T4 cli git-token · Complexity 2 · Est. context 22k
**Owns:** src/slcloud/cli.py, tests/test_cli_gittoken.py
**Kind:** mechanical
**Components:** 1
**LOC owned:** 90
**Tests:** fast
**Model:** haiku
**Produces:** cli.main(argv, *, http, env, stdin, out, err, server_running) -> int
**Review Focus:**
- `test_set_prints_last4_only`: `github: saved (…1234, login octo)`.
- `test_set_rejected_uses_server_message`: `rejected: github rejected the token (HTTP 401)`, exit 1.
- `test_not_saved_on_own_401`: `not saved: HTTP 401 from SLCLOUD_URL`.
- `test_list_table`: `github  octo  …1234  pat  -`.
- `test_remove` and `test_remove_absent`: `github: not connected`, exit 1.
- `test_usage_lists_git_token`.
**Notes:** Port the `_set`/`_list`/`_remove` logic from `proto/cli.py` into `cli.main` beside `key set`. Reuse `_client` and `_http`, and add `git-token set|list|remove <host>` to `USAGE`.

### T5 oauth core · Complexity 4 · Est. context 30k
**Owns:** src/slcloud/oauth.py, src/slcloud/config.py, tests/test_oauth.py
**Components:** 1
**LOC owned:** 130
**Tests:** fast
**Model:** sonnet
**Produces:** oauth.sign_state(secret: str, sid: str, host: str, now: float) -> str · oauth.check_state(secret: str, state: str, sid: str, host: str, now: float) -> None
e.g. check_state(k, sign_state(k,"sid1","github",1000.0), "sid1","github",1100.0) -> None; at now=1700.0 -> Rejected("state expired")
**Produces:** oauth.authorize_url(client_id: str, public_url: str, state: str, challenge: str) -> str · oauth.exchange(code: str, verifier: str, client_id: str, client_secret: str, public_url: str, http) -> str
e.g. authorize_url("cid","http://localhost:8788","S","C") -> "https://github.com/login/oauth/authorize?client_id=cid&redirect_uri=http%3A%2F%2Flocalhost%3A8788%2Fweb%2Fapi%2Fgit-hosts%2Fgithub%2Fcallback&scope=repo+read%3Auser&state=S&code_challenge=C&code_challenge_method=S256"
**Review Focus:** `test_state_bound_to_sid`, `test_state_tamper`, `test_state_10min_expiry`, `test_exchange_posts_json_accept`, `test_exchange_error_masked` (the error contains no code or secret), `test_settings_github_client_from_env` (`SLCLOUD_GITHUB_CLIENT_ID/SECRET`, default None).
**Notes:**
- The state is `base64url(json{sid_hash,host,exp,nonce}).hmac_sha256(secret)`.
- `exchange` POSTs to `https://github.com/login/oauth/access_token` with `Accept: application/json` and returns `access_token`.
- `config.Settings` gains `github_client_id` and `github_client_secret`.

### T6 cookie routes and callback · Complexity 5 · Est. context 36k
**Owns:** src/slcloud/webapi/githosts.py, tests/test_webapi_githosts.py
**Components:** 1
**LOC owned:** 140
**Tests:** fast
**Model:** sonnet
**Consumes:** oauth.sign_state (T5) · oauth.check_state (T5) · oauth.authorize_url (T5) · oauth.exchange (T5) · GitCreds.list(member: str) -> list[dict] (T1)
**Produces:** webapi.githosts.router (auto-mounted)
**Review Focus:**
- `test_list_has_oauth_flag`: `[{"host":"github","connected":false,"oauth":true}]` when configured.
- `test_put_delete_own_only`.
- `test_connect_404_unconfigured`.
- `test_connect_sets_verifier_cookie`: `slc_oauth`, HttpOnly, SameSite=Lax, Max-Age 600, Path `/web/api/git-hosts`.
- `test_callback_saves_oauth_redirects`: 302 `/settings?tab=git-hosts&connected=github`, source `oauth`.
- `test_callback_error_param`: 302 `…&error=access_denied`, nothing saved.
- `test_callback_bad_state_400`.
- `test_callback_needs_session`.
**Notes:**
- Use `need_session` from `webapi/common.py`.
- `deps` carries `store`, `vault` and `settings`. The secret is `settings.master_key`.
- The connect and callback GETs skip `check_origin` (safe methods).

## Package B: run side · library + git + concurrency

**Probe entry:** call=slcloud.sandboxgit.git_env · call=slcloud.pullrequest.hand_off

### T7 sandboxgit · Complexity 3 · Est. context 26k
**Owns:** src/slcloud/sandboxgit.py, tests/test_sandboxgit.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Produces:** sandboxgit.write_token_file(dir: str, token: str) -> str · sandboxgit.git_env(cred: RunCred | None, name: str, email: str, token_path: str | None, push_url: str | None = None) -> dict[str, str]
e.g. git_env(None,"ada","ada@x.io",None) -> {"GIT_CONFIG_COUNT":"2","GIT_CONFIG_KEY_0":"user.name","GIT_CONFIG_VALUE_0":"ada","GIT_CONFIG_KEY_1":"user.email","GIT_CONFIG_VALUE_1":"ada@x.io"}
**Review Focus:** `test_credential_fill_reads_file`, `test_helper_scoped_to_host`, `test_token_only_in_gh_token`, `test_token_file_mode_0400`, `test_commit_works_with_identity`, `test_push_url_sets_origin_pushurl` (`remote.origin.pushurl` = `https://github.com/o/r.git`).
**Notes:** Port `proto/sandboxgit.py`.

### T8 pullrequest · Complexity 4 · Est. context 30k
**Owns:** src/slcloud/pullrequest.py, tests/test_pullrequest.py
**Components:** 1
**LOC owned:** 120
**Tests:** fast
**Model:** sonnet
**Produces:** pullrequest.hand_off(cred: RunCred | None, host: str | None, handle: str, repo_url: str, branch: str, base: str, pushed: bool, push_msg: str, http) -> list[tuple[str, dict]]
e.g. hand_off(None,"github","ada",…) -> [("notice",{"text":"No GitHub credential for ada: pushed with worker credentials, no PR opened. Connect it in Settings → Git hosts."})]
e.g. hand_off(cred,"github","ada","https://github.com/o/r","superlite/sessions/s1","HEAD",True,"",fake) -> [("pr",{"host":"github","url":"https://github.com/o/r/pull/7","number":7})]
**Review Focus:** `test_reuse_existing_pr`, `test_base_head_resolves_default`, `test_unsupported_host_notice` (`Repo host not supported for PRs yet: pushed with worker credentials, no PR opened.`), `test_not_pushed_notice_masked`, `test_pr_api_error_notice` (`Pushed as ada, but opening the PR failed (HTTP 422).`), `test_revoked_token_notice` (401 → `GitHub rejected ada's token: no PR opened. Reconnect it in Settings → Git hosts.`).
**Notes:** Port `proto/pullrequest.py`, GitHub only. The push already happened in `safe_hand_back` (T9). `hand_off` only reads its outcome.

### T9 gitops push env · Complexity 3 · Est. context 30k
**Owns:** src/slcloud/gitops.py, src/slcloud/repocache.py, tests/test_gitops_gitenv.py
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Model:** sonnet
**Produces:** gitops.safe_hand_back(cache, run_dir, name, task_id, own, rename, commit, log, bundle_dir, live=None, git_env=None) -> HandBack · RepoCache.push(ref: str, branch: str, expect: str = "", env: dict | None = None) -> bool
**Review Focus:**
- `test_push_uses_git_env`: a local bare origin with a credential helper env, and the push runs with those env keys.
- `test_default_unchanged`: `git_env=None` behaves byte-for-byte as before. The existing `test_gitops.py` tests pass.
- `test_git_env_not_logged`: the `log` callback never sees env values.
**Notes:** `git_env` is merged into the push subprocess env only, never fetch.

### T10 worker wiring · Complexity 6 · Est. context 44k
**Owns:** src/slcloud/worker.py, tests/test_worker_githosts.py
**Components:** 1
**LOC owned:** 140
**Tests:** fast
**Model:** sonnet
**Consumes:** sandboxgit.git_env (T7) · pullrequest.hand_off (T8) · gitops.safe_hand_back (T9) · hostapi.host_for_repo (T2)
**Produces:** worker.git_identity(deps, task) -> tuple[RunCred | None, dict[str, str], str | None]
**Review Focus:**
- `test_sandbox_env_has_identity_without_cred`.
- `test_sandbox_env_helper_with_cred`.
- `test_token_dir_removed_after_run`: on done and on error.
- `test_token_file_mount_ro`: mounted at `/run/slcloud-git/git-token`.
- `test_done_opens_pr_event_and_result_pr_url`.
- `test_no_cred_notice`.
- `test_secrets_include_git_token`: the token is masked in `_fail`.
- `test_agent_already_pushed_branch`: the cache fetch happens before hand-back and there is no rename.
- `test_env_values_not_in_argv` still passes.
**Notes:**
- The starter is `COALESCE(started_by, owner)`.
- The token dir is `<data_dir>/gitcreds/<task_id>/`, mode 0700.
- The http comes from `getattr(deps, "githost_http", hostapi.urllib_http)`.

### T11 redaction patterns · Complexity 2 · Est. context 20k
**Owns:** src/slcloud/adapters.py, src/slcloud/capture.py, tests/test_redact_githost.py
**Kind:** mechanical
**Components:** 1
**LOC owned:** 40
**Tests:** fast
**Model:** haiku
**Produces:** adapters.redact(text: str) -> str
e.g. redact("tok github_pat_11ABCDEFG0123456789_abc done") -> "tok github_pat_*** done"; redact("x gho_AbCdEf123456 y") -> "x gho_*** y"
**Review Focus:** Named tests `test_github_pat`, `test_gho`, `test_ghu`, `test_ghs`, `test_ghr`, `test_ghp_still`, and `test_capture_open_key_matches_github_pat`. Each prefix followed by `[A-Za-z0-9_]{8,}` becomes `<prefix>***`.

### T12 image gh · Complexity 1 · Est. context 18k
**Owns:** Dockerfile.worker, tests/test_packaging_gh.py
**Components:** 1
**LOC owned:** 30
**Tests:** fast
**Model:** sonnet
**Produces:** Dockerfile.worker installs gh (GitHub CLI apt repo, keyring via `curl -fsSL --retry 3 --connect-timeout 20`) then `RUN gh --version`
**Review Focus:** `test_gh_installed_and_checked`: the `Dockerfile.worker` text contains `cli.github.com/packages` and the exact line `RUN gh --version`, and the index of `RUN gh --version` is greater than the index of `cli.github.com/packages`. `test_curl_lines_retry`: every line containing `curl ` also contains `--retry 3` and `--connect-timeout 20`.

## Package C: web UI · web UI

**Probe entry:** run=npx vitest run

### T13 web Git hosts tab · Complexity 5 · Est. context 38k
**Owns:** web/components/GitHosts.tsx, web/app/settings/page.tsx, web/lib/apiWorkspace.ts, web/lib/types.ts, web/tests/git-hosts.test.tsx
**Components:** 1
**LOC owned:** 140
**Tests:** fast
**Model:** sonnet
**Produces:** GitHosts React component, `gitHosts()`, `putGitHost(host, token)`, `deleteGitHost(host)` in apiWorkspace
**Review Focus:** `renders_not_connected_and_connect_when_oauth`, `connect_absent_without_oauth`, `paste_token_shows_last4_never_token`, `disconnect_clears`, `rejected_shows_message`, `tab_selected_from_query` (`?tab=git-hosts`), and `connected_banner` (`&connected=github`).
**Notes:**
- Copy the structure of `ModelKeys.tsx` and use only Astryx components.
- The Paste-token help lists the fine-grained PAT permissions: Contents RW, Pull requests RW, Metadata R.

### T14 web PR link · Complexity 3 · Est. context 30k
**Owns:** web/components/RunFeed.tsx, web/components/RunsTable.tsx, web/tests/run-pr-link.test.tsx
**Components:** 1
**LOC owned:** 70
**Tests:** fast
**Model:** sonnet
**Produces:** feed renders `pr` events as "Pull request #7" links, and RunsTable shows `result.pr_url` as a PR link
**Review Focus:** `pr_event_link`, `pr_url_only_https_github` (no `javascript:` hrefs, `rel="noopener noreferrer"`), `no_pr_url_no_link`.

## Package D: docs and seam

**Probe entry:** call=slcloud.worker.git_identity

### T15 docs · Complexity 2 · Est. context 24k
**Owns:** docs-site/src/content/docs/reference/cli.md, docs-site/src/content/docs/reference/rest.md, docs-site/src/content/docs/run/sandbox-and-keys.mdx, docs-site/src/content/docs/server/configuration.mdx, tests/test_docs_githost.py
**Components:** 1
**LOC owned:** 90
**Tests:** fast
**Model:** sonnet
**Produces:** docs for `git-token`, `/api/git-hosts`, the sandbox identity and helper, `SLCLOUD_GITHUB_CLIENT_ID/SECRET` and the callback URL `${SLCLOUD_URL}/web/api/git-hosts/github/callback`
**Review Focus:** `test_docs_githost.py::test_pages_mention` asserts:
- `cli.md` contains `git-token set github`;
- `rest.md` contains `/api/git-hosts`;
- `sandbox-and-keys.mdx` contains `GH_TOKEN` and `Pull requests`;
- `configuration.mdx` contains `SLCLOUD_GITHUB_CLIENT_ID` and `/web/api/git-hosts/github/callback`.

The existing `tests/test_docs.py` still passes.

### T16 e2e seam · Complexity 4 · Est. context 34k
**Owns:** tests/test_githost_e2e.py
**Components:** 1
**LOC owned:** 110
**Tests:** fast
**Model:** sonnet
**Consumes:** worker.git_identity (T10) · GitCreds.save (T1) · pullrequest.hand_off (T8)
**Produces:** test_githost_e2e
**Review Focus:**
- `test_connected_member_run_opens_pr`: a ProcessRunner run, a local bare origin, a fake GitHub http, then a `pr` event, `result.pr_url`, and a commit authored "Octo Cat <ada@x.io>".
- `test_unconnected_member_fallback_notice`.
- `test_token_never_in_events_result_logs`: grep every event, the `result` and the captured logs for the token.

## Review Focus

- **A (HTTP service + auth):** protocol, state, security. Specific risks: cross-member access, OAuth CSRF and state replay, open redirect (fixed paths only), token echo. **Security review required.**
- **B (library + git + concurrency):** protocol, state, file. Specific risks: helper leaking to other hosts, the token dir surviving a crash, a branch already pushed by the agent, the `HEAD` base.
- **C (web UI):** protocol, encoding. Specific risks: XSS in links, the token rendered back.
- **D:** protocol.
