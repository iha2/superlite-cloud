"""Settings loader."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    data_dir: str
    db_path: str
    work_dir: str
    master_key: str
    public_url: str = "http://localhost:8787"
    sandbox: str = "docker"
    worker_image: str = "slcloud-worker:0.1.0"
    gvisor: bool = False
    web_url: str = "http://web:3000"
    internal_url: str = "http://server:8787"
    github_client_id: str | None = None
    github_client_secret: str | None = None
    retain_hours: int = 12
    run_idle_minutes: float = 60  # fail an agent run after this long with no output line; 0 = off
    run_max_hours: float = 0  # optional wall-clock cap on one agent attempt; 0 = no cap
    nudge_background_seconds: float = 30  # a nudge moves a tool call this old to the background; 0 = never
    preview_domain: str = ""
    sandbox_network: str = ""
    sandbox_subnet: str = ""
    max_runs: int | None = None  # None = automatic, see capacity.limit
    require_pr: bool = False  # a run is done only once its PR is open; load_settings always sets it
    adversary: bool = True
    background_remind_minutes: float = 15  # remind an agent that only waits on background work; 0 = off
    background_max_hours: float = 2  # stop background work after this long; 0 = off


def _limit(env: dict[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    try:
        v = float(raw) if raw else default
    except ValueError:
        v = -1
    if not v >= 0 or v == float("inf"):
        raise ValueError(f"{name} must be a number >= 0")
    return v


def _max_runs(env: dict[str, str]) -> int | None:
    raw = env.get("SLCLOUD_MAX_RUNS", "").strip()
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or int(raw) < 1:
        raise ValueError("SLCLOUD_MAX_RUNS must be a whole number >= 1")
    return int(raw)


def load_settings(env: dict[str, str]) -> Settings:
    key = env.get("SLCLOUD_MASTER_KEY", "")
    if not key:
        raise ValueError("SLCLOUD_MASTER_KEY is required")
    data = env.get("SLCLOUD_DATA", "/data")
    sandbox = env.get("SLCLOUD_SANDBOX", "docker")
    if sandbox not in ("docker", "process"):
        raise ValueError("SLCLOUD_SANDBOX must be docker or process")
    raw = env.get("SLCLOUD_RETAIN_HOURS", "").strip()
    try:
        retain = int(raw) if raw else 12
    except ValueError:
        retain = -1
    if retain < 0:
        raise ValueError("SLCLOUD_RETAIN_HOURS must be a whole number >= 0")
    public = env.get("SLCLOUD_URL", "http://localhost:8787")
    host = urlsplit(public).hostname or "localhost"
    return Settings(
        data_dir=data,
        db_path=f"{data}/slcloud.db",
        work_dir=env.get("SLCLOUD_WORK") or f"{data}/work",
        master_key=key,
        public_url=public,
        sandbox=sandbox,
        worker_image=env.get("SLCLOUD_WORKER_IMAGE", "slcloud-worker:0.1.0"),
        gvisor=env.get("SLCLOUD_GVISOR", "") in ("1", "true", "yes"),
        web_url=env.get("SLCLOUD_WEB_URL") or "http://web:3000",
        internal_url=env.get("SLCLOUD_INTERNAL_URL") or "http://server:8787",
        github_client_id=env.get("SLCLOUD_GITHUB_CLIENT_ID") or None,
        github_client_secret=env.get("SLCLOUD_GITHUB_CLIENT_SECRET") or None,
        retain_hours=retain,
        run_idle_minutes=_limit(env, "SLCLOUD_RUN_IDLE_MINUTES", 60),
        run_max_hours=_limit(env, "SLCLOUD_RUN_MAX_HOURS", 0),
        nudge_background_seconds=_limit(env, "SLCLOUD_NUDGE_BACKGROUND_SECONDS", 30),
        preview_domain=(env.get("SLCLOUD_PREVIEW_DOMAIN") or f"preview.{host}").lower(),
        sandbox_network=env.get("SLCLOUD_SANDBOX_NETWORK", ""),
        sandbox_subnet=env.get("SLCLOUD_SANDBOX_SUBNET", ""),
        max_runs=_max_runs(env),
        require_pr=True,
        adversary=env.get("SLCLOUD_ADVERSARY", "").strip().lower() not in ("off", "0", "false", "no"),
        background_remind_minutes=_limit(env, "SLCLOUD_BACKGROUND_REMIND_MINUTES", 15),
        background_max_hours=_limit(env, "SLCLOUD_BACKGROUND_MAX_HOURS", 2),
    )
