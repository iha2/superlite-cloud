import hmac
import inspect
import json
import re

import pytest

from slcloud import previews
from slcloud.config import Settings, load_settings
from slcloud.previews import (announced_ports, bare_host, clear_sandbox, detect_preview, live_container,
                              parse_preview_host, preview_key, preview_url, previews_for, record_sandbox,
                              sign, url_template, verify)
from slcloud.store import Store

D = "preview.localhost"


def test_parse_ok():
    assert parse_preview_host("0123456789ab-3000.preview.localhost:8787", D) == ("t_0123456789ab", 3000)
    assert parse_preview_host("0123456789ab-65535.preview.localhost", D) == ("t_0123456789ab", 65535)


@pytest.mark.parametrize("h", [
    "0123456789ab-0.preview.localhost", "0123456789ab-65536.preview.localhost",
    "0123456789ab-03000.preview.localhost", "XYZ-3000.preview.localhost",
    "a.0123456789ab-3000.preview.localhost", "0123456789ab-3000.preview.localhost.evil.com",
    "evil.com", "", "preview.localhost", "0123456789ab-3000.preview.localhost:abc",
    "0123456789ab-3000.preview.localhost:", "0123456789ab-3000.preview.localhost:1:2",
])
def test_parse_rejects(h):
    assert parse_preview_host(h, D) is None


def test_parse_case_insensitive():
    assert parse_preview_host("0123456789AB-3000.PREVIEW.LOCALHOST", D) == ("t_0123456789ab", 3000)
    assert parse_preview_host("0123456789ab-3000.preview.localhost", "PREVIEW.LOCALHOST") == ("t_0123456789ab", 3000)


def test_preview_url():
    assert preview_url("t_0123456789ab", 3000, D, "http", 8787) == "http://0123456789ab-3000.preview.localhost:8787/"
    assert preview_url("t_0123456789ab", 5173, "preview.example.com", "https") == "https://0123456789ab-5173.preview.example.com/"


def ev(port, label=None, kind="preview"):
    d = {"port": port}
    if label is not None:
        d["label"] = label
    return {"kind": kind, "data": d}


def test_previews_for():
    r = previews_for("t_0123456789ab", [ev(3000, "dashboard")], True, D, "http", 8787)
    assert r == [{"port": 3000, "label": "dashboard", "url": "http://0123456789ab-3000.preview.localhost:8787/", "live": True}]
    assert previews_for("t_0123456789ab", [ev(3000, "x")], False, D)[0]["live"] is False


def test_previews_relabel():
    r = previews_for("t_0123456789ab", [ev(3000, "a"), ev(4000, "c"), ev(3000, "b")], True, D)
    assert [(p["port"], p["label"]) for p in r] == [(3000, "b"), (4000, "c")]


def test_previews_ignore_bad():
    evs = [ev("3000", "s"), ev(0), ev(65536), ev(True), ev(3000.0), ev(5000, "x", kind="tool"),
           {"kind": "preview"}, {"kind": "preview", "data": "x"}, ev(6000, "ok")]
    assert [p["port"] for p in previews_for("t_0123456789ab", evs, True, D)] == [6000]


def bash(target, tool="Bash"):
    return {"kind": "tool", "tool": tool, "target": target}


def test_detect_variants():
    assert detect_preview(bash("superlite-cli preview 3000 dashboard")) == (3000, "dashboard")
    assert detect_preview(
        bash("bash /opt/superlite/skills/swarm/scripts/superlite-cli preview 5173")
    ) == (5173, "")
    assert detect_preview({"kind": "text", "text": "superlite-cli preview 3000"}) is None
    assert detect_preview(bash("cd app && superlite-cli preview 3000 my app")) == (3000, "my app")
    assert detect_preview(bash("npm run dev & superlite-cli preview 3000 web")) == (3000, "web")
    assert detect_preview(bash('superlite-cli preview 3000 "Admin UI"')) == (3000, "Admin UI")
    assert detect_preview(bash("superlite-cli preview 3000 web; echo done")) == (3000, "web")
    for tool in ["bash", "shell", "run_shell_command", "command_execution", "BASH"]:
        assert detect_preview(bash("superlite-cli preview 3000 web", tool=tool)) == (3000, "web")


