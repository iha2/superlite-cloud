"""Value types for per-user git host credentials and pull requests."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Account:
    login: str
    name: str
    scopes: list[str]
    expires_at: str | None


@dataclass(repr=False)
class RunCred:
    host: str
    token: str
    login: str
    name: str
    username: str
    email: str | None = None

    def __repr__(self) -> str:
        masked = "***" + self.token[-4:] if len(self.token) > 4 else "***"
        return (
            f"RunCred(host={self.host!r}, token={masked!r}, login={self.login!r}, "
            f"name={self.name!r}, username={self.username!r}, email={self.email!r})"
        )


@dataclass
class PR:
    host: str
    url: str
    number: int
    reused: bool
