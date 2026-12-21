import pytest

from slcloud.sandbox import DockerRunner, Job, ProcessRunner, get_runner


def _job():
    return Job(image="img", command=["true"], env={}, workdir="/w")


def test_no_network_flag_by_default():
    assert "--network" not in DockerRunner().argv(_job())


def test_network_before_image():
    a = DockerRunner(network="slcloud-sandbox").argv(_job())
    i = a.index("--network")
    assert a[i + 1] == "slcloud-sandbox" and i < a.index("img")


@pytest.mark.parametrize("bad", ["a b", "x;y", "a/b", "n\n", "--rm", "-v"])
def test_bad_network(bad):
    with pytest.raises(ValueError):
        DockerRunner(network=bad).argv(_job())


class _P:
    stdin = stdout = stderr = None
    def kill(self): pass
    def wait(self): return 0


def test_proc_name_and_on_name():
    seen, argvs = [], []
    r = DockerRunner(popen=lambda argv, **kw: argvs.append(argv) or _P())
    p = r.start(_job(), on_name=seen.append)
    assert p.name == seen[0] and p.name.startswith("slcloud-") and len(p.name) == len("slcloud-") + 12
    assert argvs[0][argvs[0].index("--name") + 1] == p.name


def test_run_on_name():
    seen, argvs = [], []
    class R:
        returncode, stdout, stderr = 0, "", ""
    r = DockerRunner(run=lambda argv, **kw: argvs.append(argv) or R())
    r.run(_job(), on_name=seen.append)
    assert argvs[0][argvs[0].index("--name") + 1] == seen[0]


def test_process_proc_name_none(tmp_path):
    p = ProcessRunner().start(Job(image="", command=["true"], env={}, workdir=str(tmp_path)))
    p.wait()
    assert p.name is None


def test_get_runner_network():
    assert get_runner("docker", network="n").network == "n"
