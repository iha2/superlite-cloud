import json

import pytest
import test_worker as tw
from test_worker import env, submit  # noqa: F401 - fixture
from test_worker_files import origin_show
from slcloud import previews, worker
from slcloud.drivers import get_driver
from slcloud.drivers.base import STYLE_NOTE

FAKE = tw.FAKE_CLAUDE.replace(
    'open("out.txt", "a")',
    '''say({{"type": "assistant", "session_id": sess, "message": {{"content": [
    {{"type": "tool_use", "name": "Bash", "input": {{"command": "superlite-cli preview 3000 web"}}}}]}}}})
if prompt.startswith("boom"):
    sys.exit(3)
open("out.txt", "a")''', 1)


class Named:
    """Wraps a runner and announces a container name, as DockerRunner does."""
    def __init__(self, inner, store, task_ids, seen):
        self.inner, self.store, self.seen, self.envs = inner, store, seen, []

    def workdir_for(self, d):
        return self.inner.workdir_for(d)

    def start(self, job, on_name=None):
        if on_name and job.command and "claude" in job.command[0]:
            self.envs.append(job.env)
            on_name("slcloud-abc123")
            self.seen.append(self.store.query("SELECT task, container FROM sandboxes"))
        return self.inner.start(job)


def _prep(env, monkeypatch):
    # fixture wrote the old fake claude; rewrite it
    claude = env.tmp / "bin" / "claude"
    claude.write_text(FAKE.format(py=__import__("sys").executable, log=env.tmp / "claude.log"))
    seen = []
    env.deps.runner = Named(env.deps.runner, env.store, None, seen)
    env.deps.settings.public_url = "http://localhost:8787"
    env.deps.settings.preview_domain = "preview.localhost"
    env.named = env.deps.runner
    return seen


def previews_of(env, tid):
    return [json.loads(r["data"]) for r in env.store.query(
        "SELECT data FROM events WHERE task=? AND kind='preview'", (tid,))]


def test_one_preview_event_and_row_lifecycle(env, monkeypatch):
    seen = _prep(env, monkeypatch)
    t = submit(env, "go")
    worker.run_task(t, env.deps)
    evs = previews_of(env, t.id)
    assert len(evs) == 1 and evs[0]["port"] == 3000 and evs[0]["label"] == "web"
    assert evs[0]["url"] == f"http://{t.id.removeprefix('t_')}-3000.preview.localhost:8787/"
    assert seen and seen[0][0]["task"] == t.id  # row existed while the turn ran
    assert previews.live_container(env.store, t.id) is None


def test_row_cleared_when_turn_fails(env, monkeypatch):
    _prep(env, monkeypatch)
    t = submit(env, "boom")
    worker.run_task(t, env.deps)
    assert previews.live_container(env.store, t.id) is None


def test_row_cleared_when_run_raises(env, monkeypatch):
    _prep(env, monkeypatch)
    t = submit(env, "go")
    monkeypatch.setattr(worker, "_announce", lambda *a: 1 / 0)
    worker.run_task(t, env.deps)
    assert previews.live_container(env.store, t.id) is None


def test_preview_env_and_prompt_hint(env, monkeypatch):
    _prep(env, monkeypatch)
    t = submit(env, "go")
    worker.run_task(t, env.deps)
    url = env.named.envs[0]["SLCLOUD_PREVIEW_URL"]
    assert url == f"http://{{id}}-{{port}}.preview.localhost:8787/".replace("{id}", t.id.removeprefix("t_"))
    assert worker._PREVIEW_HINT.strip().startswith("To share a running server for testing, run "
        "`superlite-cli preview <port> [label]` after it listens on 0.0.0.0.")


@pytest.mark.parametrize("agent", ["claude", "codex", "gemini", "cursor"])
def test_every_agent_gets_the_style_note_exactly_once(agent):
    argv = get_driver("claude", lambda a: None).argv("x") if agent == "claude" else []
    given = worker._opening_hint(agent) + " ".join(argv)
    assert given.count(STYLE_NOTE) == 1 and worker._PREVIEW_HINT in given


class Plain:
    """A runner whose start() predates on_name."""
    def __init__(self, inner):
        self.inner = inner

    def workdir_for(self, d):
        return self.inner.workdir_for(d)

    def start(self, job):
        return self.inner.start(job)


def test_runner_without_on_name_still_completes(env, monkeypatch):
    _prep(env, monkeypatch)
    env.deps.runner = Plain(env.named.inner)
    t = submit(env, "go")
    worker.run_task(t, env.deps)
    assert env.store.query("SELECT status FROM tasks WHERE id=?", (t.id,))[0]["status"] != "failed"
    assert env.store.query("SELECT * FROM sandboxes") == []


def test_accepts_on_name_tracks_current_start_not_type():
    class R:
        def start(self, job, on_name=None):
            pass

    r = R()
    assert worker._accepts_on_name(r) is True
    r.start = lambda job: None
    assert worker._accepts_on_name(r) is False


class Probe:
    """A runner that reports which containers are live, as DockerRunner.live_names does."""
    def __init__(self, inner, names=(), error=None):
        self.inner, self.names, self.error = inner, set(names), error

    def workdir_for(self, d):
        return self.inner.workdir_for(d)

    def start(self, job, on_name=None):
        return self.inner.start(job)

    def live_names(self):
        if self.error:
            raise self.error
        return set(self.names)