def test_detect_rejects():
    assert detect_preview(bash("superlite-cli preview 0")) is None
    assert detect_preview(bash("superlite-cli preview 70000")) is None
    assert detect_preview(bash("superlite-cli previewer 3000")) is None
    assert detect_preview(bash("echo superlite-cli-preview 3000")) is None
    assert detect_preview(bash("superlite-cli preview 3000", tool="Edit")) is None
    assert detect_preview({"kind": "tool", "tool": "Bash"}) is None
    assert detect_preview({"kind": "tool", "tool": "Bash", "target": None}) is None


def test_detect_plugin_invocations():
    quoted = 'bash "$SUPERLITE/skills/swarm/scripts/superlite-cli" preview 3000 dashboard'
    assert detect_preview(bash(quoted)) == (3000, "dashboard")
    assert detect_preview(bash("superlite-cli preview 5173")) == (5173, "")


def test_detect_multiline_command():
    cmd = "npm run dev &\nsuperlite-cli preview 3000 web\necho done"
    assert detect_preview(bash(cmd)) == (3000, "web")


def test_detect_rejects_leading_zero_port():
    assert detect_preview(bash("superlite-cli preview 080")) is None


def test_detect_label_ends_at_redirect():
    assert detect_preview(bash("superlite-cli preview 3000 dash > /tmp/o 2>&1")) == (3000, "dash")


def test_detect_variable_cli_path_unsupported():
    # Documented limitation: only paths ending in superlite-cli are recognised.
    assert detect_preview(bash('bash "$CLI" preview 3000')) is None


def test_label_clamped():
    assert detect_preview(bash("superlite-cli preview 3000 he\x07llo")) == (3000, "hello")
    assert detect_preview(bash("superlite-cli preview 3000 " + "x" * 100)) == (3000, "x" * 60)


K = preview_key("master")
P = {"h": "0123456789ab-3000.preview.localhost", "m": "mem_1", "t": "t_0123456789ab"}


def test_roundtrip_and_expiry():
    t = sign(K, P, 60, 1000.0)
    assert verify(K, t, 1030.0) == P
    assert verify(K, t, 1061.0) is None


def test_tamper():
    t = sign(K, P, 60, 1000.0)
    for i, ch in enumerate(t):
        if ch == ".":
            continue
        bad = t[:i] + ("A" if ch != "A" else "B") + t[i + 1:]
        assert verify(K, bad, 1001.0) is None, i


def test_wrong_key():
    assert verify(preview_key("other"), sign(K, P, 60, 1000.0), 1001.0) is None


@pytest.mark.parametrize("g", ["", "a.b", "...", "x" * 10240, "a.b.c", "é.é", None, 5])
def test_garbage(g):
    assert verify(K, g, 1.0) is None


def test_constant_time():
    assert "compare_digest" in inspect.getsource(previews)


def test_url_safe():
    assert re.fullmatch(r"[A-Za-z0-9_\-\.]+", sign(K, {"x": "ü/+?="}, 60, 1.0))


def test_preview_key():
    assert preview_key("m") == hmac.new(b"m", b"slc-preview", "sha256").digest()
    assert preview_key("m") != preview_key("n")


def test_exp_not_returned_and_payload_exp_cannot_extend():
    t = sign(K, {"exp": 10**12, "a": 1}, 60, 1000.0)
    assert verify(K, t, 1061.0) is None
    assert "exp" not in (verify(K, t, 1001.0) or {})


def test_bare_host():
    assert bare_host("ABC.Preview.localhost:8787") == "abc.preview.localhost"
    assert bare_host(" a.b ") == "a.b"


@pytest.fixture
def store():
    return Store(":memory:")


def _ev(store, task, kind, data):
    store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (task, kind, data, "x"))


def test_registry(store):
    assert live_container(store, "t_a") is None
    record_sandbox(store, "t_a", "c1")
    assert live_container(store, "t_a") == "c1"
    record_sandbox(store, "t_a", "c2")
    assert live_container(store, "t_a") == "c2"
    clear_sandbox(store, "t_a", "c1")
    assert live_container(store, "t_a") == "c2"
    clear_sandbox(store, "t_a", "c2")
    assert live_container(store, "t_a") is None
    clear_sandbox(store, "t_a", "c2")


