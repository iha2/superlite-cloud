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


def session_principal(store: Store, settings: Settings,
                      accounts=_accounts) -> Callable[[Request], Principal | None]:
    def who(request: Request) -> Principal | None:
        sid = request.cookies.get(COOKIE)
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