def _age(store, task, seconds=3600):
    from datetime import datetime, timedelta, timezone
    t = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    store.exec("UPDATE sandboxes SET started=? WHERE task=?", (t, task))


def test_worker_start_clears_dead_sandbox_rows(env):
    previews.record_sandbox(env.store, "t_stale", "slcloud-dead")
    _age(env.store, "t_stale")
    env.deps.runner = Probe(env.deps.runner)
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_stale") is None


def test_second_worker_start_keeps_running_sandbox_rows(env):
    previews.record_sandbox(env.store, "t_other", "slcloud-live")
    previews.record_sandbox(env.store, "t_stale", "slcloud-dead")
    _age(env.store, "t_other")
    _age(env.store, "t_stale")
    env.deps.runner = Probe(env.deps.runner, names={"slcloud-live"})
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_other") == "slcloud-live"
    assert previews.live_container(env.store, "t_stale") is None


def test_worker_start_keeps_row_of_sandbox_still_being_launched(env):
    # another worker recorded the row via on_name; `docker run` has not created the container yet
    previews.record_sandbox(env.store, "t_launching", "slcloud-launching")
    previews.record_sandbox(env.store, "t_stale", "slcloud-dead")
    _age(env.store, "t_stale")
    env.deps.runner = Probe(env.deps.runner)
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_launching") == "slcloud-launching"
    assert previews.live_container(env.store, "t_stale") is None


def test_worker_start_clears_nothing_when_runtime_unreachable(env):
    previews.record_sandbox(env.store, "t_a", "slcloud-a")
    env.deps.runner = Probe(env.deps.runner, error=RuntimeError("daemon down"))
    worker.loop_once(env.deps)
    assert env.deps.started
    assert previews.live_container(env.store, "t_a") == "slcloud-a"


def test_worker_start_clears_nothing_without_a_probe(env):
    previews.record_sandbox(env.store, "t_a", "slcloud-a")
    env.deps.runner = Plain(env.deps.runner)
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_a") == "slcloud-a"


def test_stale_rows_cleared_only_once_per_worker(env):
    worker.loop_once(env.deps)
    previews.record_sandbox(env.store, "t_live", "slcloud-live")
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_live") == "slcloud-live"


def test_one_bash_call_announces_two_ports(env):
    env.deps.settings.preview_domain = "preview.localhost"
    env.deps.settings.public_url = "http://main.localhost:8787"
    t = submit(env, "go")
    worker._announce(t, env.deps, {"kind": "tool", "tool": "Bash",
                                   "target": "superlite-cli preview 3000; superlite-cli preview 4000 api"})
    evs = [e["data"] for e in env.deps.engine.events(t.id) if e["kind"] == "preview"]
    assert [(d["port"], d["label"]) for d in evs] == [(3000, ""), (4000, "api")]


def test_announce_label_masks_secrets(env):
    env.deps.settings.preview_domain = "preview.localhost"
    env.deps.settings.public_url = "http://main.localhost:8787"
    secret = "provider-key-0123456789abcdef"
    t = submit(env, "go")
    worker._announce(t, env.deps, {"kind": "tool", "tool": "Bash",
                                   "target": f"superlite-cli preview 3000 {secret}"}, [secret])
    worker._announce(t, env.deps, {"kind": "tool", "tool": "Bash",
                                   "target": "superlite-cli preview 4000 sk-" + "a" * 40}, [])
    evs = [e["data"] for e in env.deps.engine.events(t.id) if e["kind"] == "preview"]
    assert [d["port"] for d in evs] == [3000, 4000]
    for d in evs:
        assert secret[:8] not in json.dumps(d) and "sk-aaaaaaaa" not in json.dumps(d)


def test_sandbox_sweep_repeats_after_runtime_was_unreachable(env):
    previews.record_sandbox(env.store, "t_stale", "slcloud-dead")
    _age(env.store, "t_stale")
    t = [1000.0]
    env.deps.clock = lambda: t[0]
    env.deps.runner = Probe(env.deps.runner, error=RuntimeError("daemon down"))
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_stale") == "slcloud-dead"
    env.deps.runner.error = None
    worker.loop_once(env.deps)  # inside the interval: no new sweep
    assert previews.live_container(env.store, "t_stale") == "slcloud-dead"
    t[0] += env.deps.sandbox_sweep_every
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_stale") is None


def test_sandbox_sweep_clears_row_once_its_grace_has_passed(env):
    # a worker crashed and restarted within the grace window: its dead row survives the first sweep
    previews.record_sandbox(env.store, "t_crashed", "slcloud-crashed")
    t = [1000.0]
    env.deps.clock = lambda: t[0]
    env.deps.runner = Probe(env.deps.runner)
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_crashed") == "slcloud-crashed"
    _age(env.store, "t_crashed")
    t[0] += env.deps.sandbox_sweep_every
    worker.loop_once(env.deps)
    assert previews.live_container(env.store, "t_crashed") is None


def test_the_agent_is_told_not_to_push_to_the_base(env, monkeypatch):
    _prep(env, monkeypatch)
    t = worker.run_task(submit(env, "go"), env.deps)
    assert t.status == "done", t.error
    given = origin_show(env, f"{t.result['branch']}:out.txt")  # the prompt the fake agent got
    assert "Do not push to the default branch or to the branch this run started from, even if you can" in given