def test_announced_ports(store):
    _ev(store, "t_a", "preview", json.dumps({"port": 3000}))
    _ev(store, "t_a", "preview", json.dumps({"port": 4000, "label": "x"}))
    _ev(store, "t_a", "tool", json.dumps({"port": 5000}))
    _ev(store, "t_b", "preview", json.dumps({"port": 6000}))
    _ev(store, "t_a", "preview", "not json")
    _ev(store, "t_a", "preview", None)
    _ev(store, "t_a", "preview", json.dumps({"port": "7000"}))
    _ev(store, "t_a", "preview", json.dumps({"port": 0}))
    _ev(store, "t_a", "preview", json.dumps({"port": True}))
    _ev(store, "t_a", "preview", json.dumps([1]))
    assert announced_ports(store, "t_a") == {3000, 4000}


def test_url_template():
    s = load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_URL": "https://cloud.example.com"})
    assert url_template(s) == "https://{id}-{port}.preview.cloud.example.com/"
    assert url_template(load_settings({"SLCLOUD_MASTER_KEY": "k"})) == "http://{id}-{port}.preview.localhost:8787/"


def test_preview_domain_fallback():
    s = Settings(data_dir="d", db_path="d/x.db", work_dir="d/w", master_key="k",
                 public_url="https://Cloud.Example.com:9000")
    assert previews.preview_domain(s) == "preview.cloud.example.com"
    assert url_template(s) == "https://{id}-{port}.preview.cloud.example.com:9000/"


def _bash(cmd):
    return {"kind": "tool", "tool": "Bash", "target": cmd}


def test_label_stops_before_fd_redirect():
    assert previews.detect_preview(_bash("superlite-cli preview 3000 dashboard 2>&1")) == (3000, "dashboard")
    assert previews.detect_preview(_bash("superlite-cli preview 3000 dashboard >/tmp/o")) == (3000, "dashboard")
    assert previews.detect_preview(_bash("superlite-cli preview 3000 2>&1")) == (3000, "")


def test_chained_command_announces_every_port():
    cmd = "superlite-cli preview 3000; superlite-cli preview 4000 api && echo ok"
    assert previews.detect_previews(_bash(cmd)) == [(3000, ""), (4000, "api")]
    assert previews.detect_preview(_bash(cmd)) == (3000, "")
    assert previews.detect_previews(_bash("echo hi")) == []


def test_back_to_back_announces_without_spaces():
    assert previews.detect_previews(_bash("superlite-cli preview 3000;superlite-cli preview 4000")) == [
        (3000, ""), (4000, "")]
    assert previews.detect_previews(_bash("superlite-cli preview 3000 dash&superlite-cli preview 4000")) == [
        (3000, "dash"), (4000, "")]


def test_digit_glued_to_label_is_not_an_fd():
    assert previews.detect_preview(_bash("superlite-cli preview 3000 v2>log")) == (3000, "v2")
    assert previews.detect_preview(_bash("superlite-cli preview 3000 app1 2>&1")) == (3000, "app1")


def test_non_ascii_digits_are_not_a_port():
    assert previews.detect_preview(_bash("superlite-cli preview \uff13\uff10\uff10\uff10")) is None
    assert previews.detect_preview(_bash("superlite-cli preview 3\u0663")) is None


@pytest.mark.parametrize("tool", ["Bash", "shellToolCall", "execute", "command_execution", "run_shell_command"])
def test_every_driver_shell_tool_is_detected(tool):
    """Claude/Codex report "Bash"; Cursor the tool_call key `shellToolCall`; Gemini the ACP kind `execute`."""
    ev = {"kind": "tool", "tool": tool, "target": "superlite-cli preview 3000 web"}
    assert previews.detect_preview(ev) == (3000, "web")


def test_non_shell_tools_are_not_detected():
    for tool in ("Read", "editToolCall", "edit", "fetch"):
        assert previews.detect_preview({"kind": "tool", "tool": tool, "target": "superlite-cli preview 3000"}) is None


