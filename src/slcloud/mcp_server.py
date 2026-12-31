"""Remote MCP tools for submitting and following tasks."""

from __future__ import annotations

import functools
import json

from starlette.concurrency import run_in_threadpool

from slcloud import auth, files, filestore, learning, members, repocache, runs
from slcloud.engine import check_request
from slcloud.errors import BadTransition, NotFound, Rejected

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP

    def _new() -> FastMCP:
        return FastMCP("slcloud", stateless_http=True, json_response=True)

except ModuleNotFoundError:  # mcp 2.x renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer as FastMCP

    def _new() -> FastMCP:
        return FastMCP("slcloud")


def tools(engine, store, settings, whoami) -> dict:
    def guard(fn):
        @functools.wraps(fn)
        def run(*a, **kw):
            try:
                return fn(*a, **kw)
            except NotFound:
                return {"error": "not found"}
            except runs.NoSuchMember:
                return {"error": "no such member"}
            except (BadTransition, Rejected, files.NotFastForward, ValueError) as e:
                from slcloud.webapi.common import problems_of
                return {"error": str(e), **problems_of(e)}

        return run

    def ws() -> str:
        return whoami().workspace

    @guard
    def submit_task(repo: str, prompt: str, agent: str = "claude", base: str = "HEAD",
                    orchestrator: str = "ai"):
        """Queue a task: the agent plans first and waits for approval.

        orchestrator "human" makes the run stop on questions and the plan until you reply."""
        p = whoami()
        from slcloud.webapi.common import resolve_base
        if not getattr(settings, "require_pr", False):  # with it on, no email is one of the listed problems
            members.require_email(store, p.workspace, p.member)
        check_request(prompt, agent, orchestrator, None)
        base = resolve_base(store, None, settings, None, p.workspace, p.member, repo, agent, base)
        t = engine.submit(p.workspace, repo, prompt, agent, base, owner=p.member,
                          orchestrator=orchestrator).public()
        return {"task_id": t["id"], "status": t["status"]}

    @guard
    def get_task(task_id: str):
        """Return one task."""
        p = whoami()
        return runs.get_run(store, p, task_id, need="view").public()

    @guard
    def list_tasks():
        """List your runs, newest first."""
        return list_runs()

    @guard
    def get_question(task_id: str):
        """Return the current masked question for a task waiting for an answer."""
        p = whoami()
        t = runs.get_run(store, p, task_id, need="view")
        rows = store.query(
            "SELECT e.data FROM events e JOIN tasks t ON t.id=e.task "
            "WHERE t.id=? AND t.status='waiting' AND t.waiting_on='question' AND e.kind='question' "
            "ORDER BY e.id DESC LIMIT 1", (t.id,))
        question = json.loads(rows[0]["data"]).get("text") if rows else None
        return {"question": question}

    @guard
    def respond(task_id: str, answer: str):
        """Answer a waiting task, for example approve."""
        p = whoami()
        t = runs.get_run(store, p, task_id, need="edit")
        return engine.respond(p.workspace, t.id, answer).public()

    @guard
    def cancel_task(task_id: str):
        """Cancel a task."""
        p = whoami()
        t = runs.get_run(store, p, task_id, need="edit")
        return engine.cancel(p.workspace, t.id).public()

    @guard
    def fetch_command(task_id: str):
        """Return the git command that fetches a finished task's branch."""
        p = whoami()
        t = runs.get_run(store, p, task_id, need="view").public()
        res = t.get("result") or {}
        if isinstance(res, str):
            res = json.loads(res)
        if t["status"] != "done" and not (t["status"] == "failed" and res.get("fetch")):
            return {"error": "task is not done"}
        fetch = res.get("fetch", "")
        if res.get("bundle"):
            url = f"{settings.public_url.rstrip('/')}/api/tasks/{task_id}/bundle"
            return {"command": fetch.replace("<bundle-url>", url), "bundle_url": url}
        return {"command": fetch}

    @guard
    def list_runs():
        """List your runs, newest first."""
        p = whoami()
        out = [t.public() for t in engine.list(p.workspace, owner=p.member)]
        runs.mark_seen(store, p.member)
        return out

    @guard
    def give_run(run: str, email: str):
        """Hand a run to another member, by their email address."""
        return runs.give(store, engine, whoami(), run, email).public()

    @guard
    def status():
        """Notices for you, such as runs given to you."""
        return {"notices": runs.notices(store, whoami().member)}

    @guard
    def team_lessons():
        """Approved lessons the team has agreed on."""
        return learning.lessons(store, ws())

    def load(ref, need="view"):
        """The waiting run and its published row, or an error dict."""
        task = runs.get_run(store, whoami(), ref, need=need)
        if task.status != "waiting":
            return None, None, {"error": f"run is {task.status}, not waiting"}
        if task.waiting_on == "question":
            return None, None, {"error": "files are unavailable while waiting for an answer"}
        row = filestore.get(store, task.id)
        if row is None or row["state"] != "ready":
            return None, None, {"error": "files not published yet"}
        return task, row, None

    def cache_of(task):
        return repocache.cache_for(settings.data_dir, task.ws, task.repo)

    @guard
    def list_files(ref: str):
        """List the files of a waiting run (edits if any, else the gate commit)."""
        task, row, err = load(ref)
        if err:
            return err
        sha = row["edits"]["sha"] if row["edits"] else row["sha"]
        return {"files": files.list_files(cache_of(task), sha)}

    @guard
    def read_file(ref: str, path: str):
        """Read one file of a waiting run."""
        task, row, err = load(ref)
        if err:
            return err
        sha = row["edits"]["sha"] if row["edits"] else row["sha"]
        return {"path": path, "text": files.read_file(cache_of(task), sha, path)}

    @guard
    def write_file(ref: str, path: str, text: str):
        """Write one file of a waiting run as a new commit on top of the edits."""
        task, row, err = load(ref, "edit")
        if err:
            return err
        sha, changed = files.write_file(
            cache_of(task), task.id, row["sha"], path, text,
            precheck=lambda: filestore.require_waiting(store, task.id),
            record=lambda s, names: filestore.set_edits(store, task.id, s, names))
        return {"sha": sha, "files": changed}

    fns = (submit_task, get_task, list_tasks, get_question, respond, cancel_task, fetch_command, team_lessons,
           list_runs, give_run, status, list_files, read_file, write_file)
    return {f.__name__: f for f in fns}


def _threaded(fn):
    """A tool that waits on a git host runs in a worker thread, so the server keeps answering meanwhile."""
    @functools.wraps(fn)
    async def run(*a, **kw):
        return await run_in_threadpool(fn, *a, **kw)

    return run


def build_mcp(engine, store, settings) -> FastMCP:
    mcp = _new()
    for name, fn in tools(engine, store, settings, auth.current_principal).items():
        mcp.tool()(_threaded(fn) if name == "submit_task" else fn)
    return mcp
