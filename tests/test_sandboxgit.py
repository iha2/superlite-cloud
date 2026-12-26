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


BB_TOKEN = "ATATTgood9012"


def bb_cred(email="ada@x.io"):
    return RunCred("bitbucket", BB_TOKEN, "bb", "Bee Bee", "x-bitbucket-api-token-auth", email)


def config_pairs(env):
    return {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
            for i in range(int(env["GIT_CONFIG_COUNT"]))}


def test_bitbucket_helper_scoped_to_host(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), BB_TOKEN)
    env = sandboxgit.git_env(bb_cred(), "Bee Bee", "ada@cloud.io", p)
    assert "credential.https://bitbucket.org.helper" in config_pairs(env)
    assert all(BB_TOKEN not in v for k, v in env.items() if k.startswith("GIT_CONFIG_VALUE"))
    ok = run_env(env, "credential", "fill", inp="protocol=https\nhost=bitbucket.org\n\n")
    assert "username=x-bitbucket-api-token-auth" in ok.stdout
    assert f"password={BB_TOKEN}" in ok.stdout
    for host in ("evil.example", "github.com"):
        r = run_env(env, "credential", "fill", inp=f"protocol=https\nhost={host}\n\n")
        assert BB_TOKEN not in r.stdout and BB_TOKEN not in r.stderr


def test_bitbucket_bkt_env(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), BB_TOKEN)
    env = sandboxgit.git_env(bb_cred(), "Bee Bee", "ada@cloud.io", p)
    assert env["BKT_HOST"] == "https://bitbucket.org"
    assert env["BKT_TOKEN"] == BB_TOKEN
    assert env["BKT_USERNAME"] == "ada@x.io"


def test_bitbucket_no_gh_token(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), BB_TOKEN)
    env = sandboxgit.git_env(bb_cred(), "Bee Bee", "ada@cloud.io", p)
    assert "GH_TOKEN" not in env


def test_bitbucket_no_bkt_username_without_email(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), BB_TOKEN)
    env = sandboxgit.git_env(bb_cred(email=None), "Bee Bee", "ada@cloud.io", p)
    assert "BKT_USERNAME" not in env
    assert env["BKT_HOST"] == "https://bitbucket.org"
    assert env["BKT_TOKEN"] == BB_TOKEN


def test_github_env_unchanged(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@cloud.io", p)
    assert set(env) == {"GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0",
                        "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1", "GIT_CONFIG_KEY_2",
                        "GIT_CONFIG_VALUE_2", "GIT_CONFIG_KEY_3", "GIT_CONFIG_VALUE_3",
                        "GH_TOKEN"}
    assert env["GIT_CONFIG_COUNT"] == "4"
    assert env["GIT_CONFIG_VALUE_0"] == "Octo Cat"
    assert (env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]) == ("credential.helper", "")
    assert env["GIT_CONFIG_KEY_2"] == "credential.https://github.com.helper"
    assert (env["GIT_CONFIG_KEY_3"], env["GIT_CONFIG_VALUE_3"]) == ("user.email", "ada@cloud.io")
    assert env["GH_TOKEN"] == TOKEN


def _worker_global(tmp_path, host):
    """A global git config whose helpers (generic and host-scoped) answer as the worker."""
    script = tmp_path / "worker-helper.sh"
    script.write_text("#!/bin/sh\ntest \"$1\" = get || exit 0\n"
                      "echo username=worker\necho password=WORKERTOKEN\n")
    script.chmod(0o755)
    cfg = tmp_path / "global.gitconfig"
    cfg.write_text(f'[credential]\n\thelper = "{script}"\n'
                   f'[credential "https://{host}"]\n\thelper = "{script}"\n')
    return str(cfg)


def test_member_helper_beats_inherited_github_helper(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", p)
    env["GIT_CONFIG_GLOBAL"] = _worker_global(tmp_path, "github.com")
    r = run_env(env, "credential", "fill", inp="protocol=https\nhost=github.com\n\n")
    assert f"password={TOKEN}" in r.stdout and "username=x-access-token" in r.stdout
    assert "WORKERTOKEN" not in r.stdout


def test_member_helper_beats_inherited_bitbucket_helper(tmp_path):
    p = sandboxgit.write_token_file(str(tmp_path), BB_TOKEN)
    env = sandboxgit.git_env(bb_cred(), "Bee Bee", "ada@cloud.io", p)
    env["GIT_CONFIG_GLOBAL"] = _worker_global(tmp_path, "bitbucket.org")
    r = run_env(env, "credential", "fill", inp="protocol=https\nhost=bitbucket.org\n\n")
    assert f"password={BB_TOKEN}" in r.stdout and "username=x-bitbucket-api-token-auth" in r.stdout
    assert "WORKERTOKEN" not in r.stdout


def test_push_url_names_the_repo_for_gh(tmp_path):
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", str(tmp_path / "t"), "https://github.com/o/r.git")
    assert env["GH_REPO"] == "o/r" and "BKT_REPO" not in env


def test_push_url_names_the_repo_for_bkt(tmp_path):
    bb = RunCred("bitbucket", TOKEN, "bb", "Bee", "x-bitbucket-api-token-auth", "ada@atlassian.io")
    env = sandboxgit.git_env(bb, "Bee", "ada@x.io", str(tmp_path / "t"), "https://bitbucket.org/ws/r.git")
    assert env["BKT_WORKSPACE"] == "ws" and env["BKT_REPO"] == "r" and "GH_REPO" not in env


def test_no_push_url_no_repo_vars(tmp_path):
    env = sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", str(tmp_path / "t"))
    assert not {"GH_REPO", "BKT_WORKSPACE", "BKT_REPO"} & set(env)
    pairs = {env[f"GIT_CONFIG_KEY_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert "remote.origin.pushurl" not in pairs


def test_bitbucket_env(tmp_path):
    bb = RunCred("bitbucket", TOKEN, "octo", "Octo Cat", "x-bitbucket-api-token-auth", "ada@x.io")
    p = sandboxgit.write_token_file(str(tmp_path), TOKEN)
    env = sandboxgit.git_env(bb, "Octo Cat", "ada@x.io", p)
    assert env["BITBUCKET_TOKEN"] == TOKEN and env["BITBUCKET_EMAIL"] == "ada@x.io"
    assert "BITBUCKET_TOKEN" not in sandboxgit.git_env(cred(), "Octo Cat", "ada@x.io", p)
