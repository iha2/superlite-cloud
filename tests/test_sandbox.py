import os
import subprocess

import pytest

from slcloud.sandbox import DockerRunner, Job, JobResult, ProcessRunner, get_runner


def job(**kw):
    base = dict(image="img", command=["echo", "hi"], env={"ANTHROPIC_API_KEY": "sekret"}, workdir="/w")
    base.update(kw)
    return Job(**base)


def test_process_run(tmp_path):
    r = ProcessRunner().run(Job("x", ["sh", "-c", "echo hi"], {}, str(tmp_path)))
    assert r == JobResult(code=0, stdout="hi\n", stderr="", timed_out=False)


def test_timeout(tmp_path):
    r = ProcessRunner().run(Job("x", ["sleep", "5"], {}, str(tmp_path), timeout_s=1))
    assert r.timed_out is True and r.code == -1


def test_process_env_minimal(tmp_path):
    r = ProcessRunner().run(Job("x", ["env"], {"FOO": "bar"}, str(tmp_path)))
    names = {l.split("=", 1)[0] for l in r.stdout.splitlines() if "=" in l}
    assert {"PATH", "HOME", "FOO"} <= names
    assert names <= {"PATH", "HOME", "FOO", "PWD", "SHLVL", "_", "OLDPWD"}


def test_argv_shape(monkeypatch):
    monkeypatch.delenv("SLCLOUD_DOCKER_BIN", raising=False)
    argv = DockerRunner().argv(job())
    assert argv[:18] == ["docker", "run", "--rm", "--init", "--cpus", "2.0", "--memory", "4g",
                         "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt",
                         "no-new-privileges", "-v", "/w:/work", "-w", "/work"]
    assert argv[18:] == ["-e", "ANTHROPIC_API_KEY", "img", "echo", "hi"]


def test_gvisor_runtime():
    assert "--runtime" in DockerRunner(gvisor=True).argv(job())
    a = DockerRunner(gvisor=True).argv(job())
    assert a[a.index("--runtime") + 1] == "runsc"
    assert "--runtime" not in DockerRunner().argv(job())


def test_env_values_not_in_argv():
    calls = []

    def fake(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, "out", "err")

    r = DockerRunner(run=fake).run(job())
    argv, kw = calls[0]
    assert "sekret" not in " ".join(argv)
    assert argv[2] == "--name" and argv[3].startswith("slcloud-")
    assert kw["env"]["ANTHROPIC_API_KEY"] == "sekret"
    assert kw["timeout"] == 3600
    assert r == JobResult(0, "out", "err", False)


def test_docker_timeout():
    def fake(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1, output=b"o", stderr=None)

    r = DockerRunner(run=fake).run(job(timeout_s=1))
    assert r.timed_out is True and r.code == -1 and r.stdout == "o"


def test_no_docker_sock():
    assert "docker.sock" not in " ".join(DockerRunner(gvisor=True).argv(job()))


def test_get_runner():
    assert isinstance(get_runner("process"), ProcessRunner)
    d = get_runner("docker", gvisor=True)
    assert isinstance(d, DockerRunner) and d.gvisor is True
    with pytest.raises(ValueError):
        get_runner("vm")


def test_timeout_removes_container(monkeypatch):
    monkeypatch.delenv("SLCLOUD_DOCKER_BIN", raising=False)
    calls = []

    def fake(argv, **kw):
        calls.append(argv)
        if argv[1] == "run":
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0, "", "")

    r = DockerRunner(run=fake).run(job(workdir="/w", timeout_s=1))
    assert r.timed_out
    assert calls[1] == ["docker", "rm", "-f", calls[0][3]]


@pytest.mark.parametrize("kw", [
    {"image": "--privileged"}, {"workdir": "/w:/etc"}, {"workdir": "rel"},
    {"env": {"A=b": "x"}}, {"env": {"-v": "x"}},
])
def test_rejects_injection(kw):
    with pytest.raises(ValueError):
        DockerRunner().argv(job(**kw))


