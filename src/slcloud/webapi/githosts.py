"""Git host credentials for the signed-in member: list, paste a token, disconnect, GitHub OAuth connect."""
from __future__ import annotations

import base64
import hashlib
import html
import importlib
import json
import secrets
import time
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from slcloud import webauth
from slcloud.errors import Rejected
from slcloud.githost_routes import connected
from slcloud.vault import mask

from .common import ApiError, audit, deps_of, err, need_session

router = APIRouter()
HOSTS = ("github", "bitbucket")
REASONS = "oauth_reasons"  # deps: member -> why the last GitHub connect was refused
VERIFIER_COOKIE = "slc_oauth"
COOKIE_PATH = "/web/api/git-hosts"
COOKIE_AGE = 600
DONE = "/settings?tab=git-hosts&connected=github"
BACK = "/settings?tab=git-hosts"
# The session cookie is SameSite=Strict, so the top-level return from github.com (a cross-site navigation)
# arrives without it. The first callback leg needs no session: it only re-navigates, from our own origin, to
# the finish leg, where the browser does send the Strict cookie. Nothing runs on the page (CSP default-src
# 'none'); the meta refresh is not script.
_LANDING = ('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
            '<meta http-equiv="refresh" content="0;url={u}"><title>Connecting GitHub</title>'
            '<p><a href="{u}">Continue</a></p>')
_LANDING_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; "
                                               "frame-ancestors 'none'",
                    "X-Content-Type-Options": "nosniff"}


async def _json_object(request: Request) -> dict:
    """The body as a JSON object; anything else is a fixed 422 that never echoes the submitted value."""
    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        raise ApiError(422, "body must be a JSON object")
    return body


def _oauth():
    return importlib.import_module("slcloud.oauth")  # late: the module may be swapped in tests


def _creds(request: Request):
    d = deps_of(request)
    if d.get("gitcreds") is None:
        from slcloud import githosts, hostapi
        http = d.get("http") or hostapi.urllib_http
        d["gitcreds"] = githosts.GitCreds(d["store"], d["vault"],
                                          lambda host, token, email: hostapi.validate(host, token, email, http),
                                          access=githosts.repo_access(d["store"], http))
    return d["gitcreds"]


def _client(request: Request) -> tuple[str, str] | None:
    s = deps_of(request)["settings"]
    cid, sec = getattr(s, "github_client_id", None), getattr(s, "github_client_secret", None)
    return (cid, sec) if cid and sec else None


def _check(host: str, oauth: bool = False) -> None:
    if host not in HOSTS or (oauth and host != "github"):
        raise ApiError(404, f"unsupported host: {host}")


def _email(request: Request, member: str) -> str | None:
    rows = deps_of(request)["store"].query("SELECT email FROM members WHERE id=?", (member,))
    return (rows[0]["email"] if rows else None) or None


def _clear(resp):
    resp.delete_cookie(VERIFIER_COOKIE, path=COOKIE_PATH, httponly=True, samesite="lax")
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _back(error: str | None = None) -> RedirectResponse:
    url = DONE if error is None else f"{BACK}&{urlencode({'error': error})}"
    return _clear(RedirectResponse(url, status_code=302))


def _fail(status: int, text: str) -> JSONResponse:
    """A refused finish: the one-shot verifier cookie is dropped either way."""
    return _clear(err(status, text))


def _sid(request: Request) -> str:
    """The real session id (`__Host-sid` on https, `sid` on http), or "" when there is none."""
    d = deps_of(request)
    sid, _ = webauth.request_sid(d["store"], d.get("settings"), request)
    return sid or ""


@router.get("/git-hosts")
def list_hosts(request: Request):
    who = need_session(request)
    have = {r["host"]: r for r in _creds(request).list(who.member)}
    client = _client(request) is not None
    reason = deps_of(request).get(REASONS, {}).pop(who.member, None)  # why the last connect was refused
    out = []
    for h in HOSTS:
        oauth = client and h == "github"
        r = have.get(h)
        if r is None:
            out.append({"host": h, "connected": False, "oauth": oauth})
        else:
            out.append({"host": h, "connected": True, "login": r["login"], "last4": r["last4"],
                        "source": r["source"], "oauth": oauth})
        if reason and h == "github":
            out[-1]["error"] = reason
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


