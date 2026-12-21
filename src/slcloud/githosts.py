"""Per-member git host credential store (sealed tokens; one row per member and host)."""
from __future__ import annotations

from datetime import datetime, timezone

from slcloud.errors import Rejected
from slcloud.githost_types import RunCred
from slcloud.vault import _tail, mask

HOSTS = ("github", "bitbucket")
USERNAMES = {"github": "x-access-token", "bitbucket": "x-bitbucket-api-token-auth"}


class GitCreds:
    """`validate(host, token, email) -> Account` is injected; the table is made by migrate."""

    def __init__(self, store, vault, validate):
        self._store, self._vault, self._validate = store, vault, validate

    def save(self, member: str, host: str, token: str, email: str | None = None, source: str = "pat") -> dict:
        if host not in HOSTS:
            raise Rejected(f"unsupported host: {host}")
        try:
            acct = self._validate(host, token, email)
        except Rejected as e:
            raise Rejected(mask(str(e), [token])) from None
        last4 = _tail(token)
        # One statement: the member check and the write are atomic, so a removal that lands while the host
        # check is pending can't be undone by this upsert (removal deletes the rows; started_by keeps the id).
        wrote = self._store.exec(
            "INSERT INTO git_credentials(member,host,ciphertext,last4,login,name,email,source,expires_at,set_at) "
            "SELECT ?,?,?,?,?,?,?,?,?,? WHERE EXISTS "
            "(SELECT 1 FROM members WHERE id=? AND COALESCE(removed,0)=0) "
            "ON CONFLICT(member,host) DO UPDATE SET ciphertext=excluded.ciphertext, "
            "last4=excluded.last4, login=excluded.login, name=excluded.name, email=excluded.email, "
            "source=excluded.source, expires_at=excluded.expires_at, set_at=excluded.set_at",
            (member, host, self._vault.seal(token), last4, acct.login, acct.name, email, source,
             acct.expires_at, datetime.now(timezone.utc).isoformat(), member))
        if not wrote:
            raise Rejected("no such member")
        return {"host": host, "login": acct.login, "last4": last4, "source": source,
                "expires_at": acct.expires_at}

    def list(self, member: str) -> list[dict]:
        return self._store.query(
            "SELECT host, login, last4, source, expires_at, set_at FROM git_credentials "
            "WHERE member=? ORDER BY host", (member,))

    def delete(self, member: str, host: str) -> bool:
        return self._store.exec("DELETE FROM git_credentials WHERE member=? AND host=?", (member, host)) > 0

    def delete_all(self, member: str) -> int:
        return self._store.exec("DELETE FROM git_credentials WHERE member=?", (member,))

    def for_run(self, member: str, host: str) -> RunCred | None:
        rows = self._store.query(
            "SELECT ciphertext, login, name, email FROM git_credentials WHERE member=? AND host=?", (member, host))
        if not rows or host not in USERNAMES:
            return None
        r = rows[0]
        m = self._store.query("SELECT email, handle FROM members WHERE id=?", (member,))
        email = r["email"] or (m[0]["email"] if m else None) or None
        name = r["name"] or r["login"] or (m[0]["handle"] if m else "")
        return RunCred(host, self._vault.unseal(r["ciphertext"]), r["login"] or "", name, USERNAMES[host], email)
