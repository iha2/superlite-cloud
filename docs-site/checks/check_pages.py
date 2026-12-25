#!/usr/bin/env python3
"""Validate docs pages against the real superlite cloud code."""
import argparse
import os
import re
import sys
from pathlib import Path

BASE = "/superlite-cloud"
GUIDE = {"start", "use", "run", "server"}
MAX_WORDS = 900
TLDR = ":::tip[TL;DR]"
TLDR_WORDS = 60
MERMAID_TYPES = ("flowchart", "sequenceDiagram", "stateDiagram-v2", "gitGraph")
SCREENS = {"slcloud-init", "cloud-login", "submit-task", "runs-list", "watch-pane",
           "attach-nudge", "give-run", "run-branch", "signin-page"}
SITE = Path(__file__).resolve().parent.parent
SUPERLITE_COMMANDS = {"runs", "watch", "attach", "detach", "give"}
SUPERLITE_CLI = {"cloud"}
TOKEN_RE = re.compile(r"slc_\w{20,}")


def is_main(path):
    return (Path(path) / "src" / "slcloud" / "cli.py").is_file()


def resolve_main(arg=None):
    """Repo root: --main, else env SUPERLITE_MAIN, else <site>/.. when it holds the code, else <site>/_main."""
    if arg:
        return Path(arg)
    if os.environ.get("SUPERLITE_MAIN"):
        return Path(os.environ["SUPERLITE_MAIN"])
    if is_main(SITE.parent):
        return SITE.parent
    if is_main(SITE / "_main"):
        return SITE / "_main"
    return SITE.parent


def _read(path):
    p = Path(path)
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def _norm_route(route):
    r = re.sub(r"\{[^}]*\}|<[^>]*>", "{}", route)
    return r.rstrip("/.,:;") or "/"


def _known_route(route, routes):
    """True when a real route matches: equal, or each `{}` segment of a real route stands for any segment."""
    if route in routes:
        return True
    parts = route.split("/")
    return any(len(p) == len(parts) and all(a == b or a == "{}" for a, b in zip(p, parts))
               for p in (r.split("/") for r in routes))


def real_names(main_dir):
    m = Path(main_dir)
    src = m / "src" / "slcloud"
    cli = _read(src / "cli.py")
    cmds = set(re.findall(r"""\bcmd(?:\[0\])?\s*==\s*["']([a-z][a-z0-9-]*)["']""", cli))
    for group in re.findall(r"\bcmd(?:\[0\])?\s+in\s*\(([^)]*)\)", cli):
        cmds |= set(re.findall(r"""["']([a-z][a-z0-9-]*)["']""", group))
    settings = set()
    files = list(src.rglob("*.py")) + [m / "compose.yaml", m / ".env.example"]
    for f in files:
        settings |= set(re.findall(r"\bSLCLOUD_[A-Z][A-Z0-9_]*", _read(f)))
    mcp_src = _read(src / "mcp_server.py")
    fns = re.search(r"\bfns\s*=\s*\(([^)]*)\)", mcp_src)
    if fns:
        mcp = set(re.findall(r"[A-Za-z_]\w*", fns.group(1)))
    else:
        body = mcp_src.split("def tools(", 1)[-1].split("def build_mcp", 1)[0]
        mcp = set(re.findall(r"^    def (\w+)\(", body, re.M)) - {"guard", "ws"}
    route_re = r"""@\w+\.(?:get|post|put|delete|patch|head|options|api_route)\(\s*["'](/api[^"']*)["']"""
    routes = {_norm_route(r) for f in sorted(src.glob("*.py")) for r in re.findall(route_re, _read(f))}
    any_re = r"""@\w+\.(?:get|post|put|delete|patch|head|options|api_route)\(\s*["']([^"']*)["']"""
    for f in sorted(src.glob("*.py")):  # routers built with APIRouter(prefix="/api/...")
        text = _read(f)
        for prefix in re.findall(r"""APIRouter\(\s*prefix\s*=\s*["'](/api[^"']*)["']""", text):
            routes |= {_norm_route(prefix + r) for r in re.findall(any_re, text)}
    web_routes = set()  # the cookie API, mounted under /web/api (webapi.PREFIX): its own namespace
    for f in sorted((src / "webapi").glob("*.py")):
        web_routes |= {_norm_route("/web/api" + r) for r in re.findall(any_re, _read(f)) if r.startswith("/")}
    return {"slcloud": cmds, "settings": settings, "mcp": mcp, "routes": routes, "web_routes": web_routes,
            "superlite": set(SUPERLITE_COMMANDS), "superlite_cli": set(SUPERLITE_CLI)}