@router.put("/git-hosts/{host}")
def put_host(request: Request, host: str, body: dict = Depends(_json_object)):
    who = need_session(request)
    _check(host)
    token = body.get("token")
    if not isinstance(token, str) or not token.strip():
        raise ApiError(422, "token is required")
    token = token.strip()
    if host == "bitbucket":  # the Atlassian email comes from the form, not the cloud account
        email = body.get("email")
        email = email.strip() if isinstance(email, str) else None
    else:
        email = _email(request, who.member)
    try:
        r = _creds(request).save(who.member, host, token, email or None, "pat")
    except Rejected as e:
        return JSONResponse({"host": host, "login": None, "last4": None, "works": False,
                             "message": mask(str(e), [token])}, headers={"Cache-Control": "no-store"})
    audit(deps_of(request)["store"], who.member, who.workspace, "git-host.set", host)
    return JSONResponse({"host": host, "login": r["login"], "last4": r["last4"], "works": True,
                         "message": connected(r)}, headers={"Cache-Control": "no-store"})


@router.delete("/git-hosts/{host}")
def delete_host(request: Request, host: str):
    who = need_session(request)
    _check(host)
    if not _creds(request).delete(who.member, host):
        raise ApiError(404, f"no {host} credential")
    audit(deps_of(request)["store"], who.member, who.workspace, "git-host.delete", host)
    return JSONResponse({"host": host, "deleted": True}, headers={"Cache-Control": "no-store"})


@router.get("/git-hosts/{host}/connect")
def connect(request: Request, host: str):
    need_session(request)
    _check(host, oauth=True)
    client = _client(request)
    if client is None:
        raise ApiError(404, "oauth is not configured")
    sid = _sid(request)
    if not sid:
        raise ApiError(401, "unauthorized")
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    o = _oauth()
    state = o.sign_state(deps_of(request)["settings"].master_key, sid, host, time.time())
    url = o.authorize_url(client[0], deps_of(request)["settings"].public_url, state, challenge)
    resp = RedirectResponse(url, status_code=302)
    secure = deps_of(request)["settings"].public_url.lower().startswith("https://")
    resp.set_cookie(VERIFIER_COOKIE, verifier, max_age=COOKIE_AGE, httponly=True, samesite="lax",
                    secure=secure, path=COOKIE_PATH)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/git-hosts/{host}/callback")
def callback(request: Request, host: str):
    _check(host, oauth=True)
    client = _client(request)
    if client is None:
        raise ApiError(404, "oauth is not configured")
    q = request.query_params
    if q.get("error"):  # fixed redirect target; the provider's text is reduced to a safe code
        code = "".join(c for c in q["error"][:40] if c.isascii() and (c.isalnum() or c == "_"))
        return _back(code or "oauth_error")
    if q.get("finish") != "1":
        return _landing(request, host)
    try:
        who = need_session(request)
    except ApiError as e:
        return _fail(e.status, e.text)
    state, code = q.get("state", ""), q.get("code", "")
    verifier = request.cookies.get(VERIFIER_COOKIE, "")
    sid = _sid(request)
    if not sid:
        return _fail(400, "invalid or expired state")
    d = deps_of(request)
    o = _oauth()
    try:
        o.check_state(d["settings"].master_key, state, sid, host, time.time())
    except Rejected:
        return _fail(400, "invalid or expired state")
    if not verifier or not code:
        return _fail(400, "invalid or expired state" if not verifier else "missing code")
    try:
        token = o.exchange(code, verifier, client[0], client[1], d["settings"].public_url,
                           d.get("http") or _default_http())
    except Rejected:
        return _back("exchange_failed")
    try:
        _creds(request).save(who.member, host, token, _email(request, who.member), "oauth")
    except Rejected as e:  # kept for this member: the text does not travel in the URL
        d.setdefault(REASONS, {})[who.member] = mask(str(e), [token])
        return _back("rejected")
    audit(d["store"], who.member, who.workspace, "git-host.oauth", host)
    return _back(None)


def _landing(request: Request, host: str):
    """Leg one: no session needed. Only code and state are carried on, re-encoded, to the same-origin finish."""
    q = request.query_params
    state, code = q.get("state", ""), q.get("code", "")
    if not state or not code:
        raise ApiError(400, "missing code or state")
    url = f"{COOKIE_PATH}/{host}/callback?" + urlencode({"finish": "1", "code": code, "state": state})
    return HTMLResponse(_LANDING.format(u=html.escape(url, quote=True)), headers=dict(_LANDING_HEADERS))


def _default_http():
    from slcloud import hostapi
    return hostapi.urllib_http