def _capture():
    calls = []

    def fake(argv, **kw):
        calls.append((argv, kw))
        if argv[1] == "run" and kw.get("timeout") == 1:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0, "", "")

    return calls, fake


def test_docker_env_passthrough(monkeypatch):
    for k in ("DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DOCKER_HOST", "unix:///x/podman.sock")
    monkeypatch.setenv("DOCKER_CONTEXT", "ctx")
    monkeypatch.setenv("SOME_OTHER_SECRET", "nope")
    calls, fake = _capture()
    DockerRunner(run=fake).run(job(timeout_s=1))
    run_env, rm_env = calls[0][1]["env"], calls[1][1]["env"]
    assert calls[1][0][1:3] == ["rm", "-f"]
    for env in (run_env, rm_env):
        assert env["DOCKER_HOST"] == "unix:///x/podman.sock" and env["DOCKER_CONTEXT"] == "ctx"
        assert "DOCKER_CONFIG" not in env and "SOME_OTHER_SECRET" not in env
    assert run_env["ANTHROPIC_API_KEY"] == "sekret"
    assert "ANTHROPIC_API_KEY" not in rm_env


def test_docker_bin_from_env(monkeypatch):
    monkeypatch.delenv("SLCLOUD_DOCKER_BIN", raising=False)
    assert DockerRunner().argv(job())[0] == "docker"
    monkeypatch.setenv("SLCLOUD_DOCKER_BIN", "podman")
    assert DockerRunner().argv(job())[0] == "podman"
    assert get_runner("docker").docker_bin == "podman"
    calls, fake = _capture()
    DockerRunner(run=fake).run(job(timeout_s=1))
    assert calls[0][0][0] == "podman" and calls[1][0][:3] == ["podman", "rm", "-f"]
    assert DockerRunner(docker_bin="nerdctl").argv(job())[0] == "nerdctl"


def test_docker_runner_uses_env_bin_when_no_arg(monkeypatch):
    monkeypatch.setenv("SLCLOUD_DOCKER_BIN", "/opt/bin/podman")
    r = DockerRunner()
    assert r.docker_bin == "/opt/bin/podman"
    assert r.argv(job())[0] == "/opt/bin/podman"


# --- long-lived start() ---
import subprocess as _sp
import sys

from slcloud.sandbox import Mount


def _fake_popen(cmd=None, calls=None):
    def popen(argv, **kw):
        if calls is not None:
            calls.append((argv, kw))
        real = cmd or [sys.executable, "-c", "import sys;[print(l.upper(),end='') for l in sys.stdin]"]
        return _sp.Popen(real, **kw)
    return popen


def test_start_stdin_open():
    calls = []
    p = DockerRunner(popen=_fake_popen(calls=calls)).start(job())
    p.write("hi\n")
    p.close_stdin()
    assert list(p.lines()) == ["HI"]
    p.wait()
    argv, kw = calls[0]
    assert argv[argv.index("run") + 1] == "-i"
    assert kw["stdin"] == _sp.PIPE


def test_timeout_kills():
    calls, rm = [], []

    def run(argv, **kw):
        rm.append(argv)
        return _sp.CompletedProcess(argv, 0, "", "")

    d = DockerRunner(run=run, popen=_fake_popen([ "sleep", "5"], calls))
    r = d.start(job(timeout_s=1)).wait()
    assert r.timed_out is True
    assert rm and rm[0][1:3] == ["rm", "-f"] and rm[0][3] == calls[0][0][4]


def test_mount_validation():
    for bad in (Mount("/a:b", "/c"), Mount("/a", "/c,d"), Mount("/a", "/c:ro")):
        with pytest.raises(ValueError):
            DockerRunner().argv(job(mounts=[bad]))


def test_mount_argv():
    a = DockerRunner().argv(job(mounts=[Mount("/d/x.git", "/d/x.git"), Mount("/h", "/p", False)]))
    i = a.index("/d/x.git:/d/x.git:ro")
    assert a[i - 1] == "-v" and a[a.index("/h:/p") - 1] == "-v"


