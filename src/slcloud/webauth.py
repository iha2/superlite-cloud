"""The session principal for the `sid` cookie (the sign-in pages live in the web app now)."""
from __future__ import annotations

import time
from collections.abc import Callable

from fastapi import Request

from slcloud import accounts as _accounts
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.store import Store

COOKIE = "sid"
MAX_AGE = 12 * 3600
CUTOVER_KEY = "host_cookie_cutover"  # meta key: epoch seconds of the first https cookie read after deploy


def cookie_name(public_url: str) -> str:
    """The session cookie's name: `__Host-sid` on https, plain `sid` on http.

    Why: preview pages run agent code on subdomains of the app's own domain, and such a page could set a
    `sid` cookie for the parent domain (cookie tossing), which would sign the victim into an attacker's
    account. A separate registrable preview domain is not available, and a separate port does not isolate
    cookies (they ignore ports). The `__Host-` prefix is the guard: a browser only accepts it from a Secure
    response with Path=/ and no Domain, so a sibling subdomain can never set or shadow it. It cannot be used
    on plain http (the prefix needs Secure), so http keeps `sid`.
    """
    return "__Host-sid" if public_url.lower().startswith("https://") else COOKIE


def request_sid(store: Store, settings: Settings, request: Request,
                accounts=_accounts) -> tuple[str | None, bool]:
    """The session id from the request's cookies, and whether it came from a plain `sid` to be migrated.

    Migration (https only), so the rename does not sign everyone out: with no `__Host-sid`, a plain `sid` is
    still accepted when its session was created before the cutover (created = expires - MAX_AGE), and the
    caller re-issues it as `__Host-sid`. The cutover is stamped on the first https cookie read after deploy.
    That is safe because no preview subdomain existed before it, so no plain `sid` from then on can have been
    planted by one; a plain `sid` for a newer session is ignored.
    A pre-cutover `sid` can still be planted, though: a preview page can set the attacker's own old session
    and send the victim over (login CSRF). So a request with `Sec-Fetch-Site: same-site` or `cross-site` is
    never migrated; normal use sends `none` or `same-origin`, and a missing header keeps the old behaviour.
    """
    name = cookie_name(settings.public_url) if settings is not None else COOKIE
    sid = request.cookies.get(name)
    if sid or name == COOKIE:
        return sid, False
    old = request.cookies.get(COOKIE)
    if not old or request.headers.get("sec-fetch-site", "").lower() in ("same-site", "cross-site"):
        return None, False
    now = time.time()
    store.exec("INSERT OR IGNORE INTO meta(k, v) VALUES(?, ?)", (CUTOVER_KEY, str(now)))
    cut = store.query("SELECT v FROM meta WHERE k=?", (CUTOVER_KEY,))
    try:
        cutover = float(cut[0]["v"])
    except (IndexError, TypeError, ValueError):
        return None, False
    rows = store.query("SELECT expires FROM web_sessions WHERE sid_hash=?", (_accounts._sha(old),))
    # No row: the lookup that follows rejects it. A row created at or after the cutover is never migrated.
    if rows and (rows[0]["expires"] or 0) - _accounts.SESSION_TTL >= cutover:
        return None, False
    return old, True


def session_principal(store: Store, settings: Settings,
                      accounts=_accounts) -> Callable[[Request], Principal | None]:
    def who(request: Request) -> Principal | None:
        sid, _ = request_sid(store, settings, request, accounts)
        if not sid:
            return None
        member = accounts.session_member(store, sid, time.time())
        if not member:
            return None
        rows = store.query(
            "SELECT m.workspace, m.role, m.handle, m.locked, m.removed FROM members m WHERE m.id=? AND "
            "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)", (member,))
        if not rows or rows[0]["locked"] or rows[0]["removed"]:
            return None
        r = rows[0]
        return Principal(workspace=r["workspace"], role=r["role"], member=member, handle=r["handle"])

    return who