def _split(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            nl = text.find("\n", end + 1)
            return text[nl + 1:] if nl != -1 else ""
    return text


def _fences(body):
    """Return (prose_lines, blocks); blocks are (lang, content)."""
    prose, blocks, cur, lang = [], [], None, ""
    for line in body.split("\n"):
        s = line.strip()
        if cur is None:
            if s.startswith("```"):
                cur, lang = [], s[3:].strip()
            else:
                prose.append(line)
        elif s.startswith("```"):
            blocks.append((lang, "\n".join(cur)))
            cur = None
        else:
            cur.append(line)
    return prose, blocks


def _tldr_problem(body):
    """Problem text for the TL;DR aside (first non-blank body line, `import` lines skipped), else None."""
    lines = body.split("\n")
    i = next((n for n, l in enumerate(lines) if l.strip() and not l.startswith("import ")), None)
    if i is None or lines[i].strip() != TLDR:
        return "no :::tip[TL;DR] aside first"
    inner = []
    for l in lines[i + 1:]:
        if l.strip() == ":::":
            break
        inner.append(l)
    else:
        return "TL;DR aside not closed"
    if len(re.findall(r"\S+", " ".join(inner))) > TLDR_WORDS:
        return f"TL;DR over {TLDR_WORDS} words"
    return None


def _diagram_before_heading(body):
    """True when a mermaid or text fence opens before the first `## ` heading outside fences."""
    infence = False
    for line in body.split("\n"):
        s = line.strip()
        if s.startswith("```"):
            if not infence and s[3:].strip().split(" ")[0] in ("mermaid", "text"):
                return True
            infence = not infence
        elif not infence and line.startswith("## "):
            return False
    return False


def _mermaid_type(content):
    for l in content.split("\n"):
        s = l.strip()
        if s and not s.startswith("%%"):
            return s.split()[0]
    return ""


def _link_ok(docs, target):
    path = re.split(r"[#?]", target, maxsplit=1)[0]
    rel = path[len(BASE):].strip("/")
    if not rel:
        return any((docs / f"index{e}").exists() for e in (".md", ".mdx"))
    for e in (".md", ".mdx"):
        if (docs / f"{rel}{e}").exists() or (docs / rel / f"index{e}").exists():
            return True
    return False


def _pages(docs):
    return [(p, p.relative_to(docs)) for p in sorted(list(docs.rglob("*.md")) + list(docs.rglob("*.mdx")))]


def _links(text):
    """Site-absolute targets under the base: Markdown links, `href="..."` attributes and `link:` values."""
    pre = re.escape(BASE)
    out = set(re.findall(rf"\]\(({pre}(?:/[^)\s]*)?)\)", text))
    out |= set(re.findall(rf"""\bhref=["']({pre}(?:/[^"']*)?)["']""", text))
    out |= set(re.findall(rf"""^\s*(?:-\s+)?link:\s*["']?({pre}(?:/[^\s"']*)?)""", text, re.M))
    return sorted(out)


def _bad_base_links(text):
    """Site-absolute Markdown links that skip the base path."""
    pre = re.escape(BASE)
    return sorted(set(re.findall(rf"\]\((?!//|{pre}(?:[/#?)]))(/[^)\s]*)\)", text)))


def _table_names(body):
    """Bare names in the first column of Markdown tables, header and separator rows skipped."""
    out = []
    for line in body.split("\n"):
        s = line.strip()
        if not s.startswith("|"):
            continue
        cell = s.strip("|").split("|", 1)[0].strip()
        if not cell or set(cell) <= set("-: "):
            continue
        m = re.fullmatch(r"`([^`]+)`", cell)
        if m:
            out.append(m.group(1))
    return out


def _screen_problems(text):
    """Screen names outside the fixed list, and screens with no italic caption line."""
    out = []
    lines = text.split("\n")
    for n, line in enumerate(lines):
        for name in re.findall(r"assets/screens/([\w.-]+?)\.png", line):
            if name not in SCREENS:
                out.append(f"screen {name} not in the screen list")
            elif re.match(r"^\s*!\[", line):
                nxt = next((l.strip() for l in lines[n + 1:] if l.strip()), "")
                if not re.fullmatch(r"\*[^*].*\*|_[^_].*_", nxt):
                    out.append(f"screen {name} has no italic caption line after it")
    return out


def check(docs_dir, main_dir):
    docs = Path(docs_dir)
    names = real_names(main_dir)
    problems = []
    for p, rel in _pages(docs):
        r = rel.as_posix()
        group = rel.parts[0]
        index = rel.stem == "index" and len(rel.parts) == 1
        text = p.read_text(encoding="utf-8")
        body = _split(text)
        prose_lines, blocks = _fences(body)
        guide = group in GUIDE and rel.stem != "index"
        if not index:
            bad = _tldr_problem(body)
            if bad:
                problems.append(f"{r}: {bad}")
        if guide:
            if not _diagram_before_heading(body):
                problems.append(f"{r}: no diagram before the first ## heading")
            if not any(l.startswith("## Example") for l in prose_lines):
                problems.append(f"{r}: no ## Example section")
        prose = [l for l in prose_lines
                 if not l.strip().startswith("|") and not l.startswith("#")
                 and not l.startswith("import ") and l.strip() != ":::"
                 and not re.match(r"^\s*(\d+\.\s+|[-*]\s+)?!\[", l)]
        words = len(re.findall(r"\S+", " ".join(prose)))
        if words > MAX_WORDS and not index:
            problems.append(f"{r}: {words} prose words (max {MAX_WORDS})")
        for lang, content in blocks:
            if lang == "mermaid":
                t = _mermaid_type(content)
                if t not in MERMAID_TYPES:
                    problems.append(f"{r}: mermaid type {t} not allowed")
        code = "\n".join([c for _, c in blocks] + re.findall(r"`([^`\n]+)`", "\n".join(prose_lines)))
        for c in sorted(set(re.findall(r"(?<![\w/.:-])slcloud ([a-z][a-z0-9-]*)", code))):
            if c not in names["slcloud"]:
                problems.append(f"{r}: unknown slcloud command {c}")
        for s in sorted(set(re.findall(r"\bSLCLOUD_[A-Z][A-Z0-9_]*", text))):
            if s not in names["settings"]:
                problems.append(f"{r}: unknown setting {s}")
        for c in sorted(set(re.findall(r"/superlite:([a-z0-9-]+)", text))):
            if c not in names["superlite"]:
                problems.append(f"{r}: /superlite:{c} not a command")
        for t in sorted(set(re.findall(r"superlite-cli ([a-z0-9_-]+)", text))):
            if t not in names["superlite_cli"]:
                problems.append(f"{r}: superlite-cli {t} not a cloud command")
        # `/web/api/...` is matched whole (so its `/api/...` tail is not also read as a Bearer route)
        found = {_norm_route(x) for x in re.findall(r"(?:/web)?/api/[\w/{}<>:.-]*", text)} - {"/api", "/web/api"}
        for route in sorted(found):
            known = names.get("web_routes", set()) if route.startswith("/web/api/") else names["routes"]
            if not _known_route(route, known):
                problems.append(f"{r}: unknown route {route}")
        if r in ("reference/mcp.mdx", "reference/mcp.md"):
            for n in _table_names(body):
                if n not in names["mcp"]:
                    problems.append(f"{r}: {n} not an MCP tool")
        if TOKEN_RE.search(text):
            problems.append(f"{r}: looks like a real token (write slc_…)")
        problems.extend(f"{r}: {x}" for x in _screen_problems(text))
        for t in _links(text):
            if not _link_ok(docs, t):
                problems.append(f"{r}: link {t} not found")
        for t in _bad_base_links(text):
            problems.append(f"{r}: link {t} lacks base {BASE}/")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", required=True)
    ap.add_argument("--main", help="repo root; default env SUPERLITE_MAIN, then the site's parent, then _main")
    a = ap.parse_args()
    main_dir = resolve_main(a.main)
    if not is_main(main_dir):
        print(f"check_pages: no repo with src/slcloud at {main_dir}; pass --main or set SUPERLITE_MAIN",
              file=sys.stderr)
        return 2
    probs = check(Path(a.docs), main_dir)
    if probs:
        print("\n".join(probs))
        return 1
    print(f"check_pages: {len(_pages(Path(a.docs)))} pages ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
