"""Command-line entry point."""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from datetime import datetime, timezone

from slcloud import learning
from slcloud.connect import AGENTS, connect_command
from slcloud.errors import Conflict, HandleTaken, Rejected

USAGE = ("usage: slcloud init [name] --member H [--email E]|operator add <handle>|token create <ws> <role> --member H [--email E]|member list|rename|email|role"
         "|invite H [--email E]|backup FILE|restore FILE|key set <provider>|connect <agent>|sync|serve|worker"
         "|git-token set <host> [--email E]|list|remove <host>")


def _http(method: str, url: str, token: str, body: dict | None):
    import httpx

    r = httpx.request(method, url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    try:
        data = r.json()
    except ValueError:
        data = {}
    return r.status_code, data


def _state_path(env: dict) -> str:
    return os.path.join(env.get("HOME") or os.path.expanduser("~"), ".config", "slcloud", "sync.json")


def _load_state(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(path: str, state: dict) -> None:
    # write a temp file then rename: a torn write must never wipe every URL's offset
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _client(env: dict, err) -> tuple[str, str] | None:
    url, token = env.get("SLCLOUD_URL", ""), env.get("SLCLOUD_TOKEN", "")
    if not url or not token:
        err.write("set SLCLOUD_URL and SLCLOUD_TOKEN\n")
        return None
    return url.rstrip("/"), token


def _sync(env, http, out, err) -> int:
    c = _client(env, err)
    if not c:
        return 1
    url, token = c
    home = env.get("HOME") or os.path.expanduser("~")
    outbox = env.get("SLCLOUD_OUTBOX") or os.path.join(home, ".superlite", "learning", "outbox.jsonl")
    path = _state_path(env)
    state = _load_state(path)
    rows, new_offset = learning.outbox_rows(outbox, int(state.get(url, 0)))
    good = []
    for r in rows:
        try:
            learning.accept_row(r)
        except (Rejected, ValueError):
            continue  # never log row content
        good.append(r)
    skipped = len(rows) - len(good)
    if skipped:
        err.write(f"skipped {skipped} rows with fields not allowed\n")
    rows = good
    if not rows:
        if skipped:
            state[url] = new_offset
            _save_state(path, state)
        out.write("nothing to sync\n")
        return 0
    status, _ = http("POST", f"{url}/api/learn/rows", token, {"rows": rows})
    if status != 200:
        err.write(f"sync failed: HTTP {status}\n")
        return 1
    state[url] = new_offset
    _save_state(path, state)
    out.write(f"synced {len(rows)} rows\n")
    return 0


def _key_set(provider, env, http, stdin, out, err) -> int:
    c = _client(env, err)
    if not c:
        return 1
    url, token = c
    key = stdin.read().strip()
    if not key:
        err.write("no key on stdin\n")
        return 1
    status, data = http("PUT", f"{url}/api/keys/{provider}", token, {"key": key})
    if status != 200:
        err.write(f"key not stored: HTTP {status}\n")
        return 1
    if not data.get("works") or not data.get("last4"):
        why = str(data.get("message") or "").strip()
        err.write(f"{provider} key rejected by provider; nothing stored" + (f" ({why})" if why else "") + "\n")
        return 1
    out.write(f"{provider} key ending {data.get('last4')} stored; works: {data.get('works')}\n")
    return 0


def _masked(text: str, secrets: list[str]) -> str:
    from slcloud.vault import mask  # lazy: keeps the crypto import off the other commands

    return mask(text, secrets)


def _git_set(host, email, env, http, stdin, out, err) -> int:
    c = _client(env, err)
    if not c:
        return 1
    url, token = c
    git_token = stdin.read().strip()
    if not git_token:
        err.write("no token on stdin\n")
        return 1
    body = {"token": git_token} if email is None else {"token": git_token, "email": email}
    status, data = http("PUT", f"{url}/api/git-hosts/{host}", token, body)
    secrets = [git_token, token]
    data = data if isinstance(data, dict) else {}
    if status == 200 and data.get("works"):
        out.write(_masked(f"{host}: saved (…{data.get('last4')}, login {data.get('login')})\n", secrets))
        return 0
    if data.get("works") is False:
        err.write(_masked(f"rejected: {data.get('message') or host + ' rejected the token'}\n", secrets))
        return 1
    if status in (401, 403):
        err.write(_masked(f"not saved: HTTP {status} from SLCLOUD_URL\n", secrets))
        return 1
    err.write(_masked(f"{host}: not saved (HTTP {status})\n", secrets))
    return 1


def _git_list(env, http, out, err) -> int:
    c = _client(env, err)
    if not c:
        return 1
    url, token = c
    status, data = http("GET", f"{url}/api/git-hosts", token, None)
    if status != 200 or not isinstance(data, list):
        err.write(_masked(f"list failed: HTTP {status}\n", [token]))
        return 1
    if not data:
        out.write("no git hosts connected\n")
        return 0
    for r in data:
        line = f"{r.get('host')}  {r.get('login')}  …{r.get('last4')}  {r.get('source')}  {r.get('expires_at') or '-'}\n"
        out.write(_masked(line, [token]))
    return 0


def _git_remove(host, env, http, out, err) -> int:
    c = _client(env, err)
    if not c:
        return 1
    url, token = c
    status, _ = http("DELETE", f"{url}/api/git-hosts/{host}", token, None)
    if status == 200:
        out.write(f"{host}: removed\n")
        return 0
    if status == 404:
        err.write(f"{host}: not connected\n")
        return 1
    err.write(_masked(f"{host}: not removed (HTTP {status})\n", [token]))
    return 1


def _git_token(args: list[str], env, http, stdin, out, err) -> int:
    from slcloud.githosts import HOSTS  # lazy: keeps the vault and crypto imports off the other commands

    sub, rest = (args[0] if args else ""), args[1:]
    if sub == "list" and not rest:
        return _git_list(env, http, out, err)
    if sub in ("set", "remove"):
        parsed = _opts(rest, ("email",) if sub == "set" else ())
        if parsed is None or len(parsed[0]) != 1:
            return _usage(err)
        host, email = parsed[0][0], parsed[1].get("email")
        if host not in HOSTS:
            err.write(f"unsupported host: {host}\n")
            return 1
        if sub == "remove":
            return _git_remove(host, env, http, out, err)
        if host == "bitbucket" and not email:
            err.write("git-token set bitbucket needs --email <atlassian email>\n")
            return 2
        if host != "bitbucket" and email is not None:
            err.write("--email is only for bitbucket\n")
            return 2
        return _git_set(host, email, env, http, stdin, out, err)
    return _usage(err)


def _opts(args: list[str], allowed: tuple[str, ...]) -> tuple[list[str], dict] | None:
    pos, opts, i = [], {}, 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            if a[2:] not in allowed or i + 1 >= len(args) or a[2:] in opts:
                return None
            opts[a[2:]] = args[i + 1]
            i += 2
        else:
            pos.append(a)
            i += 1
    return pos, opts


def _db_path(env) -> str:
    return f"{env.get('SLCLOUD_DATA', '/data')}/slcloud.db"


def _port_open(host: str = "127.0.0.1", port: int = 8787) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _workspace(store, ref: str | None) -> str | None:
    if ref:
        rows = store.query("SELECT id FROM workspaces WHERE id=? OR name=?", (ref, ref))
    else:
        rows = store.query("SELECT id FROM workspaces")
    return rows[0]["id"] if len(rows) == 1 else None


def _operator_bootstrap(store, handle: str) -> bool:
    """Bootstrap one eligible existing admin, atomically with invite invalidation and audit."""
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            if db.execute("SELECT 1 FROM operators LIMIT 1").fetchone():
                db.rollback()
                return False
            member = db.execute(
                "SELECT m.id FROM members m JOIN workspaces w ON w.id=m.workspace "
                "WHERE m.handle=? AND m.role='admin' AND m.password IS NOT NULL AND m.password<>'' "
                "AND m.locked=0 AND COALESCE(m.removed,0)=0 AND w.deleted_at IS NULL", (handle,)).fetchone()
            if member is None:
                db.rollback()
                return False
            mid = member["id"]
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            db.execute("DELETE FROM invites WHERE member=?", (mid,))
            db.execute("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (mid, mid, now))
            db.execute("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                       (now, mid, None, "operator.bootstrap", mid, "local CLI"))
            db.commit()
            return True
        except BaseException:
            db.rollback()
            raise


def _admin(argv: list[str], env, out, err, server_running, stdin=None) -> int:
    from slcloud import accounts, app, auth, backup, members
    from slcloud.config import load_settings
    from slcloud.store import Store

    cmd, rest = argv[0], argv[1:]
    if cmd == "operator":  # `operator add <handle>` makes the first operator; `bootstrap` is an alias
        if len(rest) != 2 or rest[0] not in ("add", "bootstrap") or rest[1].startswith("--"):
            return _usage(err)
        if not os.path.isfile(_db_path(env)):
            err.write("database not found\n")
            return 2
        store = Store(_db_path(env))
        try:
            if not _operator_bootstrap(store, rest[1]):
                err.write(f"{rest[0]} refused: an operator exists or the member is not an active enrolled admin\n")
                return 2
        finally:
            store._db.close()
        out.write("operator added\n" if rest[0] == "add" else "operator bootstrapped\n")
        return 0
    if cmd == "backup" or cmd == "restore":
        if len(rest) != 1:
            return _usage(err)
        db = _db_path(env)
        try:
            if cmd == "backup":
                backup.backup(db, rest[0])
                out.write("backup written\n")
            else:
                backup.restore(db, rest[0], server_running)
                out.write("restored\n")
        except backup.Refused as e:
            err.write(f"refused: {e}\n")
            return 2
        return 0
    if cmd == "init":
        o = _opts(rest, ("member", "email"))
        if o is None or len(o[0]) > 1:
            return _usage(err)
        settings = load_settings(dict(env))
        email = o[1].get("email")  # optional, never prompted for: scripts under `exec` must not hang
        name = o[0][0] if o[0] else "team"
        if email is not None:
            # checked before anything is created, so a bad email leaves no workspace behind
            try:
                email = members._email(email)
            except ValueError:
                err.write("invalid email\n")
                return 2
            if os.path.isfile(settings.db_path) and Store(settings.db_path).query(
                    "SELECT 1 FROM members WHERE email=?", (email,)):
                err.write("email already in use\n")
                return 2
        try:
            token, invite = app.init_workspace(settings, name, member=o[1].get("member"))
        except HandleTaken:
            err.write("handle taken\n")
            return 2
        except Conflict:
            err.write("workspace exists\n")
            return 2
        except app.BadWorkspaceName as e:
            err.write(f"invalid workspace name: {e}\n")
            return 2
        except ValueError as e:
            err.write(f"invalid member: {e}\n")
            return 2
        if email is not None:
            st = Store(settings.db_path)
            rows = st.query("SELECT member FROM tokens WHERE hash=?", (auth._hash(token),))
            if rows:
                members.set_email(st, rows[0]["member"], email)
        else:
            err.write("no --email: the admin cannot start runs until an email is set "
                      "(slcloud member email H E)\n")
        out.write(f"token: {token}\ninvite: {invite}\n")
        return 0
    if cmd == "token":
        o = _opts(rest[1:], ("member", "email"))
        if rest[:1] != ["create"] or o is None or len(o[0]) != 2 or "member" not in o[1]:
            return _usage(err)
        ref, role = o[0]
        store = Store(_db_path(env))
        handle, email = o[1]["member"], o[1].get("email")
        if role not in auth.ROLES:
            err.write(f"role must be one of {', '.join(auth.ROLES)}\n")
            return 2
        ws = _workspace(store, ref)
        if ws is None:
            err.write("no such workspace\n")
            return 2
        m = members.member_by_handle(store, ws, handle)
        if m is not None:
            if m.get("removed"):
                err.write("no such member\n")
                return 2
            if m["role"] != role:
                err.write(f"{handle} is {m['role']}, not {role}\n")
                return 2
            mid = m["id"]
        else:
            if not email:
                err.write(f"{handle} is new: pass --email\n")
                return 2
            try:
                mid = members.create_member(store, ws, handle, email, role)
            except HandleTaken:
                err.write("handle taken\n")
                return 2
        out.write(auth.create_token(store, ws, role, mid) + "\n")
        return 0
    if cmd == "member":
        sub = rest[:1]
        o = _opts(rest[1:], ("workspace",))
        if not sub or o is None or sub[0] not in ("list", "rename", "email", "role"):
            return _usage(err)
        need = 0 if sub[0] == "list" else 2
        if len(o[0]) != need:
            return _usage(err)
        store = Store(_db_path(env))
        ws = _workspace(store, o[1].get("workspace"))
        if ws is None:
            err.write("pass --workspace\n")
            return 2
        if sub[0] == "list":
            for m in members.list_members(store, ws):
                out.write(f"{m['handle']}  {m['email'] or '-'}  {m['role']}\n")
            return 0
        m = members.member_by_handle(store, ws, o[0][0])
        if m is None:
            err.write("no such member\n")
            return 2
        try:
            {"rename": members.rename, "email": members.set_email, "role": members.set_role}[sub[0]](
                store, m["id"], o[0][1])
        except ValueError as e:
            err.write(f"error: {e}\n")
            return 2
        return 0
    if cmd == "invite":
        o = _opts(rest, ("email", "workspace"))
        if o is None or len(o[0]) != 1:
            return _usage(err)
        store = Store(_db_path(env))
        ws = _workspace(store, o[1].get("workspace"))
        m = members.member_by_handle(store, ws, o[0][0]) if ws else None
        if m is None or m.get("removed"):
            err.write("no such member\n")
            return 2
        if o[1].get("email"):
            members.set_email(store, m["id"], o[1]["email"])
        out.write(f"invite: {accounts.create_invite(store, m['id'], time.time())}\n")
        return 0
    return _usage(err)


def _usage(err) -> int:
    err.write(USAGE + "\n")
    return 2


_HELD: list = []  # shared maintenance locks: kept open for the life of the process


def _server(cmd: list[str], env, out) -> int:
    from slcloud import app, backup
    from slcloud.config import load_settings

    settings = load_settings(dict(env))
    os.makedirs(settings.data_dir, exist_ok=True)
    try:
        _HELD.append(backup.hold_shared(settings.db_path))  # restore refuses while this runs
    except backup.Refused as e:
        sys.stderr.write(f"refused: {e}\n")
        return 2
    if cmd[0] == "serve":
        import uvicorn

        uvicorn.run(app.build(settings), host="0.0.0.0", port=8787)
        return 0
    app.run_worker(settings)
    return 0


def main(argv=None, *, http=None, env=None, stdin=None, out=None, err=None, server_running=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    stdin, out, err = stdin or sys.stdin, out or sys.stdout, err or sys.stderr
    http = http or _http
    cmd = argv[0] if argv else ""
    try:
        if cmd == "connect" and len(argv) == 2 and argv[1] in AGENTS:
            c = _client(env, err)
            if not c:
                return 1
            out.write(connect_command(argv[1], c[0], c[1]) + "\n")
            return 0
        if cmd == "sync" and len(argv) == 1:
            return _sync(env, http, out, err)
        if cmd == "key" and len(argv) == 3 and argv[1] == "set":
            return _key_set(argv[2], env, http, stdin, out, err)
        if cmd == "git-token":
            return _git_token(argv[1:], env, http, stdin, out, err)
        if cmd in ("init", "operator", "member", "invite", "backup", "restore") or (cmd == "token" and argv[1:2] == ["create"]):
            return _admin(argv, env, out, err, server_running or _port_open, stdin)
        if cmd in ("serve", "worker") and len(argv) == 1:
            return _server(argv, env, out)
    except Exception as e:  # never echo secrets: report the type only
        err.write(f"error: {type(e).__name__}\n")
        return 1
    err.write(USAGE + "\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
