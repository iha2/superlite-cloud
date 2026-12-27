"""Task state engine."""

from __future__ import annotations

import contextlib
import json
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from . import names, repos
from .adapters import get_adapter
from .errors import BadTransition, Conflict, NotFound
from .store import Store, unpurged

ALLOWED = {
    "queued": {"running", "cancelled"},
    "running": {"waiting", "done", "failed", "cancelled"},
    "waiting": {"queued", "cancelled"},
    "done": set(),  # done and failed leave only through Engine.reopen, which has its own CAS
    "failed": set(),
    "cancelled": set(),
}
FIELDS = {"session", "plan", "answer", "result", "error", "dir", "waiting_on", "retain_until",
          "needs_you", "phase"}
PUBLIC = ("id", "name", "owner", "repo", "prompt", "agent", "base", "status", "plan", "result", "error", "created", "updated",
          "orchestrator", "waiting_on", "phase", "needs_you")
MAX_CONTINUES = 2  # crashes a run is continued after; the next one fails it
CRASHED = "the worker crashed 3 times during this run; nudge it to continue"
CONTINUE = "the worker crashed during this run; continue where you left off"
# A run as one attempt holds it: still running, claimed by that worker, in that reopen generation.
_OWNED = "SELECT 1 FROM tasks WHERE id=? AND status='running' AND worker IS ? AND COALESCE(reopens,0)=?"


class Superseded(BadTransition):
    """The run moved on from the attempt writing it: ended, reopened or claimed by another worker."""


def owns(store, task_id: str, attempt: tuple) -> bool:
    """True while `attempt` (worker, reopens) is the one at work on the run. To act on the answer in
    the database, ask inside the write transaction."""
    return bool(store.query(_OWNED, (task_id, *attempt)))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bad_row(e: Exception) -> bool:
    """True when a row's own data cannot be read; a busy database or a broken schema is not."""
    if isinstance(e, sqlite3.OperationalError):
        return "could not decode" in str(e).lower()
    return isinstance(e, (ValueError, TypeError, RecursionError))


def phase_of(row: dict) -> str | None:
    """The phase to show for a run's row. Queued shows one only for a finished build ("complete");
    a row from before phases is read from its status."""
    status, phase = row["status"], row.get("phase")
    if status == "queued":
        return phase if phase == "complete" else None
    return phase or {"running": "building", "done": "done"}.get(status)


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
    phase: str | None = None
    needs_you: int = 0
    auto_reopens: int = 0  # not in PUBLIC
    proof_since: str | None = None  # not in PUBLIC

    @classmethod
    def from_row(cls, r: dict) -> "Task":
        res = r["result"]
        return cls(r["id"], r["workspace"], r["repo"], r["prompt"], r["agent"], r["base"], r["status"],
                   r["session"], r["plan"], r["answer"], json.loads(res) if res else None,
                   r["error"], r["created"], r["updated"], r["name"], r["owner"], r.get("dir"),
                   r.get("orchestrator") or "ai", r.get("waiting_on"), r.get("started_by"),
                   r.get("reopens") or 0, r.get("retain_until"), r.get("phase"), r.get("needs_you") or 0,
                   r.get("auto_reopens") or 0, r.get("proof_since"))

    def public(self) -> dict:
        out = {k: getattr(self, k) for k in PUBLIC}
        out["repo"] = repos.display_url(out["repo"])
        out["phase"] = phase_of(out)
        return out


def check_request(prompt: str, agent: str, orchestrator: str, name: str | None) -> str:
    """The new run's name; raises for a request that is wrong by itself. No I/O, so every submit surface
    calls it ahead of the baseline's network calls (which judge the repo first themselves)."""
    if orchestrator not in ("ai", "human"):
        raise ValueError("orchestrator must be ai or human")
    get_adapter(agent)  # raises ValueError for an unknown agent
    if orchestrator == "human" and agent != "claude":
        raise ValueError("human orchestration requires claude")
    return names.check_name(name) if name is not None else names.make_name(prompt)


