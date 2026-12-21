"""Task state engine."""

from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone

from . import names, repos
from .adapters import get_adapter
from .errors import BadTransition, Conflict, NotFound
from .store import Store

ALLOWED = {
    "queued": {"running", "cancelled"},
    "running": {"waiting", "done", "failed", "cancelled"},
    "waiting": {"queued", "cancelled"},
    "done": set(),  # done and failed leave only through Engine.reopen, which has its own CAS
    "failed": set(),
    "cancelled": set(),
}
FIELDS = {"session", "plan", "answer", "result", "error", "dir", "waiting_on", "retain_until"}
PUBLIC = ("id", "name", "owner", "repo", "prompt", "agent", "base", "status", "plan", "result", "error", "created", "updated",
          "orchestrator", "waiting_on")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Task:
    id: str
    ws: str
    repo: str
    prompt: str
    agent: str
    base: str
    status: str
    session: str | None = None
    plan: str | None = None
    answer: str | None = None
    result: object = None
    error: str | None = None
    created: str = ""
    updated: str = ""
    name: str = ""
    owner: str = ""
    dir: str | None = None
    orchestrator: str = "ai"
    waiting_on: str | None = None
    started_by: str | None = None  # not in PUBLIC: /api shapes are frozen
    reopens: int = 0  # not in PUBLIC
    retain_until: str | None = None  # not in PUBLIC

    @classmethod
    def from_row(cls, r: dict) -> "Task":
        res = r["result"]
        return cls(r["id"], r["workspace"], r["repo"], r["prompt"], r["agent"], r["base"], r["status"],
                   r["session"], r["plan"], r["answer"], json.loads(res) if res else None,
                   r["error"], r["created"], r["updated"], r["name"], r["owner"], r.get("dir"),
                   r.get("orchestrator") or "ai", r.get("waiting_on"), r.get("started_by"),
                   r.get("reopens") or 0, r.get("retain_until"))

    def public(self) -> dict:
        out = {k: getattr(self, k) for k in PUBLIC}
        out["repo"] = repos.display_url(out["repo"])
        return out


