"""Worker-published inventory of the actual task sandbox."""
from __future__ import annotations

import json
import os
import time
import uuid

from .sandbox import Job
from .setup import AGENTS

MAX_AGE = 180
REQUEST_POLL = 1
REFRESH_INTERVAL = 60
_FILE = "worker-inventory.json"
_REQUEST_FILE = "worker-inventory.request"


def publish(settings, runner) -> None:
    workdir = os.path.join(settings.work_dir, ".inventory")
    os.makedirs(workdir, exist_ok=True)
    versions = {}
    for name in AGENTS:
        executable = "cursor-agent" if name == "cursor" else name
        try:
            result = runner.run(Job(settings.worker_image, [executable, "--version"], {}, workdir, timeout_s=15))
        except FileNotFoundError:
            if settings.sandbox == "docker":
                raise
            versions[name] = None
            continue
        if result.timed_out or (settings.sandbox == "docker" and result.code == 125):
            raise RuntimeError("sandbox inventory probe failed")
        lines = result.stdout.strip().splitlines()
        versions[name] = (lines[0].strip() if lines else "") if result.code == 0 else None
    data = {"at": time.time(), "versions": versions}
    path = os.path.join(settings.data_dir, _FILE)
    staging = f"{path}.{uuid.uuid4().hex}"
    try:
        with open(staging, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(staging, path)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


def read(data_dir: str) -> dict[str, str | None] | None:
    try:
        with open(os.path.join(data_dir, _FILE), encoding="utf-8") as f:
            data = json.load(f)
        age = time.time() - data["at"]
        versions = data["versions"]
        if not 0 <= age <= MAX_AGE or not isinstance(versions, dict):
            return None
        if any(n not in versions or (versions[n] is not None and
                                     not isinstance(versions[n], str))
               for n in AGENTS):
            return None
        return {name: versions[name] for name in AGENTS}
    except (OSError, ValueError, TypeError, KeyError):
        return None


def maintain(settings, runner, stop) -> None:
    def probe() -> None:
        try:
            publish(settings, runner)
        except Exception:  # probing must not stop task execution; old data expires
            pass

    probe()
    next_refresh = time.monotonic() + REFRESH_INTERVAL
    request_path = os.path.join(settings.data_dir, _REQUEST_FILE)
    while not stop.is_set():
        try:
            with open(request_path, encoding="utf-8") as f:
                request_id = f.read()
        except OSError:
            request_id = None
        if time.monotonic() >= next_refresh:
            probe()
            next_refresh = time.monotonic() + REFRESH_INTERVAL
        if request_id is not None:
            if read(settings.data_dir) is None:
                probe()
                next_refresh = time.monotonic() + REFRESH_INTERVAL
            try:
                with open(request_path, encoding="utf-8") as f:
                    current_request = f.read()
                if current_request == request_id:
                    os.unlink(request_path)
            except OSError:
                pass
        stop.wait(REQUEST_POLL)


def request(data_dir: str) -> None:
    """Ask the worker to refresh its inventory through the shared data volume."""
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, _REQUEST_FILE)
    staging = f"{path}.{uuid.uuid4().hex}"
    try:
        with open(staging, "w", encoding="utf-8") as f:
            f.write(uuid.uuid4().hex)
        os.replace(staging, path)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)
