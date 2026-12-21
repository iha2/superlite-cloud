"""probe_entry.build(): zero-arg, imports the way the adapter does, serves seeded preview routes."""
import http.client
import json
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _get(srv, path):
    host, port = srv.server_address[:2]
    c = http.client.HTTPConnection(host, port, timeout=10)
    try:
        c.request("GET", path)
        r = c.getresponse()
        return r.status, r.read().decode("utf-8", "replace")
    finally:
        c.close()


def test_build_via_adapter_import_path_serves_seeded_run():
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    import importlib

    srv = importlib.import_module("tests.probe_entry").build()  # the exact `serve=` string, no arguments
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        assert _get(srv, "/api/health")[0] == 200
        status, body = _get(srv, "/web/api/runs/probe/demo")
        assert status == 200
        previews = json.loads(body)["previews"]
        assert [(p["port"], p["label"], p["live"]) for p in previews] == [(3000, "web", True)]
    finally:
        srv.shutdown()
        t.join(10)
        srv.server_close()
