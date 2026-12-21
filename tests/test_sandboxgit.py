import os
import stat
import subprocess

from slcloud import sandboxgit
from slcloud.githost_types import RunCred

TOKEN = "ghp_good1234"


def cred():
    return RunCred("github", TOKEN, "octo", "Octo Cat", "x-access-token", "ada@x.io")


def run_env(env, *args, cwd=None, inp=None):
    full = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null", **env}
    return subprocess.run(["git", *args], env=full, cwd=cwd, input=inp, text=True,
                          capture_output=True)


def test_no_cred_identity_only():
    assert sandboxgit.git_env(None, "ada", "ada@x.io", None) == {
        "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "ada",
        "GIT_CONFIG_KEY_1": "user.email", "GIT_CONFIG_VALUE_1": "ada@x.io"}


def test_token_file_mode_0400(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    assert p == str(tmp_path / "git-token")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o400
    assert open(p).read() == TOKEN
    sandboxgit.write_token_file(str(tmp_path), "ghp_other5678")  # replaces a read-only file
    assert open(p).read() == "ghp_other5678"


def test_credential_fill_reads_file(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", p)
    r = run_env(env, "credential", "fill", inp="protocol=https\nhost=github.com\n\n")
    assert "username=x-access-token" in r.stdout and f"password={TOKEN}" in r.stdout


def test_helper_scoped_to_host(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", p)
    r = run_env(env, "credential", "fill", inp="protocol=https\nhost=evil.example\n\n")
    assert TOKEN not in r.stdout and TOKEN not in r.stderr


def test_token_only_in_gh_token(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", p, "https://github.com/o/r.git")
    assert env["GH_TOKEN"] == TOKEN
    assert [k for k, v in env.items() if TOKEN in v] == ["GH_TOKEN"]


def test_commit_works_with_identity(tmp_path):
    env = sandboxgit.git_env(None, "Ada L", "ada@x.io", None)
    assert run_env(env, "init", "-q", cwd=tmp_path).returncode == 0
    (tmp_path / "f").write_text("x")
    run_env(env, "add", "f", cwd=tmp_path)
    r = run_env(env, "commit", "-qm", "m", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    log = run_env(env, "log", "-1", "--format=%an <%ae>", cwd=tmp_path).stdout.strip()
    assert log == "Ada L <ada@x.io>"


def test_push_url_sets_origin_pushurl(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", p, "https://github.com/o/r.git")
    pairs = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
             for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert pairs["remote.origin.pushurl"] == "https://github.com/o/r.git"
    assert run_env(env, "init", "-q", cwd=tmp_path).returncode == 0
    run_env(env, "remote", "add", "origin", "https://github.com/o/r", cwd=tmp_path)
    assert run_env(env, "remote", "get-url", "--push", "origin",
                   cwd=tmp_path).stdout.strip() == "https://github.com/o/r.git"