def test_env_not_in_argv():
    calls = []
    p = DockerRunner(popen=_fake_popen(calls=calls)).start(job())
    p.close_stdin()
    p.wait()
    argv, kw = calls[0]
    assert "sekret" not in " ".join(argv)
    assert kw["env"]["ANTHROPIC_API_KEY"] == "sekret"


def test_process_start_roundtrip(tmp_path):
    p = ProcessRunner().start(Job("x", [sys.executable, "-c",
                              "import sys;[print(l.upper(),end='') for l in sys.stdin]"], {}, str(tmp_path)))
    p.write("hi\n")
    p.close_stdin()
    assert list(p.lines()) == ["HI"]
    assert p.wait().code == 0


def test_kill_removes_container():
    """Regression: Proc.kill() only killed the local docker client, leaving the container."""
    calls, rm = [], []

    def run(argv, **kw):
        rm.append(argv)
        return _sp.CompletedProcess(argv, 0, "", "")

    d = DockerRunner(run=run, popen=_fake_popen(["sleep", "5"], calls))
    p = d.start(job(timeout_s=100))
    p.kill()
    p.wait()
    assert rm and rm[0][1:3] == ["rm", "-f"] and rm[0][3] == calls[0][0][4]


def _checkout(tmp_path):
    wd = tmp_path / "work" / "run1"
    (wd / ".git").mkdir(parents=True)
    return wd


def test_agent_state_persisted_outside_checkout(tmp_path):
    wd = _checkout(tmp_path)
    argv = DockerRunner(docker_bin="docker").argv(job(workdir=str(wd)))
    vols = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    for target in ("/root/.claude", "/root/.codex", "/root/.gemini", "/root/.cursor"):
        src = [v for v in vols if v.endswith(":" + target)]
        assert len(src) == 1 and src[0].startswith(str(tmp_path / "work" / ".slcloud-agent" / "run1"))
        assert not src[0].startswith(str(wd))
    again = DockerRunner(docker_bin="docker").argv(job(workdir=str(wd)))
    assert [a for a in again if "slcloud-agent" in a] == [a for a in argv if "slcloud-agent" in a]


def test_agent_state_refuses_symlinked_components(tmp_path):
    import pytest
    wd = _checkout(tmp_path)
    outside = tmp_path / "host"
    outside.mkdir()
    DockerRunner(docker_bin="docker").argv(job(workdir=str(wd)))
    leaf = tmp_path / "work" / ".slcloud-agent" / "run1" / "claude"
    leaf.rmdir()
    leaf.symlink_to(outside)
    with pytest.raises(ValueError):
        DockerRunner(docker_bin="docker").argv(job(workdir=str(wd)))
    import shutil
    shutil.rmtree(tmp_path / "work" / ".slcloud-agent")
    (tmp_path / "work" / ".slcloud-agent").symlink_to(outside)
    with pytest.raises(ValueError):
        DockerRunner(docker_bin="docker").argv(job(workdir=str(wd)))


def test_agent_state_removed_with_run(tmp_path):
    from slcloud.sandbox import remove_state, state_root
    wd = _checkout(tmp_path)
    DockerRunner(docker_bin="docker").argv(job(workdir=str(wd)))
    assert os.path.isdir(state_root(str(wd)))
    remove_state(str(wd))
    assert not os.path.exists(state_root(str(wd)))


def test_no_agent_state_without_checkout(tmp_path):
    argv = DockerRunner(docker_bin="docker").argv(job(workdir=str(tmp_path)))
    assert not any("slcloud-agent" in a for a in argv)


