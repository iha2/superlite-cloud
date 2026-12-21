# Integration: Bitbucket credentials for runs

**Goal:** A run on a bitbucket.org repo acts as its starter, as GitHub runs do. It uses their sealed Bitbucket API token and Atlassian email: a git helper and `BKT_*` in the sandbox, `bkt` in the image, a PR opened on done, and the existing fallback notice when they have no credential.
**Architecture:** Additive host entries in the modules the GitHub change added (`githosts`, `hostapi`, `githost_routes`, `webapi/githosts`, `cli`, `sandboxgit`, `pullrequest`, `worker`, `adapters`/`capture`, `runviews`, web). The Bitbucket code is ported from the approved prototype (`.superlite/sandboxes/git-host-credentials/git-host-credentials/proto/`: `hostapi.py`, `pullrequest.py`, `sandboxgit.py`, `fakehost.py` shapes). Port the code; never copy the prototype's fakes. GitHub behaviour is unchanged.
**Tech stack:** Python 3.13, FastAPI, pytest (`/mnt/c/Users/CWogu/source/repos/superlite-cloud/.venv/bin/python -m pytest -q <files>` from the worktree root with `PYTHONPATH=src`, which is required: the venv otherwise imports the main checkout's `slcloud`). Web: Next 15 + Astryx, vitest (`cd web && node node_modules/vitest/vitest.mjs run <file>`).
**Spec:** docs/plans/2026-12-21-git-host-credentials.spec.md
**Review plan:** docs/plans/2026-12-21-git-host-bitbucket.feature.md
**Detail:** contracts
**Full suite:** no
**Target-min:** 10
**Ignore:** .superlite/, web/node_modules/, web/.next/, *.sqlite

## Global constraints

- Host keys: `github` and `bitbucket`. `githosts.HOSTS = ("github", "bitbucket")`. GitLab and any other host still get `Rejected("unsupported host: <x>")`, a 404 at the API, or the fallback notice on a run.
- **FROZEN:** every interface the GitHub change produced keeps its signature. That covers `GitCreds.save/list/delete/for_run/delete_all`, `hostapi.validate/host_for_repo/urllib_http`, `sandboxgit.git_env/write_token_file`, `pullrequest.hand_off/open_pr`, `make_router`, the `pr` event shape, `result.pr_url`, `/api/keys`, `safe_hand_back`, `starter_env` keys and `test_env_values_not_in_argv`. Only host entries and branches are added.
- Bitbucket auth:
  - REST uses `Authorization: Basic base64(<atlassian email>:<token>)`.
  - Git over HTTPS uses username `x-bitbucket-api-token-auth`. This was checked against bitbucket.org with a real token on 2026-12-21.
  - A Bitbucket save without an email gives `Rejected("Bitbucket needs your Atlassian account email")`.
  - A 403 with a scope error gives `Rejected("bitbucket: token lacks a required scope (read:user:bitbucket, read:repository:bitbucket, write:repository:bitbucket, read:pullrequest:bitbucket, write:pullrequest:bitbucket)")`.
- Identity and email:
  - Commit email = the member's cloud email, with the credential's email as the fallback. This applies to all hosts and changes nothing for GitHub.
  - Commit name = Bitbucket `display_name`, else `username`, else the handle.
  - The stored Atlassian email is used only for REST Basic auth and `BKT_USERNAME`.
- No OAuth for Bitbucket. `connect`/`callback` for `bitbucket` return 404, and the web list shows `oauth:false` for it.
- A token never appears in events, `result`, logs, audit rows, argv, API responses, CLI output or exception text. Atlassian API tokens (`ATATT` + 20 or more of `[A-Za-z0-9_=-]`) redact to `***last4`.
- Http seam: `http(method, url, headers, body) -> (status, dict | list)`. A fake returns the producer's `e.g.` values.
- Spec coverage: Intent, Goals, Constraints, Done looks like (1-5, 7 for Bitbucket), Decided → T1-T11. Non-goals, Left to the builder / plan and Diagrams bound the design. Scope: the spec's "Scope" paragraph.

## Main diagram

```mermaid
flowchart LR
  CLI["git-token set bitbucket --email"] --> R["/api/git-hosts/bitbucket"]
  UI["GitHosts.tsx paste (email+token)"] --> WR["/web/api/git-hosts/bitbucket"]
  R --> GC["GitCreds (HOSTS += bitbucket)"]
  WR --> GC
  GC --> HA["hostapi.validate Basic email:token"]
  W["worker"] -->|for_run| GC
  W --> SG["git_env: helper x-bitbucket-api-token-auth + BKT_*"]
  W --> PR["hand_off: Bitbucket PR REST"]
  PR --> F["pr event, pr_url bitbucket.org"] --> RF["RunFeed / RunsTable / runviews"]
```

## Task graph

```mermaid
flowchart LR
  T1[githosts + hostapi]
  T2[routes cli cookie]
  T3[sandboxgit]
  T4[pullrequest]
  T5[worker email]
  T6[redaction]
  T7[image bkt]
  T8[web row]
  T11[pr links]
  T9[e2e bitbucket]
  T10[docs]
  %% taskgraph
  T1 --> T9
  T3 --> T9
  T4 --> T9
  T5 --> T9
```

## Package A: credentials · HTTP service + auth

**Probe entry:** call=slcloud.hostapi.host_for_repo · serve=slcloud.app.build

### T1 githosts and hostapi for Bitbucket · Complexity 3 · Est. context 30k
**Owns:** src/slcloud/githosts.py, src/slcloud/hostapi.py, tests/test_githosts.py, tests/test_hostapi.py
**Components:** 1
**LOC owned:** 90
**Tests:** fast
**Model:** sonnet
**Produces:** hostapi.validate(host: str, token: str, email: str | None, http) -> Account
e.g. validate("bitbucket","ATATTgood9012","ada@x.io",fake) with GET https://api.bitbucket.org/2.0/user (Basic ada@x.io:token) -> 200 {"username":"bb","display_name":"Bee Bee"} -> Account("bb","Bee Bee",[],None)
e.g. host_for_repo("https://bitbucket.org/ws/r.git") -> "bitbucket"; host_for_repo("git@bitbucket.org:ws/r.git") -> "bitbucket"
**Produces:** GitCreds.for_run(member: str, host: str) -> RunCred | None
e.g. for_run("m1","bitbucket") -> RunCred("bitbucket", token, "bb", "Bee Bee", "x-bitbucket-api-token-auth", "ada@x.io")
**Review Focus:** `test_bitbucket_needs_email`, `test_bitbucket_basic_auth_header`, `test_bitbucket_scope_403_message`, `test_bitbucket_401_rejected`, `test_bitbucket_message_has_no_token`, `test_host_for_repo_bitbucket`, `test_gitlab_still_unsupported`, `test_save_bitbucket_stores_email`, `test_for_run_bitbucket_username`.
**Notes:**
- Port the Bitbucket branch of `proto/hostapi.py`.
- `HOSTS` and `USERNAMES` gain `bitbucket` → `x-bitbucket-api-token-auth`.
- `HOST_NAMES` gains `bitbucket.org`.
- `save` stores the given email, as it already does.

### T2 routes, CLI and cookie routes for Bitbucket · Complexity 3 · Est. context 32k
**Owns:** src/slcloud/githost_routes.py, src/slcloud/cli.py, src/slcloud/webapi/githosts.py, tests/test_githost_routes.py, tests/test_cli_gittoken.py, tests/test_webapi_githosts.py
**Components:** 1
**LOC owned:** 90
**Tests:** fast
**Model:** sonnet
**Produces:** cli.main(argv, *, http, env, stdin, out, err, server_running) -> int
e.g. main(["git-token","set","bitbucket","--email","ada@x.io"], stdin="ATATTgood9012") -> PUT /api/git-hosts/bitbucket {"token":"ATATTgood9012","email":"ada@x.io"}; prints "bitbucket: saved (…9012, login bb)"
**Review Focus:**
- `test_set_bitbucket_sends_email`.
- `test_set_bitbucket_without_email_exits_2`: `git-token set bitbucket needs --email <atlassian email>`.
- `test_email_rejected_for_github`: `--email is only for bitbucket`.
- `test_bearer_put_bitbucket_passes_email`.
- `test_web_list_has_bitbucket_oauth_false`: `{"host":"bitbucket","connected":false,"oauth":false}`.
- `test_web_put_bitbucket_with_email`.
- `test_connect_bitbucket_404`.
- `test_callback_bitbucket_404`.
- `test_usage_shows_email`.
**Notes:**
- The routes already accept `email`; check that it is forwarded for bitbucket.
- The web list iterates `githosts.HOSTS`.
- `oauth` is true only for github with a configured client.

## Package B: run side · library + git + concurrency

**Probe entry:** call=slcloud.sandboxgit.git_env · call=slcloud.pullrequest.hand_off

### T3 sandboxgit for Bitbucket · Complexity 2 · Est. context 24k
**Owns:** src/slcloud/sandboxgit.py, tests/test_sandboxgit.py
**Kind:** mechanical
**Components:** 1
**LOC owned:** 50
**Tests:** fast
**Model:** haiku
**Produces:** sandboxgit.git_env(cred: RunCred | None, name: str, email: str, token_path: str | None, push_url: str | None = None) -> dict[str, str]
e.g. git_env(RunCred("bitbucket","ATATTgood9012","bb","Bee Bee","x-bitbucket-api-token-auth","ada@x.io"),"Bee Bee","ada@cloud.io","/run/slcloud-git/git-token") -> helper key `credential.https://bitbucket.org.helper`, `credential.https://bitbucket.org.username`=`x-bitbucket-api-token-auth`, user.email `ada@cloud.io`, plus env BKT_HOST="https://bitbucket.org", BKT_TOKEN=token, BKT_USERNAME="ada@x.io"
**Review Focus:** `test_bitbucket_helper_scoped_to_host`, `test_bitbucket_bkt_env`, `test_bitbucket_no_gh_token`, `test_bitbucket_no_bkt_username_without_email`, `test_github_env_unchanged`.
**Notes:**
- `_HOSTNAMES` gains `bitbucket` → `bitbucket.org`.
- Add the `BKT_*` vars only for bitbucket.
- Keep `GH_TOKEN` for github only.

### T4 pullrequest for Bitbucket · Complexity 4 · Est. context 30k
**Owns:** src/slcloud/pullrequest.py, tests/test_pullrequest.py
**Components:** 1
**LOC owned:** 100
**Tests:** fast
**Model:** sonnet
**Produces:** pullrequest.hand_off(cred: RunCred | None, host: str | None, handle: str, repo_url: str, branch: str, base: str, pushed: bool, push_msg: str, http) -> list[tuple[str, dict]]
e.g. hand_off(bbcred,"bitbucket","ada","https://bitbucket.org/ws/r","superlite/sessions/s1","HEAD",True,"",fake) -> [("pr",{"host":"bitbucket","url":"https://bitbucket.org/ws/r/pull-requests/5","number":5})]
e.g. hand_off(None,"bitbucket","ada",…) -> [("notice",{"text":"No Bitbucket credential for ada: pushed with worker credentials, no PR opened. Connect it in Settings → Git hosts."})]
**Review Focus:**
- `test_bitbucket_creates_pr`: POST `/2.0/repositories/ws/r/pullrequests` with `{"title","description","source":{"branch":{"name":branch}},"destination":{"branch":{"name":base}}}`.
- `test_bitbucket_reuses_open_pr`: GET with `q=source.branch.name="<branch>" AND state="OPEN"`, then `values[0]`.
- `test_bitbucket_head_resolves_mainbranch`: GET repo → `mainbranch.name`.
- `test_bitbucket_uses_basic_auth`.
- `test_bitbucket_401_notice`: `Bitbucket rejected ada's token: no PR opened. Reconnect it in Settings → Git hosts.`
- `test_bitbucket_no_cred_notice`.
- `test_gitlab_unsupported_notice`.
- `test_github_unchanged`.
**Notes:**
- Port `proto/pullrequest.py`'s Bitbucket path.
- The url is `links.html.href`; the number is `id`.
- Host display names: GitHub, Bitbucket.

### T5 worker: Bitbucket runs and commit email · Complexity 3 · Est. context 34k
**Owns:** src/slcloud/worker.py, tests/test_worker_githosts.py
**Components:** 1
**LOC owned:** 30
**Tests:** fast
**Model:** sonnet
**Consumes:** GitCreds.for_run(member: str, host: str) -> RunCred | None (T1) · sandboxgit.git_env (T3)
**Review Focus:**
- `test_bitbucket_run_gets_cred_and_env`, using fake creds that return a bitbucket RunCred.
- `test_commit_email_is_member_email_for_bitbucket`: the author email is the cloud email, not the Atlassian email.
- `test_github_commit_email_unchanged`.
- `test_bitbucket_token_in_secrets`.
**Notes:**
- In `git_identity` and in the author override (F-T10-2), use `email or cred.email` instead of `cred.email or email`.
- Host detection already goes through `hostapi.host_for_repo`, so no other change is needed.
- Keep the committer as the factory.

### T6 redaction of Atlassian tokens · Complexity 2 · Est. context 22k
**Owns:** src/slcloud/adapters.py, src/slcloud/capture.py, tests/test_redact_githost.py
**Kind:** mechanical
**Components:** 1
**LOC owned:** 40
**Tests:** fast
**Model:** haiku
**Produces:** adapters.redact(text: str) -> str
e.g. redact("token ATATTsynthetic0abcdefghijklmnopqrstu=Z9Q8W7E6 end") -> "token ***W7E6 end"
**Review Focus:** `test_atatt_last4`, `test_atatt_split_chunk_capture`, `test_echo_bkt_token`, `test_no_5char_run_of_atatt_body`, `test_github_rules_unchanged`.
**Notes:** The pattern is `ATATT[A-Za-z0-9_=\-]{20,}`. Mirror it in `capture._OPEN_KEY`/`_OPEN_MARK`, the same way the GitHub prefixes are handled.

### T7 image: bkt · Complexity 2 · Est. context 20k
**Owns:** Dockerfile.worker, tests/test_packaging_gh.py
**Components:** 1
**LOC owned:** 40
**Tests:** fast
**Model:** sonnet
**Review Focus:** `test_bkt_pinned_arg` (`ARG BKT_VERSION=0.43.1`), `test_bkt_sha256_checked` (`sha256sum -c`), `test_bkt_version_check` (`RUN bkt --version`), `test_bkt_curl_retry`.
**Notes:**
- After the gh block: `ARG BKT_VERSION=0.43.1`.
- Select the arch with `dpkg --print-architecture`: amd64 sha256 `555dad2d3062a46e85b58b1a6bfc7842f8eda3ec2f3032faf59e4986db78d741`, arm64 sha256 `adc9abe21975cf0b01dde35b4211dfb220bf45ed3b1fcf0c93dabff4118503d5`.
- Download with `curl -fsSL --retry 3 --connect-timeout 20 https://github.com/avivsinai/bitbucket-cli/releases/download/v${BKT_VERSION}/bkt_${BKT_VERSION}_${ARCH}.deb -o /tmp/bkt.deb`.
- Then `echo "<sha>  /tmp/bkt.deb" | sha256sum -c -`, then `apt-get install -y /tmp/bkt.deb`, then `rm`.
- Finish with `RUN bkt --version`.
- Add a comment that runs use it with `BKT_HOST`, `BKT_TOKEN` and `BKT_USERNAME`.

## Package C: web and docs · web UI

**Probe entry:** serve=slcloud.app.build

### T8 web Bitbucket row · Complexity 3 · Est. context 26k
**Owns:** web/components/GitHosts.tsx, web/lib/apiWorkspace.ts, web/lib/types.ts, web/tests/git-hosts.test.tsx
**Components:** 1
**LOC owned:** 70
**Tests:** fast
**Model:** sonnet
**Review Focus:** `bitbucket paste asks for email and token` (the PUT body is `{token, email}`), `bitbucket row has no Connect button`, `bitbucket connected shows login and last4`, `github row unchanged`.
**Notes:** `wsApi.putGitHost(host, token, email?)`. No token is ever rendered back.

### T11 Bitbucket PR links · Complexity 2 · Est. context 22k
**Owns:** web/components/RunFeed.tsx, web/components/RunsTable.tsx, src/slcloud/runviews.py, web/tests/run-pr-link.test.tsx, tests/test_runviews_pr.py
**Components:** 1
**LOC owned:** 50
**Tests:** fast
**Model:** sonnet
**Review Focus:** `safePrUrl allows https://bitbucket.org/`, `RunsTable shows bitbucket PR link`, `rejects other hosts`, and in Python `test_summary_exposes_bitbucket_pr_url` and `test_summary_drops_other_hosts`.
**Notes:** `runviews._pr_result` allows `https://github.com/` and `https://bitbucket.org/`.

### T10 docs for Bitbucket · Complexity 2 · Est. context 22k
**Owns:** docs-site/src/content/docs/reference/cli.md, docs-site/src/content/docs/reference/rest.md, docs-site/src/content/docs/run/sandbox-and-keys.mdx, docs-site/src/content/docs/server/configuration.mdx, tests/test_docs_githost.py
**Kind:** mechanical
**Components:** 1
**LOC owned:** 60
**Tests:** fast
**Model:** haiku
**Review Focus:** `test_docs_bitbucket_scopes` (the five scopes, listed in the Global constraints), `test_docs_bitbucket_email_flag`, `test_docs_bkt_env`, `test_docs_no_bitbucket_oauth`.
**Notes:**
- Where to create the token: Atlassian account → Security → API tokens → **Create API token with scopes** → app Bitbucket.
- The CLI page documents `--email`.
- The REST page covers the `email` field, and the 404 that `connect` returns for bitbucket.
- The sandbox page covers `bkt` and the `BKT_*` vars.

## Package D: seam

### T9 e2e Bitbucket run · Complexity 4 · Est. context 34k
**Owns:** tests/test_githost_bitbucket_e2e.py
**Components:** 1
**LOC owned:** 120
**Tests:** fast
**Model:** sonnet
**Consumes:** GitCreds.for_run (T1) · sandboxgit.git_env (T3) · pullrequest.hand_off (T4)
**Review Focus:** `test_bitbucket_run_opens_pr` (the pr event, `pr_url` is `https://bitbucket.org/ws/r/pull-requests/5`, the author is `Bee Bee` with the cloud email, the committer is the factory), `test_bitbucket_unconnected_notice`, `test_bitbucket_token_never_leaks` (events, result, worker log).
**Notes:** Model it on `tests/test_githost_e2e.py`: a ProcessRunner, a local bare origin through `insteadOf` for `https://bitbucket.org/ws/r`, and a fake Bitbucket http.
