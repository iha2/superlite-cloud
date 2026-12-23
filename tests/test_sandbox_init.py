"""Real-container check that sandboxes get an init process. Slow: needs a container runtime."""
import os
import subprocess
import threading
import uuid

import pytest

from slcloud.sandbox import DockerRunner, Job

# PID 1 (or the init's child) becomes `sleep`, which never waits for a child, like a real agent.
# A shell there would reap the orphans itself and hide a missing --init.
# 20 processes are orphaned; each is then looked up by pid: live, zombie or gone.
SCRIPT = r"""
(
  pids=; i=0
  while [ $i -lt 20 ]; do
    pids="$pids $(sh -c '/bin/sleep 0.2 >/dev/null 2>&1 & echo $!')"; i=$((i+1))
  done
  end=$(($(date +%s)+10)); settling=
  while :; do
    live=0; zombies=0
    for p in $pids; do
      s=; { read -r s < /proc/$p/stat; } 2>/dev/null
      case $s in
        '') ;;
        *') Z '*) zombies=$((zombies+1)) ;;
        *) live=$((live+1)) ;;
      esac
    done
    [ $((live+zombies)) -eq 0 ] && break
    # all have exited: give an init a moment to reap them
    if [ $live -eq 0 ] && [ -z "$settling" ]; then settling=1; end=$(($(date +%s)+2)); fi
    [ $(date +%s) -ge $end ] && break
    /bin/sleep 0.1
  done
  echo orphans=$i live=$live zombies=$zombies
) &
exec /bin/sleep 60
"""


def _sandbox(tmp_path, command):
    """(docker_bin, name, argv) of a sandbox running `command`; skips without a runtime."""
    runner = DockerRunner()  # honours SLCLOUD_DOCKER_BIN
    try:
        up = subprocess.run([runner.docker_bin, "info"], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("no container runtime")
    if up.returncode != 0:
        pytest.skip("no container runtime")
    image = os.environ.get("SLCLOUD_TEST_IMAGE", "busybox")
    name = f"init-test-{uuid.uuid4().hex[:12]}"
    argv = runner.argv(Job(image, command, {}, str(tmp_path)))
    argv[2:2] = ["--name", name]
    return runner.docker_bin, name, argv


def _remove(docker_bin, name):
    # kill first: `rm -f` alone can wait 10 s for a PID 1 that ignores SIGTERM
    for args in (["kill", name], ["rm", "-f", name]):
        subprocess.run([docker_bin, *args], capture_output=True, timeout=30)


@pytest.mark.slow
@pytest.mark.parametrize("init,zombies", [(True, 0), (False, 20)], ids=["init", "no-init"])
def test_init_reaps_orphans(tmp_path, init, zombies):
    docker_bin, name, argv = _sandbox(tmp_path, ["sh", "-c", SCRIPT])
    if not init:  # the control: proves the script sees zombies when nothing reaps them
        argv.remove("--init")
    line: list[str] = []
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    reader = threading.Thread(target=lambda: line.append(p.stdout.readline()), daemon=True)
    try:
        reader.start()
        reader.join(90)
    finally:
        _remove(docker_bin, name)
        p.kill()
        _, err = p.communicate(timeout=30)
    assert line and line[0].split() == ["orphans=20", "live=0", f"zombies={zombies}"], (line, err)


@pytest.mark.slow
def test_init_passes_exit_code_through(tmp_path):
    docker_bin, name, argv = _sandbox(tmp_path, ["sh", "-c", "exit 7"])
    assert "--init" in argv
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=90)
    finally:
        _remove(docker_bin, name)
    assert p.returncode == 7, p.stderr