def test_process_home_is_not_the_checkout(tmp_path):
    """Regression: HOME=workdir made `--setting-sources user` read the untrusted repo's own .claude files."""
    from slcloud.sandbox import state_root
    wd = tmp_path / "work" / "t1"
    wd.mkdir(parents=True)
    r = ProcessRunner().run(Job("x", ["sh", "-c", "echo $HOME"], {}, str(wd)))
    home = r.stdout.strip()
    assert home == state_root(str(wd)) and os.path.isdir(home)
    assert home != str(wd) and not home.startswith(str(wd) + os.sep)
    p = ProcessRunner().start(Job("x", ["sh", "-c", "echo $HOME"], {}, str(wd)))
    assert next(p.lines()) == home
    p.wait()


def test_live_names_counts_created_and_running(monkeypatch):
    monkeypatch.delenv("SLCLOUD_DOCKER_BIN", raising=False)
    calls = []
    out = ("slcloud-a\trunning\nslcloud-b\tcreated\nslcloud-c\texited\n"
           "slcloud-d\tdead\nslcloud-e\tpaused\n")

    def fake(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, out, "")

    assert DockerRunner(run=fake).live_names() == {"slcloud-a", "slcloud-b", "slcloud-e"}
    assert calls[0][:3] == ["docker", "ps", "-a"]


def test_live_names_raises_when_runtime_fails():
    def fake(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "Cannot connect to the Docker daemon")

    with pytest.raises(RuntimeError):
        DockerRunner(run=fake).live_names()


# --- labels, machine, labelled, remove ---
import threading
import time


def _cp(argv, code=0, out="", err=""):
    return subprocess.CompletedProcess(argv, code, out, err)


def _wait_for(cond):
    end = time.monotonic() + 30
    while not cond():
        assert time.monotonic() < end, "condition not met in 30 s"
        threading.Event().wait(0.01)


def test_labels_in_argv():
    a = DockerRunner().argv(job(labels={"slcloud.run": "t_1", "slcloud.worker": "3f.2-a"}))
    assert a[a.index("slcloud.run=t_1") - 1] == "--label"
    assert a[a.index("slcloud.worker=3f.2-a") - 1] == "--label"
    assert a.index("slcloud.run=t_1") < a.index("img")
    assert job().labels == {} and "--label" not in DockerRunner().argv(job())


@pytest.mark.parametrize("labels", [
    {"slcloud.run": "a\nb"}, {"slcloud.run": "a=b"}, {"slcloud.run": "a b"},
    {"slcloud.run": "a,b"}, {"a=b": "x"}, {"": "x"},
])
def test_bad_label_refused(labels):
    with pytest.raises(ValueError):
        DockerRunner().argv(job(labels=labels))


@pytest.mark.parametrize("podman", [False, True])
def test_machine(podman):
    seen = []

    def fake(argv, **kw):
        seen.append(kw["timeout"])
        if (".Host." in argv[3]) != podman:
            return _cp(argv, 1, err="template error")
        return _cp(argv, out="4 4100000000\n")

    assert DockerRunner(run=fake).machine() == (4, 4100000000)
    assert set(seen) == {10}


@pytest.mark.parametrize("outcome", ["fail", "junk", "timeout", "missing"])
def test_machine_none_on_failure(outcome):
    def fake(argv, **kw):
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(argv, 10)
        if outcome == "missing":
            raise FileNotFoundError(argv[0])
        return _cp(argv, int(outcome == "fail"), "<no value>")

    assert DockerRunner(run=fake).machine() is None


def test_labelled():
    def fake(argv, **kw):
        if argv[1] == "ps":
            assert argv[2:5] == ["-a", "--filter", "label=slcloud.run"]
            return _cp(argv, out="slcloud-ab12\nslcloud-gone\nslcloud-old\n")
        assert argv[1] == "inspect"
        if argv[-1] == "slcloud-gone":
            return _cp(argv, 1, err="Error: No such object: slcloud-gone")
        if argv[-1] == "slcloud-old":
            return _cp(argv, out='{"slcloud.run":"t_2"}\n')
        return _cp(argv, out='{"slcloud.run":"t_1","slcloud.worker":"3f2a"}\n')

    assert DockerRunner(run=fake).labelled() == [("slcloud-ab12", "t_1", "3f2a"),
                                                 ("slcloud-old", "t_2", "")]