@pytest.mark.parametrize("cmd", [
    "echo superlite-cli preview 3000 web",
    "printf '%s' superlite-cli preview 3000 web",
    "# superlite-cli preview 3000 web",
    "npm run dev  # then superlite-cli preview 3000 web",
    "true # a; superlite-cli preview 3000 web",
    "grep superlite-cli preview 3000 README.md",
    "grep -rn 'superlite-cli preview 3000' .",
    'echo "a; superlite-cli preview 3000 web"',
    "cat notes.txt | grep superlite-cli preview 3000",
])
def test_mentions_outside_command_position_are_not_detected(cmd):
    assert previews.detect_previews(_bash(cmd)) == []


@pytest.mark.parametrize("cmd, want", [
    ("bash -lc 'superlite-cli preview 3000 web'", (3000, "web")),
    ('bash -c "superlite-cli preview 3000 web"', (3000, "web")),
    ("/bin/bash -lc 'cd app && superlite-cli preview 4000'", (4000, "")),
    ('sh -c "superlite-cli preview 3000 \\"Admin UI\\""', (3000, "Admin UI")),
    ("(cd app && superlite-cli preview 3000 web)", (3000, "web")),
    ("url=$(superlite-cli preview 3000 web)", (3000, "web")),
    ("url=`superlite-cli preview 3000 web`", (3000, "web")),
    ("{ superlite-cli preview 3000 web; }", (3000, "web")),
    ("FOO=1 BAR=x superlite-cli preview 3000 web", (3000, "web")),
    ("env FOO=1 superlite-cli preview 3000 web", (3000, "web")),
    ("exec superlite-cli preview 3000 web", (3000, "web")),
    ("echo start || superlite-cli preview 3000 web", (3000, "web")),
    ("npm run dev | tee log & superlite-cli preview 3000 web", (3000, "web")),
    ("if true; then superlite-cli preview 3000 web; fi", (3000, "web")),
    ("superlite-cli preview 3000 web # share it", (3000, "web")),
    ("/usr/local/bin/superlite-cli preview 3000", (3000, "")),
])
def test_command_positions_are_detected(cmd, want):
    assert previews.detect_preview(_bash(cmd)) == want


def test_double_quoted_text_is_not_a_command():
    assert previews.detect_previews(_bash('echo "(x) superlite-cli preview 3000"')) == []
    assert previews.detect_preview(_bash('echo "url: $(superlite-cli preview 3000 web)"')) == (3000, "web")


@pytest.mark.parametrize("op", ["<<EOF", "<<'EOF'", '<<"EOF"', "<<-EOF", "<< EOF", "<<\\EOF"])
def test_heredoc_body_is_not_a_command(op):
    cmd = f"cat {op}\nsuperlite-cli preview 3000 web\n\tsuperlite-cli preview 4000\nEOF"
    assert previews.detect_previews(_bash(cmd)) == []


def test_heredoc_dash_terminator_may_be_tab_indented():
    cmd = "cat <<-EOF > f\n\tsuperlite-cli preview 3000\n\tEOF\nsuperlite-cli preview 4000 api"
    assert previews.detect_previews(_bash(cmd)) == [(4000, "api")]


def test_heredoc_plain_terminator_must_be_unindented():
    cmd = "cat <<EOF\n\tEOF\nsuperlite-cli preview 3000\nEOF\nsuperlite-cli preview 4000"
    assert previews.detect_previews(_bash(cmd)) == [(4000, "")]


def test_command_on_heredoc_line_and_after_terminator_detected():
    cmd = "superlite-cli preview 3000 web <<EOF\nsuperlite-cli preview 5000\nEOF\nsuperlite-cli preview 4000 api"
    assert previews.detect_previews(_bash(cmd)) == [(3000, "web"), (4000, "api")]


def test_two_heredocs_on_one_line():
    cmd = "cat <<A 3<<'B'\nsuperlite-cli preview 3000\nA\nsuperlite-cli preview 5000\nB\nsuperlite-cli preview 4000"
    assert previews.detect_previews(_bash(cmd)) == [(4000, "")]


