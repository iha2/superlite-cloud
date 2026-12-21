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
    preview_domain: str = ""
    sandbox_network: str = ""
    sandbox_subnet: str = ""


def load_settings(env: dict[str, str]) -> Settings:
    key = env.get("SLCLOUD_MASTER_KEY", "")
    if not key:
        raise ValueError("SLCLOUD_MASTER_KEY is required")
    data = env.get("SLCLOUD_DATA", "/data")
    sandbox = env.get("SLCLOUD_SANDBOX", "docker")
    if sandbox not in ("docker", "process"):
        raise ValueError("SLCLOUD_SANDBOX must be docker or process")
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
        preview_domain=(env.get("SLCLOUD_PREVIEW_DOMAIN") or f"preview.{host}").lower(),
        sandbox_network=env.get("SLCLOUD_SANDBOX_NETWORK", ""),
        sandbox_subnet=env.get("SLCLOUD_SANDBOX_SUBNET", ""),
    )