class Engine:
    def __init__(self, store: Store, notify=None):
        self.store = store
        self.notify = notify

    def _event(self, task_id: str, status: str) -> None:
        self.store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                        (task_id, "status", json.dumps({"to": status}), _now()))

    def _fire(self, task: Task) -> None:
        if self.notify:
            try:
                self.notify(task)
            except Exception:  # state is already committed; a listener must not break the caller
                logging.getLogger(__name__).exception("notify failed for %s", task.id)

    def _load(self, task_id: str) -> Task:
        rows = self.store.query("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not rows:
            raise NotFound(f"task {task_id}")
        return Task.from_row(rows[0])

    def submit(self, ws: str, repo: str, prompt: str, agent: str, base: str, *,
               owner: str, name: str | None = None, orchestrator: str = "ai") -> Task:
        if orchestrator not in ("ai", "human"):
            raise ValueError("orchestrator must be ai or human")
        get_adapter(agent)  # raises ValueError for an unknown agent
        if orchestrator == "human" and agent != "claude":
            raise ValueError("human orchestration requires claude")
        repo = repos.canonical(repos.expand_shorthand(repo))
        name = names.check_name(name) if name is not None else names.make_name(prompt)
        tid = "t_" + secrets.token_hex(6)
        now = _now()
        with self.store._lock:
            listed = next((r["url"] for r in self.store.query(
                "SELECT url FROM repos WHERE workspace=?", (ws,))
                if repos._key(r["url"]) == repos._key(repo)), None)
            if listed is None:  # not an allow-list: a run's first use of a repo puts it on the list
                repos.list_repo(self.store, ws, repo, owner)
            else:
                repo = repos.canonical(listed)
            name = names.free_name(name, self._live_names_of(ws, repo))
            self.store.exec(
                "INSERT INTO tasks(id,workspace,repo,prompt,agent,base,status,created,updated,owner,name,orchestrator,started_by)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, ws, repo, prompt, agent, base, "queued", now, now, owner, name, orchestrator, owner))
            self._event(tid, "queued")
        task = self._load(tid)
        self._fire(task)
        return task

    def rename(self, task_id: str, name: str) -> Task:
        """Rename a run; the name is reserved against the other live runs, so it may gain a suffix."""
        names.check_name(name)
        with self.store._lock:
            name = names.free_name(name, self.live_names(task_id))
            self.store.exec("UPDATE tasks SET name=?, updated=? WHERE id=?", (name, _now(), task_id))
            return self._load(task_id)

    def live_names(self, task_id: str) -> set[str]:
        """Names of the other live runs of the same workspace and repo."""
        cur = self._load(task_id)
        return self._live_names_of(cur.ws, cur.repo, task_id)

    def _live_names_of(self, ws: str, repo: str | None, skip: str = "") -> set[str]:
        """Live run names in a workspace on the same repo, compared in canonical form: an older row
        may hold the raw URL (".../repo.git") that a newer row stores canonically."""
        key = repos._key(repo or "")
        rows = self.store.query(
            "SELECT name, repo FROM tasks WHERE workspace=? AND id!=? "
            "AND status NOT IN ('done','failed','cancelled')", (ws, skip))
        return {r["name"] for r in rows if repos._key(r["repo"] or "") == key}

    def add_nudge(self, task_id: str, sender: str, text: str) -> int:
        self._load(task_id)
        with self.store._lock:
            self.store.exec("INSERT INTO nudges(task,sender,text,status,at) VALUES(?,?,?,'queued',?)",
                            (task_id, sender, text, _now()))
            return self.store.query("SELECT last_insert_rowid() AS i")[0]["i"]

    def pending_nudges(self, task_id: str) -> list[dict]:
        rows = self.store.query(
            "SELECT id,sender,text,at FROM nudges WHERE task=? AND status='queued' ORDER BY id", (task_id,))
        return rows

    def mark_nudge(self, nudge_id: int, status: str) -> None:
        self.store.exec("UPDATE nudges SET status=?, delivered_at=? WHERE id=?", (status, _now(), nudge_id))

    def get(self, ws: str, task_id: str) -> Task:
        task = self._load(task_id)
        if task.ws != ws:
            raise NotFound(f"task {task_id}")
        return task

    def list(self, ws: str, owner: str | None = None) -> list[Task]:
        sql, args = "SELECT * FROM tasks WHERE workspace=?", [ws]
        if owner is not None:
            sql, args = sql + " AND owner=?", [ws, owner]
        rows = self.store.query(sql + " ORDER BY created DESC, rowid DESC", tuple(args))
        return [Task.from_row(r) for r in rows]

    def claim(self) -> Task | None:
        with self.store._lock:
            rows = self.store.query(
                "SELECT id FROM tasks WHERE status='queued' ORDER BY created, rowid LIMIT 1")
            if not rows:
                return None
            tid = rows[0]["id"]
            n = self.store.exec("UPDATE tasks SET status='running', updated=? WHERE id=? AND status='queued'",
                                (_now(), tid))
            if not n:
                return None
            self._event(tid, "running")
            task = self._load(tid)
        self._fire(task)
        return task

    def transition(self, task_id: str, status: str, **fields) -> Task:
        task, _ = self._move(task_id, status, fields)
        self._fire(task)
        return task

    def _move(self, task_id: str, status: str, fields: dict, *, before=None) -> tuple[Task, str]:
        """Change the status under the lock; return the task and the status it left."""
        bad = set(fields) - FIELDS
        if bad:
            raise ValueError(f"unknown fields: {sorted(bad)}")
        if status not in ALLOWED:
            raise ValueError(f"unknown status: {status}")
        with self.store._lock:
            db = self.store._db
            db.execute("BEGIN IMMEDIATE")
            try:
                cur = self._load(task_id)
                if status not in ALLOWED[cur.status]:
                    raise BadTransition(f"{cur.status} -> {status}")
                if before is not None:
                    before(db)
                if status != "waiting" and "waiting_on" not in fields:
                    fields["waiting_on"] = None  # leaving waiting clears what it waited on
                if "result" in fields and fields["result"] is not None:
                    fields["result"] = json.dumps(fields["result"])
                cols = ["status=?", "updated=?"] + [f"{k}=?" for k in fields]
                db.execute(f"UPDATE tasks SET {', '.join(cols)} WHERE id=? AND status=?",
                           (status, _now(), *fields.values(), task_id, cur.status))
                db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                           (task_id, "status", json.dumps({"to": status}), _now()))
                task = self._load(task_id)
                db.commit()
            except BaseException:
                db.rollback()
                raise
        return task, cur.status

    def reopen(self, task_id: str, member: str, text: str) -> Task:
        """Put a done or failed run back in the queue with `text` as its next instruction.

        Compare-and-set on the status, so of two concurrent reopens exactly one wins. Cancelled
        runs are final."""
        with self.store._lock:
            db = self.store._db
            db.execute("BEGIN IMMEDIATE")
            try:
                cur = self._load(task_id)  # NotFound if delete_run got there first
                if cur.status == "cancelled":
                    raise Conflict(f"{cur.name} was cancelled; cancelled runs are final")
                if cur.status not in ("done", "failed"):
                    raise BadTransition(f"reopen needs done or failed, task is {cur.status}")
                if cur.name in self._live_names_of(cur.ws, cur.repo, skip=task_id):
                    raise Conflict("name in use")
                now = _now()
                n = db.execute(
                    "UPDATE tasks SET status='queued', answer=?, error=NULL, waiting_on=NULL, retain_until=NULL, "
                    "reopens=COALESCE(reopens,0)+1, updated=? WHERE id=? AND status=?",
                    (text, now, task_id, cur.status)).rowcount
                if not n:
                    raise BadTransition(f"{cur.name} has ended")
                db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                           (task_id, "status", json.dumps({"to": "queued"}), now))
                # The feed gets the instruction redacted, like a nudge event; `answer` keeps it whole for
                # the agent. The error the run ended with is cleared from the row, so the event keeps it
                # (already masked when it was recorded) for the worker's reopen brief.
                from slcloud.adapters import redact
                data = {"from": cur.status, "by": member, "text": redact(text)}
                if cur.error:
                    data["error"] = cur.error
                db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                           (task_id, "reopened", json.dumps(data), now))
                task = self._load(task_id)
                db.commit()
            except BaseException:
                db.rollback()
                raise
        self._fire(task)
        return task

    def respond(self, ws: str, task_id: str, answer: str) -> Task:
        cur = self.get(ws, task_id)
        if cur.status != "waiting":
            raise BadTransition(f"respond needs waiting, task is {cur.status}")
        return self.transition(task_id, "queued", answer=answer, waiting_on=None)

    def cancel(self, ws: str, task_id: str) -> Task:
        self.get(ws, task_id)
        task, was = self._move(task_id, "cancelled", {})
        self._fire(task)
        if was != "running":
            # Queued and waiting runs have no worker to notice the cancel, so none would ever
            # record them. A running run is recorded by its worker, with the usage only it holds.
            self._record_cancel(task_id)
        return task

    def _record_cancel(self, task_id: str) -> None:
        try:
            from . import metrics
            metrics.record_run(self.store, task_id, None)
        except Exception:  # noqa: BLE001 - bookkeeping must not fail the cancel
            logging.getLogger(__name__).exception("metrics failed for %s", task_id)

    def add_event(self, task_id: str, kind: str, data: dict) -> None:
        self._load(task_id)
        self.store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                        (task_id, kind, json.dumps(data), _now()))

    def add_live_event(self, task_id: str, kind: str, data: dict) -> bool:
        """Add an event unless the run is cancelled (atomic), so nothing follows `cancelled`."""
        n = self.store.exec(
            "INSERT INTO events(task,kind,data,at) SELECT ?,?,?,? "
            "WHERE EXISTS (SELECT 1 FROM tasks WHERE id=? AND status!='cancelled')",
            (task_id, kind, json.dumps(data), _now(), task_id))
        return bool(n)

    def is_cancelled(self, task_id: str) -> bool:
        rows = self.store.query("SELECT status FROM tasks WHERE id=?", (task_id,))
        return bool(rows) and rows[0]["status"] == "cancelled"

    def events(self, task_id: str, after: int = 0) -> list[dict]:
        rows = self.store.query(
            "SELECT id,kind,data,at FROM events WHERE task=? AND id>? ORDER BY id", (task_id, after))
        return [{"id": r["id"], "kind": r["kind"], "data": json.loads(r["data"]) if r["data"] else None,
                 "at": r["at"]} for r in rows]