@pytest.mark.parametrize("broken", ["ps", "inspect", "timeout"])
def test_labelled_raises_when_cli_fails(broken):
    def fake(argv, **kw):
        if broken == "timeout":
            raise subprocess.TimeoutExpired(argv, 30)
        if argv[1] == broken:
            return _cp(argv, 1, err="Cannot connect to the Docker daemon")
        return _cp(argv, out="slcloud-ab12\n")

    with pytest.raises(RuntimeError):
        DockerRunner(run=fake).labelled()


def test_remove():
    calls = []

    def fake(argv, **kw):
        calls.append((argv[1:], kw["timeout"]))
        return _cp(argv)

    assert DockerRunner(run=fake).remove("slcloud-ab12") is True
    assert calls == [(["kill", "slcloud-ab12"], 5), (["rm", "-f", "slcloud-ab12"], 10)]
    assert sum(t for _, t in calls) <= 15


@pytest.mark.parametrize("outcome", ["not-running", "timeout", "missing"])
def test_remove_after_failed_kill(outcome):
    calls = []

    def fake(argv, **kw):
        calls.append(argv[1])
        if argv[1] != "kill":
            return _cp(argv)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        if outcome == "missing":
            raise OSError(argv[0])
        return _cp(argv, 1, err="Error: can only kill running containers")

    assert DockerRunner(run=fake).remove("slcloud-ab12") is True
    assert calls == ["kill", "rm"]


def test_remove_missing_is_true():
    def fake(argv, **kw):
        return _cp(argv, 1, err="Error response from daemon: No such container: slcloud-ab12")

    assert DockerRunner(run=fake).remove("slcloud-ab12") is True


@pytest.mark.parametrize("outcome", ["fail", "timeout"])
def test_remove_failure_is_false(outcome):
    def fake(argv, **kw):
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(argv, 15)
        return _cp(argv, 1, err="permission denied")

    assert DockerRunner(run=fake).remove("slcloud-ab12") is False


_LABELS = {"slcloud.run": "t_1", "slcloud.worker": "3f2a"}


def test_process_runner_labelled_and_remove(tmp_path):
    r = ProcessRunner()
    assert r.machine() is None
    plain = r.start(Job("x", ["sleep", "30"], {}, str(tmp_path)))
    p = r.start(Job("x", ["sleep", "30"], {}, str(tmp_path), labels=dict(_LABELS)))
    try:
        [(name, run, worker)] = r.labelled()
        assert name.startswith("slcloud-") and (run, worker) == ("t_1", "3f2a")
        assert r.remove(name) is True
        assert p.wait().code != 0
        assert r.labelled() == [] and r.remove(name) is True
    finally:
        p.kill()
        plain.kill()
        plain.wait()


def test_process_runner_forgets_exited(tmp_path):
    r = ProcessRunner()
    p = r.start(Job("x", ["true"], {}, str(tmp_path), labels=dict(_LABELS)))
    p.wait()
    assert r.labelled() == []


def test_process_runner_removes_running_job(tmp_path):
    r, out = ProcessRunner(), []
    t = threading.Thread(target=lambda: out.append(
        r.run(Job("x", ["sleep", "30"], {}, str(tmp_path), labels=dict(_LABELS)))), daemon=True)
    t.start()
    _wait_for(r.labelled)
    assert r.remove(r.labelled()[0][0]) is True
    t.join(30)
    assert out and out[0].code != 0 and r.labelled() == []


def test_process_labelled_run_result_and_timeout(tmp_path):
    r = ProcessRunner()
    ok = r.run(Job("x", ["sh", "-c", "echo hi"], {}, str(tmp_path), labels=dict(_LABELS)))
    assert ok == JobResult(0, "hi\n", "", False)
    slow = r.run(Job("x", ["sleep", "5"], {}, str(tmp_path), timeout_s=1, labels=dict(_LABELS)))
    assert slow.timed_out and slow.code == -1 and r.labelled() == []


