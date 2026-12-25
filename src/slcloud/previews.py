"""Run previews: host parsing, URLs, detection, signed tokens and the live-sandbox registry."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlsplit

# --- hosts ---------------------------------------------------------------

_LABEL = re.compile(r"([0-9a-f]{12})-([1-9][0-9]{0,4})")


def _ascii_digits(s: str) -> bool:
    return s.isascii() and s.isdigit()


def parse_preview_host(host: str, domain: str) -> tuple[str, int] | None:
    host = host.strip().lower()
    if not host.isascii() or any(c.isspace() for c in host) or host.count(":") > 1:
        return None
    if ":" in host:
        host, _, hp = host.partition(":")
        if not _ascii_digits(hp):
            return None
    suffix = "." + domain.lower()
    if not host.endswith(suffix):
        return None
    m = _LABEL.fullmatch(host[: -len(suffix)])
    if not m:
        return None
    port = int(m.group(2))
    if not 1 <= port <= 65535:
        return None
    return "t_" + m.group(1), port


def preview_url(task_id: str, port: int, domain: str, scheme: str = "http",
                host_port: int | None = None) -> str:
    hp = f":{host_port}" if host_port else ""
    return f"{scheme}://{task_id.removeprefix('t_')}-{port}.{domain}{hp}/"


def _valid_port(port) -> bool:
    return type(port) is int and 1 <= port <= 65535


def previews_for(task_id: str, events: list[dict], live: bool, domain: str,
                 scheme: str = "http", host_port: int | None = None) -> list[dict]:
    found: dict[int, str] = {}
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "preview":
            continue
        d = e.get("data")
        if not isinstance(d, dict):
            continue
        port = d.get("port")
        if not _valid_port(port):
            continue
        found[port] = str(d.get("label") or "")
    return [{"port": p, "label": lb, "url": preview_url(task_id, p, domain, scheme, host_port),
             "live": live} for p, lb in found.items()]


def bare_host(host: str) -> str:
    """Canonical host claim: lowercased, any :port removed."""
    host = host.strip().lower()
    head, sep, tail = host.rpartition(":")
    return head if sep and _ascii_digits(tail) else host


def preview_domain(settings) -> str:
    if settings.preview_domain:
        return settings.preview_domain
    return "preview." + (urlsplit(settings.public_url).hostname or "localhost").lower()


def url_template(settings) -> str:
    u = urlsplit(settings.public_url)
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme or 'http'}://{{id}}-{{port}}.{preview_domain(settings)}{port}/"


# --- detection -----------------------------------------------------------

# An announce is `superlite-cli preview <port> [label]` (bare, any path ending in superlite-cli, or the
# plugin's quoted-path form `bash "$SUPERLITE/.../superlite-cli" preview`) at a command position:
# `_commands` splits the call into simple commands at unquoted `; & | && || ( ) { }` and newlines,
# joins `\<newline>` continuations, drops unquoted `#` comments, skips heredoc bodies (`<<`, `<<-`, quoted
# or not; not `<<<`, nor `<<` inside `$((...))`/`((...))` arithmetic) through their delimiter line, and
# parses `$(...)`/`` `...` `` (quoted or not; in the outer command each is one word) and
# `bash|sh|zsh -c '...'` bodies (Codex wraps commands so) as commands of their own (nesting beyond
# _NEST_MAX levels is not looked into).
# `_PATTERN` then needs the CLI first in a command, after only `VAR=val` assignments, `env`/`exec`/
# `command`/`nohup`, shell keywords (`then`, `do`...) or `bash`/`sh`. So `echo superlite-cli preview 3000`,
# `grep ... superlite-cli preview` and comments never match. A CLI path held in a variable
# (`bash "$CLI" preview 3000`) is not recognised. The label (group 2) runs to a redirect `<`/`>` or the end
# of the command; `_label_of` then drops a fd number glued to that redirect after a space
# (`dashboard 2>&1` -> "dashboard", `v2>log` -> "v2"). Every part is linear: no lazy/nested quantifier
# can backtrack over the label. Only the first _TARGET_MAX characters of a call are parsed
# (announcements are short; this bounds the work on huge generated scripts).
_PATTERN = re.compile(
    r"^\s*(?:(?:[A-Za-z_][A-Za-z0-9_]*=\S*|env|exec|command|nohup|then|do|else|elif|if|while|until|!)\s+)*"
    r"(?:(?:\S*/)?(?:bash|sh|zsh)\s+)?[\"']?(?:[^\s\"';&|]*/)?superlite-cli[\"']?"
    r"\s+preview\s+([1-9][0-9]{0,4})(?![0-9])(?:\s+([^<>]*))?(?=$|[<>])",
    re.S,
)
_WRAP = re.compile(r"^\s*(?:\S*/)?(?:bash|sh|zsh|dash)\s+(?:-[A-Za-z]+\s+)*-[A-Za-z]*c[A-Za-z]*\s+$")
_WRAP_MAX = 256  # chunks; a `bash -lc ` prefix is far shorter, so longer buffers skip the regex
_NEST_MAX = 16
_ARITH_MAX = 256  # an arithmetic body longer than this is not looked for (keeps unclosed `$((` runs linear)
_TARGET_MAX = 16384


def _label_of(match: re.Match) -> str:
    raw = match.group(2) or ""
    if match.end() < len(match.string) and raw[-1:].isdigit():  # ends at a redirect: `... 2>&1`
        head = raw.rstrip("0123456789")
        if not head or head[-1].isspace():
            raw = head
    return raw


def _arith_end(text: str, j: int) -> int:
    """Index after the `))` closing an arithmetic `((` whose body starts at j, or -1 if it is not one."""
    depth = 0
    stop = min(len(text), j + _ARITH_MAX)
    while j < stop:
        ch = text[j]
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0:
                return j + 2 if text.startswith("))", j) else -1
            depth -= 1
        j += 1
    return -1


def _subst_end(text: str, j: int) -> int:
    """Index of the `)` closing a `$(` whose body starts at j (quote-aware), or len(text)."""
    depth = 1
    while j < len(text):
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "'":
            k = text.find("'", j + 1)
            j = len(text) if k < 0 else k + 1
            continue
        if ch == '"':
            k = _dq_end(text, j + 1)
            j = len(text) if k < 0 else k + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return len(text)


def _tick_end(text: str, j: int) -> int:
    while j < len(text):
        if text[j] == "\\":
            j += 2
            continue
        if text[j] == "`":
            return j
        j += 1
    return len(text)


def _commands(text: str, nest: int = 0) -> list[str]:
    """The simple commands of a shell line, in order, with comments dropped and `sh -c` bodies opened."""
    out: list[str] = []
    buf: list[str] = []
    if nest > _NEST_MAX:
        return out

    def flush():
        seg = "".join(buf).strip()
        if seg:
            out.append(seg)
        buf.clear()

    i, n, dq = 0, len(text), False
    heredocs: list[tuple[str, bool]] = []  # (delimiter, strip tabs) whose bodies start at the next newline
    while i < n:
        ch = text[i]
        if ch == "\n" and heredocs and not dq:
            flush()
            i = _skip_heredocs(text, i + 1, heredocs)
            heredocs.clear()
            continue
        if ch == "\\" and text.startswith("\n", i + 1):
            i += 2  # line continuation: outside single quotes the pair is removed
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(text[i:i + 2])
            i += 2
            continue
        if text.startswith("$((", i) or (text.startswith("((", i) and not dq and (not buf or buf[-1][-1:].isspace())):
            start = i + (3 if ch == "$" else 2)
            end = _arith_end(text, start)
            if end > 0:
                buf.append(text[i:end])  # arithmetic: `<<` is a shift, nothing inside runs
                i = end
                continue
        if dq:
            if ch == '"':
                dq = False
                buf.append(ch)
            elif text.startswith("$(", i) or ch == "`":
                # command substitution runs even inside double quotes: its body is a fresh command line
                start = i + (2 if ch == "$" else 1)
                close = _subst_end(text, start) if ch == "$" else _tick_end(text, start)
                out.extend(_commands(text[start:close], nest + 1))
                buf.append(text[i:close + 1])
                i = close + 1
                continue
            else:
                buf.append(ch)
            i += 1
            continue
        if ch in "'\"":
            if len(buf) <= _WRAP_MAX and _WRAP.match("".join(buf)):
                close = text.find("'", i + 1) if ch == "'" else _dq_end(text, i + 1)
                if close < 0:
                    close = n
                body = text[i + 1:close]
                if ch == '"':
                    body = re.sub(r'\\(["\\$`])', r"\1", body)
                buf.clear()
                out.extend(_commands(body, nest + 1))
                i = close + 1
                continue
            if ch == "'":
                close = text.find("'", i + 1)
                if close < 0:
                    close = n
                buf.append(text[i:close + 1])
                i = close + 1
                continue
            dq = True
            buf.append(ch)
            i += 1
            continue
        at_word = not buf or buf[-1][-1:].isspace()
        if ch == "#" and at_word:
            nl = text.find("\n", i)
            i = n if nl < 0 else nl
            continue
        if text.startswith("<<<", i):
            buf.append("<<<")  # a herestring, not a heredoc
            i += 3
            continue
        if text.startswith("<<", i):
            end, delim, strip = _heredoc_op(text, i)
            if delim:
                heredocs.append((delim, strip))
                buf.append(text[i:end])  # stays in the command, so a label still ends at `<`
                i = end
                continue
        if ch == "&" and buf and buf[-1][-1:] in "<>":
            buf.append(ch)  # >&, <& are redirects, not separators
        elif text.startswith("$(", i) or ch == "`":
            # unquoted command substitution: its body is a command line of its own, and in the outer
            # command it is one word (`echo $(date) superlite-cli ...` stays one `echo` command)
            start = i + (2 if ch == "$" else 1)
            close = _subst_end(text, start) if ch == "$" else _tick_end(text, start)
            out.extend(_commands(text[start:close], nest + 1))
            buf.append("_")
            i = close + 1
            continue
        elif ch in ";&|()\n" or (ch in "{}" and at_word and (i + 1 >= n or text[i + 1].isspace() or ch == "}")):
            flush()
        else:
            buf.append(ch)
        i += 1
    flush()
    return out


def _heredoc_op(text: str, i: int) -> tuple[int, str, bool]:
    """Parse `<<[-] word` at i: (end index, delimiter with quotes removed or "" if none, strip tabs)."""
    j = i + 2
    strip = j < len(text) and text[j] == "-"
    j += strip
    while j < len(text) and text[j] in " \t":
        j += 1
    word: list[str] = []
    while j < len(text) and not text[j].isspace() and text[j] not in ";&|()<>":
        ch = text[j]
        if ch in "'\"":
            close = text.find(ch, j + 1)
            if close < 0:
                close = len(text)
            word.append(text[j + 1:close])
            j = close + 1
        elif ch == "\\" and j + 1 < len(text):
            word.append(text[j + 1])
            j += 2
        else:
            word.append(ch)
            j += 1
    return j, "".join(word), strip


def _skip_heredocs(text: str, i: int, heredocs: list[tuple[str, bool]]) -> int:
    """Skip each heredoc body in turn from i, through its delimiter line; return the index after it."""
    for delim, strip in heredocs:
        while i < len(text):
            nl = text.find("\n", i)
            end = len(text) if nl < 0 else nl
            line = text[i:end]
            i = end + 1
            if (line.lstrip("\t") if strip else line) == delim:
                break
    return min(i, len(text))


def _dq_end(text: str, i: int) -> int:
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return i
        i += 1
    return -1


# Shell tool names by driver: Claude/Codex "Bash", Cursor its tool_call key, Gemini its ACP kind.
_BASH_TOOLS = {"bash", "shell", "run_shell_command", "command_execution", "shelltoolcall", "execute"}
_LABEL_MAX = 60


def _clean_label(raw):
    if not raw:
        return ""
    text = "".join(ch for ch in raw if unicodedata.category(ch)[0] != "C").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text[:_LABEL_MAX].strip()


def detect_previews(event: dict) -> list[tuple[int, str]]:
    """Every (port, label) announced by one Bash tool call, in order (`a; b` announces both)."""
    if not isinstance(event, dict) or event.get("kind") != "tool":
        return []
    tool = event.get("tool")
    if not isinstance(tool, str) or tool.lower() not in _BASH_TOOLS:
        return []
    target = event.get("target")
    if not isinstance(target, str):
        return []
    found = []
    for cmd in _commands(target[:_TARGET_MAX]):
        match = _PATTERN.match(cmd)
        if match and 1 <= int(match.group(1)) <= 65535:
            found.append((int(match.group(1)), _clean_label(_label_of(match))))
    return found


def detect_preview(event: dict) -> tuple[int, str] | None:
    """The first preview announced by one Bash tool call, or None."""
    found = detect_previews(event)
    return found[0] if found else None


# --- tokens --------------------------------------------------------------

_MAX = 4096


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def preview_key(master_key: str) -> bytes:
    return hmac.new(master_key.encode(), b"slc-preview", hashlib.sha256).digest()


def session_ref(key: bytes, sid_hash: str) -> str:
    """A non-secret reference to one web session for preview tokens: a keyed hash of its stored sid hash.

    Tokens and the `slc_preview` cookie carry this, never the sid (a credential) nor its sid_hash (the
    session table key), so a leaked preview cookie neither signs anyone in nor names the session row."""
    return hmac.new(key, b"slc-session:" + sid_hash.encode(), hashlib.sha256).hexdigest()[:32]


def session_live(store, key: bytes, member: str, ref: str, now: float) -> bool:
    """True while the web session `ref` points at still exists, is unexpired and belongs to `member`."""
    if not isinstance(ref, str) or not ref or not isinstance(member, str):
        return False
    rows = store.query("SELECT sid_hash FROM web_sessions WHERE member=? AND expires>=?", (member, now))
    return any(hmac.compare_digest(session_ref(key, r["sid_hash"]), ref) for r in rows)


def sign(key: bytes, payload: dict, ttl_s: int, now: float) -> str:
    body = {**payload, "exp": now + ttl_s}
    p = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    return p + "." + _b64(hmac.new(key, p.encode("ascii"), hashlib.sha256).digest())


def verify(key: bytes, token: str, now: float) -> dict | None:
    try:
        if not isinstance(token, str) or len(token) > _MAX or not token.isascii():
            return None
        p, dot, s = token.partition(".")
        if not dot or not p or not s or "." in s:
            return None
        want = _b64(hmac.new(key, p.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(want.encode(), s.encode()):
            return None
        body = json.loads(_unb64(p))
        exp = body.pop("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)) or now >= exp:
            return None
        return body
    except Exception:
        return None


# --- live-sandbox registry -----------------------------------------------

def record_sandbox(store, task_id: str, container: str, attempt: tuple | None = None) -> None:
    """With `attempt` (worker id, reopen count), record only while the run is running as that attempt:
    one write, so a registration that comes late cannot follow the removal of its sandbox."""
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sql = "INSERT OR REPLACE INTO sandboxes(task, container, started) SELECT ?,?,?"
    params = (task_id, container, started)
    if attempt is not None:
        sql += (" WHERE EXISTS(SELECT 1 FROM tasks WHERE id=? AND status='running' AND worker IS ? "
                "AND COALESCE(reopens,0)=?)")
        params += (task_id, *attempt)
    store.exec(sql, params)


# A row is recorded as `docker run` is started, so a fresh row may name a container the runtime does
# not know yet; rows younger than this are never cleared.
SANDBOX_GRACE_S = 120


def clear_dead_sandboxes(store, live_names, now: datetime | None = None) -> None:
    """Drop rows whose container is dead: absent from the runtime or exited, and recorded more than
    SANDBOX_GRACE_S ago. Called at worker start. Rows are read before `live_names()` is called, so a
    row recorded during the probe is never judged by it. If `live_names` raises (runtime unreachable),
    nothing is cleared."""
    rows = store.query("SELECT task, container, started FROM sandboxes")
    live = live_names()
    now = now or datetime.now(timezone.utc)
    for r in rows:
        if r["container"] in live:
            continue
        try:
            started = datetime.fromisoformat(r["started"])
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            started = None
        if started is not None and (now - started).total_seconds() < SANDBOX_GRACE_S:
            continue
        clear_sandbox(store, r["task"], r["container"])


def clear_sandbox(store, task_id: str, container: str) -> None:
    store.exec("DELETE FROM sandboxes WHERE task=? AND container=?", (task_id, container))


def live_container(store, task_id: str) -> str | None:
    rows = store.query("SELECT container FROM sandboxes WHERE task=?", (task_id,))
    return rows[0]["container"] if rows else None


def announced_ports(store, task_id: str) -> set[int]:
    ports: set[int] = set()
    for r in store.query("SELECT data FROM events WHERE task=? AND kind='preview'", (task_id,)):
        try:
            d = json.loads(r["data"])
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict) and _valid_port(d.get("port")):
            ports.add(d["port"])
    return ports