def test_herestring_is_not_a_heredoc():
    cmd = "cat <<< hi\nsuperlite-cli preview 3000 web"
    assert previews.detect_previews(_bash(cmd)) == [(3000, "web")]


def test_quoted_heredoc_operator_is_text():
    cmd = "echo '<<EOF'\nsuperlite-cli preview 3000 web"
    assert previews.detect_previews(_bash(cmd)) == [(3000, "web")]


def _age(store, task, seconds):
    from datetime import datetime, timedelta, timezone
    t = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    store.exec("UPDATE sandboxes SET started=? WHERE task=?", (t, task))


def test_clear_dead_sandboxes_keeps_live(store):
    record_sandbox(store, "t_a", "alive")
    record_sandbox(store, "t_b", "dead")
    _age(store, "t_a", 3600)
    _age(store, "t_b", 3600)
    previews.clear_dead_sandboxes(store, lambda: {"alive"})
    assert live_container(store, "t_a") == "alive"
    assert live_container(store, "t_b") is None


def test_clear_dead_sandboxes_keeps_rows_inside_grace_window(store):
    # recorded via on_name before `docker run` creates the container: absent from the runtime yet
    record_sandbox(store, "t_new", "not-yet-created")
    record_sandbox(store, "t_old", "gone")
    _age(store, "t_old", previews.SANDBOX_GRACE_S + 60)
    previews.clear_dead_sandboxes(store, lambda: set())
    assert live_container(store, "t_new") == "not-yet-created"
    assert live_container(store, "t_old") is None


def test_clear_dead_sandboxes_reads_rows_before_probing(store):
    record_sandbox(store, "t_old", "gone")
    _age(store, "t_old", 3600)

    def probe():
        # a row recorded while the probe runs is not judged by this (older) probe
        record_sandbox(store, "t_late", "late")
        _age(store, "t_late", 3600)
        return set()

    previews.clear_dead_sandboxes(store, probe)
    assert live_container(store, "t_old") is None
    assert live_container(store, "t_late") == "late"


def test_clear_dead_sandboxes_runtime_error_clears_nothing(store):
    record_sandbox(store, "t_a", "c1")
    record_sandbox(store, "t_b", "c2")
    _age(store, "t_a", 3600)
    _age(store, "t_b", 3600)

    def boom():
        raise RuntimeError("daemon down")

    with pytest.raises(RuntimeError):
        previews.clear_dead_sandboxes(store, boom)
    assert live_container(store, "t_a") == "c1" and live_container(store, "t_b") == "c2"


# --- audit: continuation, arithmetic, "$(...)", linear time, strict hosts ------------------------

@pytest.mark.parametrize("cmd, want", [
    ("superlite-cli \\\n  preview 3000 web", [(3000, "web")]),
    ("npm run dev & \\\nsuperlite-cli preview 3000 web", [(3000, "web")]),
    ("superlite-cli preview 3065 web\\\n  && echo ok", [(3065, "web")]),
    ('echo "a \\\nb"; superlite-cli preview 3001', [(3001, "")]),
])
def test_backslash_newline_is_a_line_continuation(cmd, want):
    assert previews.detect_previews(_bash(cmd)) == want


@pytest.mark.parametrize("cmd", [
    "echo $((1<<4))\nsuperlite-cli preview 3040",
    "x=$((1 << 2)); echo\nsuperlite-cli preview 3040",
    "((x = 1 << 2))\nsuperlite-cli preview 3040",
    'echo "$((1<<4))"\nsuperlite-cli preview 3040',
])
def test_shift_in_arithmetic_is_not_a_heredoc(cmd):
    assert previews.detect_previews(_bash(cmd)) == [(3040, "")]


@pytest.mark.parametrize("cmd, want", [
    ('echo "$(cd x && superlite-cli preview 3042)"', [(3042, "")]),
    ('echo "$(cd x; superlite-cli preview 3042)"', [(3042, "")]),
    ('echo "$(date) superlite-cli preview 3048"', []),
    ('echo "x $(echo ")") superlite-cli preview 3049"', []),
    ('echo "`cd x && superlite-cli preview 3043`"', [(3043, "")]),
    ('echo "$(echo "$(cd y && superlite-cli preview 3044 api)")"', [(3044, "api")]),
])
def test_command_substitution_in_double_quotes_is_parsed_as_commands(cmd, want):
    assert previews.detect_previews(_bash(cmd)) == want


