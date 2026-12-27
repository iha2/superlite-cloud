"""REST API."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from . import learning, members, runs, runviews, stream
from .config import Settings
from .engine import check_request
from .files_api import make_files_router
from .errors import BadTransition, Forbidden, HandleTaken, NotFound, Rejected
from .store import Store, unpurged
from .stream import make_router


def create_app(settings: Settings, store: Store, engine, whoami) -> FastAPI:
    app = FastAPI(title="slcloud")
    app.include_router(make_router(store, engine, whoami))
    # before the greedy /api/tasks/{ref:path} and /bundle routes below
    app.include_router(make_files_router(store, engine, whoami, settings))

    def err(status: int, msg: str, extra: dict | None = None) -> JSONResponse:
        return JSONResponse({"error": msg, **(extra or {})}, status_code=status)

    @app.exception_handler(NotFound)
    async def _nf(_: Request, e: NotFound):
        return err(404, "not found")

    @app.exception_handler(runs.NoSuchMember)
    async def _nm(_: Request, e: runs.NoSuchMember):
        return err(404, "no such member")

    @app.exception_handler(BadTransition)
    async def _bt(_: Request, e: BadTransition):
        return err(409, str(e) or "bad transition")

    @app.exception_handler(HandleTaken)
    async def _ht(_: Request, e: HandleTaken):
        return err(409, "handle taken")

    @app.exception_handler(Rejected)
    async def _rj(_: Request, e: Rejected):
        from .webapi.common import problems_of
        return err(400, str(e) or "rejected", problems_of(e))

    @app.exception_handler(Forbidden)
    async def _fb(_: Request, e: Forbidden):
        return err(403, str(e) or "forbidden")

    def admin():
        p = whoami()
        if p.role != "admin":
            raise Forbidden("admin only")
        return p

    @app.get("/api/health")
    def health():
        return {"ok": True}

    def run_of(ref: str, need: str = "view"):
        return runs.get_run(store, whoami(), ref, need=need)

    @app.post("/api/tasks")
    def submit(body: dict = Body(...)):
        p = whoami()
        try:
            repo, prompt = body["repo"], body["prompt"]
        except KeyError as e:
            raise Rejected(f"missing field: {e.args[0]}") from None
        from .webapi.common import resolve_base
        if not getattr(settings, "require_pr", False):  # with it on, no email is one of the listed problems
            members.require_email(store, p.workspace, p.member)
        agent = body.get("agent", "claude")
        name, orchestrator = body.get("name"), body.get("orchestrator", "ai")
        # the owner is always the caller; a body "owner" is ignored
        try:
            check_request(prompt, agent, orchestrator, name)
            base = resolve_base(store, None, settings, None, p.workspace, p.member, repo, agent,
                                body.get("base") or "HEAD")
            t = engine.submit(p.workspace, repo, prompt, agent, base,
                              owner=p.member, name=name, orchestrator=orchestrator)
        except ValueError as e:  # bad name or unknown agent: the client's mistake, not a 500
            raise Rejected(str(e)) from None
        return t.public()

    @app.get("/api/tasks")
    def list_tasks(all: int = 0):
        p = whoami()
        if all:
            admin()
            out = [t.public() for t in engine.list(p.workspace)]
        else:
            out = [t.public() for t in engine.list(p.workspace, owner=p.member)]
        runs.mark_seen(store, p.member)
        return out

    @app.get("/api/analytics")
    def analytics(request: Request, format: str = "json", group_by: str | None = None, since: str | None = None):
        """Run metrics for the bearer principal: members see their own runs, admins their workspace."""
        from .analytics import query
        from .webapi.product import analytics_response
        if format not in ("json", "csv"):
            raise Rejected("format must be json or csv")
        q = request.query_params
        limit = q.get("limit") or None
        if limit is not None:
            try:
                limit = int(limit)
            except ValueError:
                raise Rejected("limit must be a positive integer") from None
        try:
            out = query(store, whoami(), q.get("from") or None, q.get("to") or None, group_by or None,
                        format, since or None, workspace=q.get("workspace") or None, limit=limit)
        except ValueError as e:
            raise Rejected(str(e)) from None
        return analytics_response(out, format)

    @app.get("/api/me")
    def me():
        return runs.me(store, whoami())

    @app.get("/api/status")
    def status():
        p = whoami()  # reading status never marks notices seen
        return {"notices": runs.notices(store, p.member), "runs": runs.live_runs(store, p)}

    @app.get("/api/runs")
    def list_runs():
        """Every run the caller may see; X-Last-Event-Id is where /api/events resumes without a gap."""
        p = whoami()
        last = stream.latest_event_id(store)  # read first: a change made while listing is streamed, not lost
        base = settings.public_url.rstrip("/")
        out = [{**r, "url": f"{base}/runs/{quote(r['ref'], safe='/')}"} for r in runviews.visible_runs(store, p)]
        return JSONResponse(out, headers={"X-Last-Event-Id": str(last)})

    @app.get("/api/events")
    def workspace_events(request: Request, after: int | None = None):
        hdr = request.headers.get("last-event-id", "")
        return stream.workspace_stream(engine, store, whoami(), int(hdr) if hdr.isdigit() else after)

    @app.get("/api/runs/{ref:path}/plan")
    def run_plan(ref: str):
        return {"plans": runviews.plan_docs(store, settings.data_dir, whoami(), ref)}

    @app.post("/api/runs/{ref:path}/give")
    def give(ref: str, body: dict = Body(...)):
        email = body.get("email")
        if not email or not isinstance(email, str):
            raise Rejected("missing field: email")
        out = runs.give(store, engine, whoami(), ref, email).public()
        target = members.member_by_email(store, email)  # give() already proved it exists
        if target:
            out.update(to_handle=target["handle"], to_email=target["email"])
        return out

    @app.get("/api/runs/{ref:path}/attach")
    def attach(ref: str):
        t = run_of(ref, "edit")  # attaching marks notices seen
        runs.mark_seen_run(store, whoami().member, t.id)
        return {"run": t.name, "id": t.id, "status": t.status}

    @app.post("/api/tasks/{ref:path}/respond")
    def respond(ref: str, body: dict = Body(...)):
        t = run_of(ref, "edit")
        p = whoami()
        if "answer" not in body:
            raise Rejected("missing field: answer")
        return engine.respond(p.workspace, t.id, body["answer"]).public()

    @app.post("/api/tasks/{ref:path}/cancel")
    def cancel(ref: str):
        t = run_of(ref, "edit")
        p = whoami()
        return engine.cancel(p.workspace, t.id).public()

    @app.get("/api/tasks/{ref:path}/events")
    def events(ref: str):
        t = run_of(ref, "view")
        return engine.events(t.id)

    @app.get("/api/tasks/{ref:path}/bundle")
    def bundle(ref: str):
        t = run_of(ref)
        path = os.path.join(settings.data_dir, "bundles", f"{t.id}.bundle")
        if not os.path.isfile(path):
            raise NotFound("bundle")
        return FileResponse(path, media_type="application/octet-stream")

    @app.get("/api/tasks/{ref:path}")
    def get_task(ref: str):
        return run_of(ref, "view").public()

    @app.post("/api/learn/rows")
    def learn_rows(body: dict = Body(...)):
        p = whoami()
        rows = body.get("rows")
        if not isinstance(rows, list):
            raise Rejected("rows must be a list")
        return learning.ingest(store, p.workspace, p.member, rows)

    @app.get("/api/learn/totals")
    def learn_totals():
        return learning.totals(store, whoami().workspace)

    @app.get("/api/lessons")
    def get_lessons():
        return learning.lessons(store, whoami().workspace)

    @app.post("/api/lessons")
    def propose(body: dict = Body(...)):
        p = whoami()
        if not body.get("text"):
            raise Rejected("missing field: text")
        return learning.propose(store, p.workspace, p.member, body["text"])

    @app.post("/api/lessons/{lesson_id}/approve")
    def approve(lesson_id: str):
        p = admin()
        return learning.approve(store, p.workspace, lesson_id, p.member)

    @app.post("/api/lessons/{lesson_id}/withdraw")
    def withdraw(lesson_id: str):
        p = admin()
        return learning.withdraw(store, p.workspace, lesson_id)

    @app.post("/api/webhooks")
    def add_webhook(body: dict = Body(...)):
        p = admin()
        url, secret = body.get("url"), body.get("secret")
        if not url or not str(url).startswith(("http://", "https://")):
            raise Rejected("url must be http(s)")
        if not secret:
            raise Rejected("missing field: secret")
        hid = "wh_" + secrets.token_hex(6)
        open_, params = unpurged(p.workspace)
        if not store.exec(f"INSERT INTO webhooks(id,workspace,url,secret) SELECT ?,?,?,? WHERE {open_}",
                          (hid, p.workspace, url, secret, *params)):
            raise NotFound("workspace not found")
        return {"id": hid, "url": url}

    # last: the specific /api/runs/{ref}/... routes above and in the routers match first
    @app.get("/api/runs/{ref:path}")
    def run_get(ref: str):
        return runviews.view_run(store, whoami(), ref, settings)

    return app
