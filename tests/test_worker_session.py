"""Resume only from a session the agent really has; never keep a session an attempt never started."""
import json
import os
import shutil

from slcloud import reopen, worker
from slcloud.sandbox import state_root
from test_worker import KEY, env, submit  # noqa: F401 - the fixture and helpers of the worker tests


def run_dir(env, tid):
    return os.path.join(env.deps.settings.work_dir, tid)


def session_of(env, tid):
    return env.store.query("SELECT session FROM tasks WHERE id=?", (tid,))[0]["session"]


def finish(env):
    env.deps.settings.retain_hours = 12
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert session_of(env, t.id) == "s_abc"
    return t


def reopen_run(env, t, text):
    env.eng.reopen(t.id, env.chris, text)
    return worker.run_task(env.eng.claim(), env.deps)


def calls(env):
    return [json.loads(x) for x in open(env.tmp / "claude.log")]


def set_claude(env, body):
    claude = env.tmp / "bin" / "claude"
    head = claude.read_text().split("\n", 1)[0]
    claude.write_text(head + "\nimport sys\n" + body)


def test_missing_transcript_starts_fresh_in_kept_checkout(env):
    t = finish(env)
    shutil.rmtree(os.path.join(state_root(run_dir(env, t.id)), ".claude", "projects"))
    marker = os.path.join(run_dir(env, t.id), ".git", "kept-marker")
    open(marker, "w").close()
    r = reopen_run(env, t, "now add tests")
    assert r.status == "done", r.error
    assert "--resume" not in calls(env)[1]
    assert os.path.exists(marker)  # the retained checkout was reused, not re-cloned
    out = open(os.path.join(run_dir(env, t.id), "out.txt")).read()
    assert reopen.INTRO_KEPT in out and "Your instruction:\nnow add tests" in out


def test_transcript_present_resumes(env):
    t = finish(env)
    r = reopen_run(env, t, "now add tests")
    assert r.status == "done", r.error
    assert calls(env)[1][calls(env)[1].index("--resume") + 1] == "s_abc"


def test_exec_failure_drops_session(env, monkeypatch):
    t = finish(env)

    def exec_fails(self, command):
        raise OSError(8, "Exec format error")

    monkeypatch.setattr(worker._Sandbox, "start", exec_fails)  # not via PATH: a real claude would run
    r = reopen_run(env, t, "now add tests")
    assert r.status == "failed"
    assert session_of(env, t.id) is None


def test_agent_exits_without_output_drops_session(env):
    t = finish(env)
    set_claude(env, "sys.stderr.write('claude native binary not installed\\n')\nsys.exit(1)\n")
    r = reopen_run(env, t, "now add tests")
    assert r.status == "failed"
    assert session_of(env, t.id) is None
    assert "claude native binary not installed" in r.error


def test_error_result_records_exit_reason(env):
    set_claude(env, "import json\n"
                    "sys.stdin.readline()\n"
                    "print(json.dumps({'type': 'result', 'session_id': 's_x', 'is_error': True}), flush=True)\n"
                    f"sys.stderr.write('auth {KEY}\\nNo conversation found with session ID: s_x\\n')\n"
                    "sys.exit(1)\n")
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "failed"
    assert "No conversation found with session ID: s_x" in r.error and "exit 1" in r.error
    assert KEY not in r.error and len(r.error) < 600


_CONFIG_NOISE = ("Claude configuration file not found at: /root/.claude.json\n"
                 "A backup file exists at: /root/.claude/backups/.claude.json.backup.1798168925330\n"
                 "You can manually restore it by running: cp -f \"/root/.claude/backups/.claude.json.backup."
                 "1798168925330\" \"/root/.claude.json\"\n")


def exit_error(env, stderr, code):
    set_claude(env, f"sys.stdin.readline()\nsys.stderr.write({stderr!r})\nsys.exit({code})\n")
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert r.status == "failed"
    return r.error


def test_exit_137_says_killed_and_drops_config_noise(env):
    assert exit_error(env, _CONFIG_NOISE * 2, 137) == \
        "agent was killed (exit 137), probably because the machine ran out of memory"


def test_exit_137_keeps_other_stderr(env):
    assert exit_error(env, _CONFIG_NOISE + "Reached heap limit\n" + _CONFIG_NOISE * 2, 137) == \
        "agent was killed (exit 137), probably because the machine ran out of memory: Reached heap limit"


def test_exit_1_drops_config_noise_keeps_error(env):
    assert exit_error(env, "API Error: overloaded\n" + _CONFIG_NOISE * 2, 1) == \
        "agent failed (exit 1): API Error: overloaded"


def test_error_result_uses_claude_errors_list(env):
    set_claude(env, "import json\n"
                    "sys.stdin.readline()\n"
                    "print(json.dumps({'type': 'result', 'subtype': 'error_during_execution', 'session_id': 's_x',"
                    " 'is_error': True, 'errors': ['No conversation found with session ID: s_x']}), flush=True)\n")
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "failed" and r.error == "No conversation found with session ID: s_x"


def test_state_paths_and_session_ids(tmp_path):
    from slcloud.drivers import ClaudeDriver
    from slcloud.sandbox import DockerRunner, ProcessRunner
    wd = str(tmp_path / "work" / "t_0123456789ab")
    assert DockerRunner().state_path(wd, "claude") == os.path.join(state_root(wd), "claude")
    assert ProcessRunner().state_path(wd, "claude") == os.path.join(state_root(wd), ".claude")
    proj = tmp_path / "st" / "projects" / "-work"
    proj.mkdir(parents=True)
    (proj / "s_1.jsonl").write_text("{}\n")
    at = lambda name: str(tmp_path / "st")  # noqa: E731
    assert ClaudeDriver.has_session(at, "s_1") is True
    assert ClaudeDriver.has_session(at, "s_2") is False
    assert ClaudeDriver.has_session(at, "../s_1") is False


def test_kept_checkout_without_session_is_reused(env):
    """A retained checkout whose session the row lost (a launch failure dropped it) is reused with a
    fresh session; it is never deleted and re-cloned."""
    t = finish(env)
    env.store.exec("UPDATE tasks SET session=NULL WHERE id=?", (t.id,))
    marker = os.path.join(run_dir(env, t.id), ".git", "kept-marker")
    open(marker, "w").close()
    r = reopen_run(env, t, "now add tests")
    assert r.status == "done", r.error
    assert "--resume" not in calls(env)[1]
    assert os.path.exists(marker)
    out = open(os.path.join(run_dir(env, t.id), "out.txt")).read()
    assert reopen.INTRO_KEPT in out and "Final status: done" in out
