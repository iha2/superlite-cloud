"""Build slcloud.db with origin/main's own code (not this branch). Kept for reproducibility; not a test.

    git worktree add <scratch>/main origin/main
    PYTHONPATH=<scratch>/main/src <venv>/python tests/fixtures/main_db/make_fixture.py <out_dir>

Uses main's CLI (init, invite, token create), REST API (submit, cancel, webhooks), Store, Vault,
accounts and members; states main has no API for are reached with main's Engine.claim/transition.
"""
import dataclasses
import io
import json
import os
import sqlite3
import sys
import time

from fastapi.testclient import TestClient

import slcloud
from slcloud import accounts, cli, filestore, members
from slcloud import app as slapp
from slcloud.config import load_settings
from slcloud.engine import Engine
from slcloud.gitops import HandBack
from slcloud.store import Store
from slcloud.vault import Vault

assert "/main/src/" in slcloud.__file__, slcloud.__file__  # must be main's code
OUT = os.path.abspath(sys.argv[1])
MASTER = "main-fixture-master-key-0123456789"
PW = "correct horse battery"
data = os.path.join(OUT, "data")
os.makedirs(data, exist_ok=True)
ENV = {"SLCLOUD_DATA": data, "SLCLOUD_MASTER_KEY": MASTER, "SLCLOUD_SANDBOX": "process"}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(argv), env=ENV, out=out, err=err, server_running=lambda: False)
    assert code == 0, (argv, err.getvalue())
    return out.getvalue()


def field(text, key):
    return next(line.split(": ", 1)[1] for line in text.splitlines() if line.startswith(key + ": "))


creds = {}
# workspace acme: admin ada (email, password), member bob (no email, token only), member cara (email, token)
o = run("init", "acme", "--member", "ada")
creds["ada_token"] = field(o, "token")
settings = load_settings(ENV)
store = Store(settings.db_path)
accounts.redeem(store, field(o, "invite"), PW, time.time())
run("invite", "ada", "--email", "ada@example.com", "--workspace", "acme")  # sets the email; leaves an invite
acme = store.query("SELECT id FROM workspaces WHERE name='acme'")[0]["id"]
creds["cara_token"] = run("token", "create", "acme", "member", "--member", "cara",
                          "--email", "cara@example.com").strip()
bob = members.create_member(store, acme, "bob", None, "member")  # main's CLI requires --email; Store API does not
from slcloud import auth  # noqa: E402
creds["bob_token"] = auth.create_token(store, acme, "member", bob, "laptop")
creds["bob_invite"] = field(run("invite", "bob", "--workspace", "acme"), "invite")
# workspace beta: admin dan, never enrolled
o = run("init", "beta", "--member", "dan")
creds["dan_token"] = field(o, "token")

Vault(store, MASTER).set(acme, "anthropic", "sk-ant-oldkey-9876")

app = slapp.build(settings)
eng = Engine(store)
c = TestClient(app)


def submit(token, repo, prompt, name, orchestrator="ai"):
    r = c.post("/api/tasks", headers={"Authorization": f"Bearer {token}"},
               json={"repo": repo, "prompt": prompt, "name": name, "base": "main", "orchestrator": orchestrator})
    assert r.status_code == 200, r.text
    return r.json()["id"]


A = creds["ada_token"]
r = c.post("/api/webhooks", headers={"Authorization": f"Bearer {A}"},
           json={"url": "https://hooks.example.com/sl", "secret": "whsec"})
assert r.status_code == 200, r.text

ids = {}
# each state is reached one run at a time: claim() takes the oldest queued run
ids["running"] = submit(A, "https://github.com/acme/web.git", "fix login", "run_running")
assert eng.claim().id == ids["running"]

ids["plan"] = submit(A, "https://github.com/acme/web.git", "plan the cache", "wait_plan")
assert eng.claim().id == ids["plan"]
eng.transition(ids["plan"], "waiting", session="s_plan", plan="Plan ready. Reply approve to start",
               waiting_on="plan", dir="/old/work/" + ids["plan"])

ids["question"] = submit(A, "git@github.com:acme/api.git", "ask which page", "wait_question", "human")
assert eng.claim().id == ids["question"]
eng.transition(ids["question"], "waiting", session="s_q", waiting_on="question",
               dir="/old/work/" + ids["question"])

ids["pushed"] = submit(A, "https://github.com/acme/web", "add readme", "done_pushed")
assert eng.claim().id == ids["pushed"]
eng.transition(ids["pushed"], "done", result=dataclasses.asdict(HandBack(
    "superlite/sessions/done-pushed", "a" * 40, True, None, "git fetch origin superlite/sessions/done-pushed")))
filestore.set_gate(store, ids["pushed"], "superlite/sessions/done-pushed", "a" * 40, True, [], "")

ids["bundle"] = submit(creds["cara_token"], "git@github.com:acme/api", "tidy api", "done_bundle")
assert eng.claim().id == ids["bundle"]
bpath = os.path.join(data, "bundles", ids["bundle"] + ".bundle")
eng.transition(ids["bundle"], "done", result=dataclasses.asdict(HandBack(
    "superlite/sessions/done-bundle", "b" * 40, False, bpath, f"git fetch {bpath}")))

ids["failed"] = submit(A, "https://github.com/acme/web.git", "break it", "run_failed")
assert eng.claim().id == ids["failed"]
eng.transition(ids["failed"], "failed", error="RuntimeError: boom")

ids["cancelled"] = submit(A, "https://github.com/acme/web.git", "never mind", "run_cancelled")
assert c.post(f"/api/tasks/{ids['cancelled']}/cancel",
              headers={"Authorization": f"Bearer {A}"}).status_code == 200

ids["beta_done"] = submit(creds["dan_token"], "git@github.com:beta/core.git", "beta work", "beta_done")
assert eng.claim().id == ids["beta_done"]
eng.transition(ids["beta_done"], "failed", error="no key")

# the only queued run left: bob's, and bob has no email
ids["queued"] = submit(creds["bob_token"], "https://github.com/acme/web.git", "queue me", "run_queued")

c.close()
for s in (store, app.state.store):
    s._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    s._db.close()
db = sqlite3.connect(settings.db_path)
db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
db.close()
with open(os.path.join(OUT, "master_key"), "w") as f:
    f.write(MASTER + "\n")
with open(os.path.join(OUT, "fixture.json"), "w") as f:
    json.dump({"workspaces": {"acme": acme}, "tasks": ids, "creds": creds, "password": PW}, f, indent=1)
print("ok", settings.db_path)