def test_deeply_nested_substitution_does_not_crash():
    assert previews.detect_previews(_bash('echo "$(' * 4000)) == []
    assert previews.detect_previews(_bash("sh -c \"" * 4000)) == []


def _fast(target, budget=0.5):
    import time
    t = time.perf_counter()
    previews.detect_previews(_bash(target))
    assert time.perf_counter() - t < budget


def test_many_quotes_is_linear():
    _fast("echo" + ' "a"' * 25000)


@pytest.mark.parametrize("unit", ["$((", " ((", '"$(', "`", "'", '"', "<<E ", "\\\n"])
def test_repeated_unclosed_openers_are_linear(unit):
    _fast("echo " + unit * (100000 // len(unit)))


def test_long_whitespace_label_is_linear():
    import time
    big = "superlite-cli preview 3000 a" + " " * 100000 + "b"
    _fast(big)
    t = time.perf_counter()
    assert previews._PATTERN.match(big)
    assert time.perf_counter() - t < 0.5


def test_target_is_capped_but_head_still_detected():
    big = "superlite-cli preview 3000 web; " + "echo x; " * 20000 + "superlite-cli preview 4000"
    assert previews.detect_previews(_bash(big)) == [(3000, "web")]


@pytest.mark.parametrize("cmd, want", [
    ("superlite-cli preview 3000 app 2", (3000, "app 2")),
    ("superlite-cli preview 3000 app 2 >log", (3000, "app 2")),
    ("superlite-cli preview 3000 a  12<in", (3000, "a")),
    ("superlite-cli preview 3000 'my app' 2>&1", (3000, "my app")),
])
def test_label_fd_rules(cmd, want):
    assert previews.detect_preview(_bash(cmd)) == want


@pytest.mark.parametrize("h", [
    "0123456789ab-3000\n.preview.ex", "0123456789ab-3000.preview.ex:\u00b2",
    "0123456789ab-3000\n", "0123456789ab-3000.preview.ex:3\u0663", "0123456789ab-3000 .preview.ex",
    "0123456789ab-3000.prevıew.ex",
])
def test_parse_rejects_newline_unicode_digits_and_non_ascii(h):
    assert parse_preview_host(h, "preview.ex") is None
    assert parse_preview_host("0123456789ab-3000.preview.ex:8080", "preview.ex") == ("t_0123456789ab", 3000)


@pytest.mark.parametrize("cmd, want", [
    ("echo $(date) superlite-cli preview 3000", []),
    ("echo `date` superlite-cli preview 3000", []),
    ("echo ${x:-$(date)} superlite-cli preview 3000", []),
    ('echo "$(date)"; superlite-cli preview 3001', [(3001, "")]),
    ('x="$(pwd)" superlite-cli preview 3002', [(3002, "")]),
    ("x=$(pwd) superlite-cli preview 3003", [(3003, "")]),
    ("x=`pwd` superlite-cli preview 3003", [(3003, "")]),
    ("(superlite-cli preview 3000)", [(3000, "")]),
    ("echo $(superlite-cli preview 3004 a)", [(3004, "a")]),
    ("echo $(cd x && superlite-cli preview 3005)", [(3005, "")]),
    ("echo `superlite-cli preview 3006`", [(3006, "")]),
    ('echo "$(cd x && superlite-cli preview 3042)"', [(3042, "")]),
    ("echo $((1<<4)) superlite-cli preview 3007", []),
    ("echo $((1<<4))\nsuperlite-cli preview 3008", [(3008, "")]),
    ("echo $( (cd x; superlite-cli preview 3009) )", [(3009, "")]),
])
def test_unquoted_command_substitution_is_one_word(cmd, want):
    assert previews.detect_previews(_bash(cmd)) == want


def test_unclosed_unquoted_substitutions_stay_linear():
    _fast("echo $(" * 20000)
    _fast("echo `" * 20000)
    _fast("$(a) " * 20000)
