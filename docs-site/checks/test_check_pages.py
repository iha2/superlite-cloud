from pathlib import Path
import sys; sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_pages as cp
MAIN = Path(__file__).resolve().parents[2]
GOOD = ('---\ntitle: T\ndescription: d\n---\n\n:::tip[TL;DR]\nShort.\n:::\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\n'
        '## How it works\n\nRun `slcloud init` and set `SLCLOUD_URL`.\n\n## Example\n\nText.\n')
def page(tmp, body, rel="run/x.mdx"):
    p = tmp / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(body, encoding="utf-8"); return tmp
def test_real_names():
    n = cp.real_names(MAIN)
    assert {"init", "token", "key", "connect", "sync", "serve", "worker"} <= n["slcloud"]
    assert "SLCLOUD_MASTER_KEY" in n["settings"] and "submit_task" in n["mcp"]
def test_routes_outside_api_py():
    routes = cp.real_names(MAIN)["routes"]
    assert "/api/keys" in routes and "/api/runs/{}/nudge" in routes
def test_clean_page(tmp_path):
    assert cp.check(page(tmp_path, GOOD), MAIN) == []
def test_unknown_slcloud_cmd(tmp_path):
    out = cp.check(page(tmp_path, GOOD.replace("slcloud init", "slcloud frobnicate")), MAIN)
    assert len(out) == 1 and "frobnicate" in out[0]
def test_unknown_setting(tmp_path):
    assert any("SLCLOUD_NOPE" in p for p in cp.check(page(tmp_path, GOOD + "\n`SLCLOUD_NOPE`\n"), MAIN))
def test_real_token(tmp_path):
    assert cp.check(page(tmp_path, GOOD + "\nslc_abcdefghijklmnopqrstuvwx\n"), MAIN)
def test_tldr_missing(tmp_path):
    assert cp.check(page(tmp_path, GOOD.replace(":::tip[TL;DR]\nShort.\n:::\n", "")), MAIN)
def test_missing_screen(tmp_path):
    assert cp.check(page(tmp_path, GOOD + "\n![a](../../../assets/screens/nope.png)\n"), MAIN)
def test_placeholder_token_ok(tmp_path):
    assert cp.check(page(tmp_path, GOOD + "\nUse `slc_…` as the token.\n"), MAIN) == []
def test_problems_start_with_relative_path(tmp_path):
    out = cp.check(page(tmp_path, GOOD.replace("slcloud init", "slcloud nope")), MAIN)
    assert out[0].startswith("run/x.mdx: ")
def test_screen_needs_caption(tmp_path):
    img = "\n![a](../../../assets/screens/runs-list.png)\n"
    assert cp.check(page(tmp_path, GOOD + img + "\n*Your runs.*\n"), MAIN) == []
    assert any("caption" in p for p in cp.check(page(tmp_path, GOOD + img + "\nPlain text.\n"), MAIN))
def test_links_need_base(tmp_path):
    docs = page(tmp_path, GOOD + "\nSee [it](/superlite-cloud/run/y/).\n")
    page(tmp_path, GOOD, "run/y.mdx")
    assert cp.check(docs, MAIN) == []
    bad = page(tmp_path, GOOD + "\nSee [it](/run/y/) and [no](/superlite-cloud/run/zz/).\n", "run/z.mdx")
    out = cp.check(bad, MAIN)
    assert any("/run/y/" in p and "base" in p for p in out) and any("zz" in p for p in out)
def test_non_ascii_page(tmp_path):
    assert cp.check(page(tmp_path, GOOD + "\nCafé, tokens look like `slc_…` — fine.\n"), MAIN) == []
def test_unknown_route_and_mcp_tool(tmp_path):
    assert cp.check(page(tmp_path, GOOD + "\n`GET /api/tasks/{id}/events`\n"), MAIN) == []
    assert any("/api/nope" in p for p in cp.check(page(tmp_path, GOOD + "\n`/api/nope`\n"), MAIN))
    mcp = GOOD + "\n| Tool | Does |\n|---|---|\n| `submit_task` | x |\n| `bogus_tool` | y |\n"
    out = cp.check(page(tmp_path, mcp, "reference/mcp.mdx"), MAIN)
    assert any("bogus_tool" in p for p in out) and not any("submit_task" in p for p in out)
def test_superlite_names(tmp_path):
    ok = GOOD + "\n`/superlite:runs`, `/superlite:give` and `superlite-cli cloud`.\n"
    assert cp.check(page(tmp_path, ok), MAIN) == []
    out = cp.check(page(tmp_path, GOOD + "\n`/superlite:start` `superlite-cli session`\n"), MAIN)
    assert len(out) == 2
def test_index_exempt_from_tldr(tmp_path):
    assert cp.check(page(tmp_path, "---\ntitle: T\n---\n\nHello.\n", "index.mdx"), MAIN) == []
def test_web_api_and_prefixed_routes():
    n = cp.real_names(MAIN)
    assert "/web/api/me/password" in n["web_routes"] and "/web/api/git-hosts/{}/connect" in n["web_routes"]
    assert "/api/me/password" not in n["routes"]  # cookie routes stay in their own namespace
    assert "/api/git-hosts" in n["routes"]  # githost_routes.py: APIRouter(prefix="/api/git-hosts")
def test_cookie_route_is_not_a_bearer_route(tmp_path):
    """review: Copilot. A Bearer route that exists only under /web/api must be reported."""
    assert cp.check(page(tmp_path, GOOD + "\n`POST /web/api/me/password`\n"), MAIN) == []
    out = cp.check(page(tmp_path, GOOD + "\n`POST /api/me/password`\n"), MAIN)
    assert any("/api/me/password" in p for p in out)
    assert any("/web/api/nope" in p for p in cp.check(page(tmp_path, GOOD + "\n`/web/api/nope`\n"), MAIN))
def test_param_segment_matches_literal(tmp_path):
    assert cp.check(page(tmp_path, GOOD + "\n`/web/api/git-hosts/github/connect`\n"), MAIN) == []
    assert any("/api/git-hosts/github/nope" in p
               for p in cp.check(page(tmp_path, GOOD + "\n`/api/git-hosts/github/nope`\n"), MAIN))
