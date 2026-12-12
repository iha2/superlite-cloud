"""PR #10 round 5, group A: the upgrade path (repo list backfill, init --email)."""
import io

from test_worker import env, submit  # noqa: F401 - the worker test setup (fixture `env`)

from slcloud import cli, migrate, worker
from slcloud.store import Store


def _upgrade(env):
    """Make the fixture's database look like one from before the repo list existed, then migrate it."""
    env.store.exec("DROP TABLE repos")
    env.store.exec("DELETE FROM meta WHERE k='backfill.repos'")
    version = env.store.query("SELECT v FROM meta WHERE k='version'")[0]["v"]
    return migrate.apply(env.store, env.deps.settings.data_dir, version)


def test_upgrade_backfills_repo_list_so_waiting_run_resumes_and_submit_works(env):
    t = submit(env, "plan the thing")
    assert worker.run_task(t, env.deps).status == "waiting"
    env.store.exec("INSERT INTO tasks(id,workspace,repo,status,owner,name) VALUES('t_bad','w1','/not/a/url',"
                   "'done',?,'x')", (env.chris,))
    env.store.exec("INSERT INTO tasks(id,workspace,repo,status,owner,name) VALUES('t_w2','w2',"
                   "'https://github.com/acme/api.git','done',?,'y')", (env.chris,))
    assert "backfill.repos" in _upgrade(env)
    rows = env.store.query("SELECT workspace, url, default_branch, read_ok, push_ok, error FROM repos "
                           "ORDER BY workspace, url")
    assert [(r["workspace"], r["url"]) for r in rows] == [
        ("w1", env.remote), ("w2", "https://github.com/acme/api")]
    assert all(r["default_branch"] is None and r["read_ok"] is None and r["error"] is None for r in rows)
    env.eng.respond("w1", t.id, "approve")
    r2 = worker.run_task(env.eng.claim(), env.deps)
    assert r2.status == "done", r2.error
    assert worker.run_task(submit(env, "Fix the login redirect"), env.deps).status == "done"
    version = env.store.query("SELECT v FROM meta WHERE k='version'")[0]["v"]
    assert migrate.apply(env.store, env.deps.settings.data_dir, version) == []


def test_backfill_leaves_curated_repo_lists_alone(env):
    t = submit(env, "Fix the login redirect")
    assert worker.run_task(t, env.deps).status == "done"
    env.store.exec("DELETE FROM repos")
    env.store.exec("INSERT INTO repos(workspace,url,name) VALUES('w1','https://github.com/acme/other','other')")
    env.store.exec("DELETE FROM meta WHERE k='backfill.repos'")
    version = env.store.query("SELECT v FROM meta WHERE k='version'")[0]["v"]
    assert "backfill.repos" not in migrate.apply(env.store, env.deps.settings.data_dir, version)
    assert [r["url"] for r in env.store.query("SELECT url FROM repos")] == ["https://github.com/acme/other"]


def _init(tmp_path, *argv, stdin=None):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["init", *argv], env={"SLCLOUD_DATA": str(tmp_path), "SLCLOUD_MASTER_KEY": "k"},
                    stdin=stdin, out=out, err=err, server_running=lambda: False)
    return code, out.getvalue(), err.getvalue()


class _Tty(io.StringIO):
    def isatty(self):
        return True


def test_init_stores_admin_email(tmp_path):
    code, out, err = _init(tmp_path, "acme", "--member", "chris", "--email", "Chris@Example.com")
    assert code == 0 and out.startswith("token: "), err
    st = Store(str(tmp_path / "slcloud.db"))
    assert st.query("SELECT email FROM members WHERE handle='chris'")[0]["email"] == "chris@example.com"


def test_init_never_prompts_on_a_tty(tmp_path):
    """Scripts under `docker compose exec` have a TTY: init must not wait for input. --email is optional:
    without it, a warning on stderr only, and stdout is the usual token and invite."""
    tty = _Tty("pat@example.com\n")
    code, out, err = _init(tmp_path, "b", "--member", "pat", stdin=tty)
    assert code == 0 and tty.tell() == 0  # nothing read
    assert out.startswith("token: ") and "\ninvite: " in out and "email" not in out
    assert "no --email" in err and "admin email" not in err
    st = Store(str(tmp_path / "slcloud.db"))
    assert st.query("SELECT email FROM members WHERE handle='pat'")[0]["email"] is None


def test_init_workspace_name_is_unique_and_slash_free(tmp_path):
    assert _init(tmp_path, "acme", "--member", "chris")[0] == 0
    code, out, err = _init(tmp_path, "ACME", "--member", "pat")
    assert code == 2 and out == "" and "workspace exists" in err
    code, out, err = _init(tmp_path, "a/b", "--member", "pat")
    assert code == 2 and out == "" and "/" in err
    st = Store(str(tmp_path / "slcloud.db"))
    assert [r["name"] for r in st.query("SELECT name FROM workspaces")] == ["acme"]
    assert [r["handle"] for r in st.query("SELECT handle FROM members")] == ["chris"]


def test_init_rejects_bad_or_taken_email_before_creating_anything(tmp_path):
    assert _init(tmp_path, "acme", "--member", "chris", "--email", "c@example.com")[0] == 0
    for email in ("nope", "c@example.com"):
        code, out, err = _init(tmp_path, "other", "--member", "pat", "--email", email)
        assert code == 2 and out == "" and "email" in err
    st = Store(str(tmp_path / "slcloud.db"))
    assert [r["handle"] for r in st.query("SELECT handle FROM members")] == ["chris"]