class Engine:
    worker_id: str | None = None  # the worker process claiming runs through this engine

    def __init__(self, store: Store, notify=None):
        self.store = store
        self.notify = notify

    def _event(self, task_id: str, status: str, db) -> None:
        db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                   (task_id, "status", json.dumps({"to": status}), _now()))

    @contextlib.contextmanager
    def _write(self):
        """One write transaction: the row change and its events land together or not at all."""
        with self.store._lock:
            db = self.store._db
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def _fire(self, task: Task) -> None:
        if self.notify:
            def notify():
                try:
                    self.notify(task)
                except Exception:  # state is already committed; a listener must not break the caller
                    logging.getLogger(__name__).exception("notify failed for %s", task.id)

            self.store.unlocked(notify)  # a webhook is a network call

    def _load(self, task_id: str) -> Task:
        rows = self.store.query("SELECT * FROM tasks WHERE id=?", (task_id,))
        if not rows:
            raise NotFound(f"task {task_id}")
        return Task.from_row(rows[0])

    def _try_load(self, task_id: str) -> Task | None:
        """_load, or None for a row whose data cannot be read: moving it must not depend on that."""
        try:
            return self._load(task_id)
        except Exception as e:  # noqa: BLE001 - narrowed by _bad_row
            if not _bad_row(e):
                raise
            logging.getLogger(__name__).warning("cannot read run %s", task_id, exc_info=True)
            return None

    def submit(self, ws: str, repo: str, prompt: str, agent: str, base: str, *,
               owner: str, name: str | None = None, orchestrator: str = "ai") -> Task:
        name = check_request(prompt, agent, orchestrator, name)
        repo = repos.canonical(repos.expand_shorthand(repo))
        tid = "t_" + secrets.token_hex(6)
        now = _now()
        # One write transaction: a purge in another process comes wholly before it or finds all of it.
        with self._write() as db:
            open_, params = unpurged(ws)
            if not db.execute(f"SELECT 1 WHERE {open_}", params).fetchone():
                raise NotFound("workspace not found")
            listed = next((r["url"] for r in self.store.query(
                "SELECT url FROM repos WHERE workspace=?", (ws,))
                if repos._key(r["url"]) == repos._key(repo)), None)
            if listed is None:  # not an allow-list: a run's first use of a repo puts it on the list
                repos.list_repo(self.store, ws, repo, owner, db=db)
            else:
                repo = repos.canonical(listed)
            name = names.free_name(name, self._live_names_of(ws, repo))
            db.execute(
                "INSERT INTO tasks(id,workspace,repo,prompt,agent,base,status,created,updated,owner,name,orchestrator,started_by)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, ws, repo, prompt, agent, base, "queued", now, now, owner, name, orchestrator, owner))
            self._event(tid, "queued", db)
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
            "SELECT id,sender,text,at FROM nudges WHERE task=? AND (status='queued' OR unacked=1) ORDER BY id",
            (task_id,))
        return rows

    def mark_nudge(self, nudge_id: int, status: str, *, unacked: bool = False) -> None:
        """`unacked`: handed over with nothing to show the agent has it, so a later attempt sends it again."""
        self.store.exec("UPDATE nudges SET status=?, delivered_at=?, unacked=? WHERE id=?",
                        (status, _now(), int(unacked), nudge_id))

    def ack_nudges(self, task_id: str, ids: list[int]) -> None:
        """The run's agent has these nudges: they are not sent again."""
        if ids:
            self.store.exec(f"UPDATE nudges SET unacked=0 WHERE task=? AND id IN ({','.join('?' * len(ids))})",
                            (task_id, *ids))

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
        """Take the oldest queued run. A run whose row cannot be read is failed and passed over, so
        it cannot block the queue."""
        while True:
            if not self.store.query("SELECT 1 FROM tasks WHERE status='queued' LIMIT 1"):
                return None
            with self._write() as db:  # holds the write lock: no one else can take the row chosen here
                row = db.execute("SELECT id FROM tasks WHERE status='queued' "
                                 "ORDER BY created, rowid LIMIT 1").fetchone()
                if row is None:
                    return None
                tid, now, broken = row["id"], _now(), None
                try:
                    self._load(tid)
                except Exception as e:  # noqa: BLE001 - narrowed by _bad_row
                    if not _bad_row(e):
                        raise
                    broken = f"this run's saved data could not be read ({type(e).__name__})"
                if broken:
                    status = "failed"
                    db.execute("UPDATE tasks SET status='failed', phase=NULL, error=?, updated=? WHERE id=?",
                               (broken, now, tid))
                else:
                    status = "running"
                    db.execute("UPDATE tasks SET status='running', worker=?, updated=?, "
                               "phase=CASE WHEN phase='complete' THEN phase ELSE 'building' END, "
                               "needs_you=CASE WHEN phase='complete' THEN needs_you ELSE 0 END WHERE id=?",
                               (self.worker_id, now, tid))
                db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                           (tid, "status", json.dumps({"to": status}), now))
                task = self._try_load(tid)
                if broken and task is None:  # an unreadable result would keep every run list failing
                    db.execute("UPDATE tasks SET result=NULL WHERE id=?", (tid,))
                    task = self._try_load(tid)
            if task is not None:
                self._fire(task)
            if not broken:
                return task
            logging.getLogger(__name__).error("run %s failed: %s", tid, broken)
            self._record_end(tid)

    def unclaim(self, task_id: str, *, of: str | None = None) -> bool:
        """Put a run this worker (or worker `of`) claimed but never started back in the queue."""
        with self._write() as db:
            now = _now()
            n = db.execute("UPDATE tasks SET status='queued', updated=? "
                           "WHERE id=? AND status='running' AND worker IS ?",
                           (now, task_id, self.worker_id if of is None else of)).rowcount
            if not n:
                return False
            db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                       (task_id, "status", json.dumps({"to": "queued"}), now))
            task = self._try_load(task_id)
        if task is not None:
            self._fire(task)
        return True

    def recover(self, task_id: str, worker: str | None, retain_until: str | None) -> str | None:
        """Move a run whose worker died: queued to continue, or failed after MAX_CONTINUES.

        Compare-and-set on status and worker; returns the new status, or None if the run moved on."""
        with self._write() as db:
            row = db.execute("SELECT answer, recoveries FROM tasks "
                             "WHERE id=? AND status='running' AND worker IS ?", (task_id, worker)).fetchone()
            if row is None:
                return None
            now = _now()
            if row["recoveries"] >= MAX_CONTINUES:
                status, note = "failed", CRASHED
                db.execute("UPDATE tasks SET status='failed', phase=NULL, error=?, waiting_on=NULL, "
                           "retain_until=?, "
                           "updated=? WHERE id=?", (CRASHED, retain_until, now, task_id))
            else:
                status, note = "queued", "the worker crashed during this run; it is queued to continue"
                answer = row["answer"] or ""
                if CONTINUE not in answer:
                    answer = f"{CONTINUE}\n\n{answer}" if answer else CONTINUE
                db.execute("UPDATE tasks SET status='queued', answer=?, error=NULL, waiting_on=NULL, "
                           "retain_until=NULL, recoveries=recoveries+1, reopens=COALESCE(reopens,0)+1, "
                           "updated=? WHERE id=?", (answer, now, task_id))
            for kind, data in (("status", {"to": status}), ("notice", {"text": note})):
                db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                           (task_id, kind, json.dumps(data), now))
            task = self._try_load(task_id)
        if task is not None:
            self._fire(task)
        if status == "failed":
            self._record_end(task_id)  # its worker is gone, so no one else would
        return status

    def transition(self, task_id: str, status: str, *, attempt: tuple | None = None, **fields) -> Task:
        task, _ = self._move(task_id, status, fields, attempt=attempt)
        self._fire(task)
        return task

    def _move(self, task_id: str, status: str, fields: dict, *, before=None,
              attempt: tuple | None = None, said: dict | None = None) -> tuple[Task, str]:
        """Change the status under the lock; return the task and the status it left. With `attempt`,
        raise Superseded and write nothing unless that attempt still owns the run."""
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
                if attempt is not None and not owns(self.store, task_id, attempt):
                    raise Superseded(f"run {task_id} moved on")
                if status not in ALLOWED[cur.status]:
                    raise BadTransition(f"{cur.status} -> {status}")
                if before is not None:
                    before(db)
                if status != "waiting" and "waiting_on" not in fields:
                    fields["waiting_on"] = None  # leaving waiting clears what it waited on
                if status in ("done", "failed", "cancelled"):
                    fields["phase"] = "done" if status == "done" else None
                if "result" in fields and fields["result"] is not None:
                    fields["result"] = json.dumps(fields["result"])
                cols = ["status=?", "updated=?"] + [f"{k}=?" for k in fields]
                if fields.get("answer") is not None:
                    cols.append("undelivered=1")  # until an attempt's agent has it
                if cur.status == "waiting" and status == "queued":
                    cols.append("recoveries=0")  # an answer is a fresh instruction
                db.execute(f"UPDATE tasks SET {', '.join(cols)} WHERE id=? AND status=?",
                           (status, _now(), *fields.values(), task_id, cur.status))
                db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                           (task_id, "status", json.dumps({"to": status, **(said or {})}), _now()))
                task = self._load(task_id)
                db.commit()
            except BaseException:
                db.rollback()
                raise
        return task, cur.status

    def set_phase(self, task_id: str, phase: str, *, attempt: tuple | None = None) -> bool:
        """Move a running run to another phase; False if it is not running or `attempt` lost it."""
        with self._write() as db:
            if attempt is not None and not owns(self.store, task_id, attempt):
                return False
            now = _now()
            if not db.execute("UPDATE tasks SET phase=?, updated=? WHERE id=? AND status='running'",
                              (phase, now, task_id)).rowcount:
                return False
            db.execute("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                       (task_id, "status", json.dumps({"to": "running", "phase": phase}), now))
            task = self._load(task_id)
        self._fire(task)
        return True

    def save_result(self, task_id: str, result: dict, *, attempt: tuple | None = None) -> bool:
        """Keep a running run's result so far; False if it is not running or `attempt` lost it."""
        with self._write() as db:
            if attempt is not None and not owns(self.store, task_id, attempt):
                return False
            return bool(db.execute("UPDATE tasks SET result=?, updated=? WHERE id=? AND status='running'",
                                   (json.dumps(result), _now(), task_id)).rowcount)

    def reopen(self, task_id: str, member: str, text: str, *, phase: str | None = None,
               auto: bool = False, before=None) -> Task:
        """Put a done or failed run back in the queue with `text` as its next instruction, after any
        answer or instruction that no agent has received yet.

        Compare-and-set on the status, so of two concurrent reopens exactly one wins. Cancelled
        runs are final.

        `auto` is the server's own retry: it is counted and keeps proof_since. phase="complete" is a
        wake of a finished build and keeps both. Any other reopen starts them afresh.

        `before(db)` runs inside the write transaction; it raises to have nothing written."""
        if auto:
            marks = ", auto_reopens=auto_reopens+1"
        else:
            marks = "" if phase == "complete" else ", auto_reopens=0, proof_since=NULL"
        with self.store._lock:
            db = self.store._db
            db.execute("BEGIN IMMEDIATE")
            try:
                cur = self._load(task_id)  # NotFound if delete_run got there first
                if db.execute("SELECT 1 FROM workspaces WHERE id=? AND purging IS NOT NULL", (cur.ws,)).fetchone():
                    raise NotFound(f"task {task_id}")  # being purged: as once it is gone
                if cur.status == "cancelled":
                    raise Conflict(f"{cur.name} was cancelled; cancelled runs are final")
                if cur.status not in ("done", "failed"):
                    raise BadTransition(f"reopen needs done or failed, task is {cur.status}")
                if cur.name in self._live_names_of(cur.ws, cur.repo, skip=task_id):
                    raise Conflict("name in use")
                if before is not None:
                    before(db)
                now = _now()
                owed = ""
                if db.execute("SELECT undelivered FROM tasks WHERE id=?", (task_id,)).fetchone()["undelivered"]:
                    owed = (cur.answer or "").replace(CONTINUE, "").strip()  # a crash note says nothing now
                n = db.execute(
                    "UPDATE tasks SET status='queued', answer=?, error=NULL, waiting_on=NULL, retain_until=NULL, "
                    f"reopens=COALESCE(reopens,0)+1, recoveries=0, undelivered=1, phase=?, updated=?{marks} "
                    "WHERE id=? AND status=?",
                    (f"{owed}\n\n{text}" if owed else text, phase, now, task_id, cur.status)).rowcount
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
        # The answer stays in the log, redacted like a nudge: adversary's contract holds what people said.
        from slcloud.adapters import redact
        task, _ = self._move(task_id, "queued", {"answer": answer, "waiting_on": None},
                             said={"answer": redact(str(answer)), "on": cur.waiting_on})
        self._fire(task)
        return task

    def cancel(self, ws: str, task_id: str) -> Task:
        self.get(ws, task_id)
        task, was = self._move(task_id, "cancelled", {})
        self._fire(task)
        if was != "running":
            # Queued and waiting runs have no worker to notice the cancel, so none would ever
            # record them. A running run is recorded by its worker, with the usage only it holds.
            self._record_end(task_id)
        return task

    def _record_end(self, task_id: str) -> None:
        """Metrics for a run that ended with no worker to record it."""
        try:
            from . import metrics
            metrics.record_run(self.store, task_id, None)
        except Exception:  # noqa: BLE001 - bookkeeping must not fail the move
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