def test_process_labelled_timeout_with_grandchild(tmp_path):
    """Regression: the timeout waited for every holder of the output pipes, not just the job."""
    start = time.monotonic()
    r = ProcessRunner().run(Job("x", ["sh", "-c", "sleep 20 & wait"], {}, str(tmp_path), timeout_s=1,
                                labels=dict(_LABELS)))
    assert r.timed_out and time.monotonic() - start < 10


@pytest.mark.parametrize("finishes", [True, False])
def test_remove_waits_for_removal_in_progress(monkeypatch, finishes):
    now = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    inspects = []

    def fake(argv, **kw):
        if argv[1] == "rm":
            return _cp(argv, 1, err="Error response from daemon: removal of container "
                                    "slcloud-ab12 is already in progress")
        if argv[1] == "inspect":
            inspects.append(kw["timeout"])
            if finishes and len(inspects) == 3:
                return _cp(argv, 1, err="Error: No such object: slcloud-ab12")
        return _cp(argv)

    assert DockerRunner(run=fake).remove("slcloud-ab12") is finishes
    assert now[0] <= 15.001 and all(0 < t <= 15 for t in inspects)


# --- ProcessRunner ends the whole job, not only its first process ---
def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _reap(pid):
    """Test cleanup: end a grandchild this test started, if the runner left it behind."""
    if pid and _alive(pid):
        os.kill(pid, 9)


# The job's child, with its output redirected so it cannot hold the job's pipes open. Prints its pid.
_CHILD = "sleep 120 >/dev/null 2>&1 & echo $!"


@pytest.mark.parametrize("parent_exits", [False, True])
def test_process_remove_kills_grandchild(tmp_path, parent_exits):
    r, pid = ProcessRunner(), None
    script = _CHILD if parent_exits else _CHILD + "; wait"
    p = r.start(Job("x", ["sh", "-c", script], {}, str(tmp_path), labels=dict(_LABELS)))
    try:
        pid = int(next(p.lines()))
        if parent_exits:
            p.wait()
        [(name, _, _)] = r.labelled()
        assert r.remove(name) is True
        _wait_for(lambda: not _alive(pid))
        assert r.labelled() == []
    finally:
        p.kill()
        _reap(pid)


def test_process_handle_kill_kills_grandchild(tmp_path):
    pid = None
    p = ProcessRunner().start(Job("x", ["sh", "-c", _CHILD + "; wait"], {}, str(tmp_path)))
    try:
        pid = int(next(p.lines()))
        p.kill()
        assert p.wait().code != 0
        _wait_for(lambda: not _alive(pid))
    finally:
        p.kill()
        _reap(pid)


@pytest.mark.parametrize("labels", [{}, _LABELS])
def test_process_run_timeout_kills_grandchild(tmp_path, labels):
    pid = None
    try:
        r = ProcessRunner().run(Job("x", ["sh", "-c", _CHILD + "; wait"], {}, str(tmp_path), timeout_s=1,
                                    labels=dict(labels)))
        pid = int(r.stdout)
        assert r.timed_out
        _wait_for(lambda: not _alive(pid))
    finally:
        _reap(pid)


def test_process_finished_job_is_fine_to_end(tmp_path):
    r = ProcessRunner()
    p = r.start(Job("x", ["true"], {}, str(tmp_path), labels=dict(_LABELS)))
    name = next(iter(r._live))
    assert p.wait().code == 0
    p.kill()
    assert r.remove(name) is True and r.remove(name) is True and r.labelled() == []


def test_docker_cli_children_leave_the_workers_process_group(tmp_path):
    """Regression: a terminal Ctrl-C signalled the whole group and killed `docker run`, `rm` and the rest."""
    log, cli = tmp_path / "calls", tmp_path / "docker"
    cli.write_text(f"""#!{sys.executable}
import os, sys
verb = sys.argv[1]
with open({str(log)!r}, "a") as f:
    f.write(f"{{verb}} {{os.getpgrp()}}\\n")
if verb == "info":
    print("4 100")
elif verb == "ps":
    print("slcloud-a")
elif verb == "inspect":
    print('{{"slcloud.run": "t_1"}}')
elif verb == "run" and "-i" in sys.argv:
    sys.stdin.read()
""")
    cli.chmod(0o755)
    d = DockerRunner(docker_bin=str(cli))
    d.run(job(workdir=str(tmp_path)))
    p = d.start(job(workdir=str(tmp_path)))
    p.close_stdin()
    p.wait()
    p.kill()  # the handle's own `rm -f`
    d.machine()
    d.labelled()
    d.live_names()
    assert d.remove("slcloud-a") is True
    calls = [line.split() for line in log.read_text().splitlines()]
    assert {v for v, _ in calls} == {"run", "rm", "info", "ps", "inspect", "kill"}
    assert [v for v, group in calls if int(group) == os.getpgrp()] == []


# --- labelled: one ps and one inspect of everything it named ---
import json  # noqa: E402


def _runtime(containers, *, gone=(), prints_names=True, slash="/"):
    """A fake CLI over {name: labels}; `gone` names are listed by ps and no longer there for inspect."""
    calls = []

    def fake(argv, **kw):
        calls.append(argv[1:])
        if argv[1] == "ps":
            return _cp(argv, out="".join(f"{n}\n" for n in containers))
        fmt, names = argv[3], argv[4:]
        here = [n for n in names if n not in gone]
        lines = [(f"{slash}{n}\t" if "{{.Name}}" in fmt and prints_names else "") + json.dumps(containers[n])
                 for n in reversed(here)]  # not in the order asked
        missing = "".join(f"Error: No such object: {n}\n" for n in names if n in gone)
        return _cp(argv, 1 if missing else 0, "".join(f"{x}\n" for x in lines), missing)

    return fake, calls


def _runs(n):
    return {f"slcloud-{i}": {"slcloud.run": f"t_{i}", "slcloud.worker": f"w{i}"} for i in range(n)}


@pytest.mark.parametrize("slash", ["/", ""])  # Docker, Podman
def test_labelled_inspects_all_at_once(slash):
    fake, calls = _runtime(_runs(3), slash=slash)
    assert DockerRunner(run=fake).labelled() == [(f"slcloud-{i}", f"t_{i}", f"w{i}") for i in range(3)]
    assert [c[0] for c in calls] == ["ps", "inspect"]


def test_labelled_with_one_gone_keeps_the_others_without_asking_again():
    fake, calls = _runtime(_runs(3), gone={"slcloud-1"})
    assert DockerRunner(run=fake).labelled() == [("slcloud-0", "t_0", "w0"), ("slcloud-2", "t_2", "w2")]
    assert [c[0] for c in calls] == ["ps", "inspect", "inspect"] and calls[-1][-1] == "slcloud-1"


def test_labelled_asks_one_by_one_when_the_answer_cannot_be_matched():
    fake, calls = _runtime(_runs(3), prints_names=False)
    assert DockerRunner(run=fake).labelled() == [(f"slcloud-{i}", f"t_{i}", f"w{i}") for i in range(3)]
    assert [c[0] for c in calls] == ["ps", "inspect", "inspect", "inspect", "inspect"]


def test_labelled_with_nothing_inspects_nothing():
    fake, calls = _runtime({})
    assert DockerRunner(run=fake).labelled() == [] and [c[0] for c in calls] == ["ps"]


def test_labelled_names_a_bounded_number_in_each_inspect():
    fake, calls = _runtime(_runs(1001))
    assert len(DockerRunner(run=fake).labelled()) == 1001
    inspects = [c for c in calls if c[0] == "inspect"]
    assert len(inspects) == 11 and max(len(c[3:]) for c in inspects) == 100
