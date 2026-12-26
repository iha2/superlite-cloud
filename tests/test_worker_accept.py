"""An agent that started has not yet taken its prompt: until it has, a cut run keeps the text. One fake
CLI per driver; the stops are forced on a marker line each fake prints, never timed."""
import json
import stat
import sys
import textwrap
import threading
from types import SimpleNamespace

import pytest

from slcloud import files, reopen, worker
from slcloud.drivers.base import Driver
from slcloud.drivers.claude import ClaudeDriver
from slcloud.drivers.base import STYLE_NOTE
from slcloud.drivers.codex import CodexDriver
from slcloud.drivers.cursor import CursorDriver
from slcloud.drivers.gemini import GeminiDriver
from test_worker import env, git  # noqa: F401 - the fixture of the worker tests
from test_worker_cuts import nudge
from test_worker_files import cache_of
from test_worker_stop import join, row

AGENTS = ("claude", "codex", "gemini", "cursor")
PROVIDERS = {"codex": "openai", "gemini": "gemini", "cursor": "cursor"}
BINARIES = {"claude": "claude", "codex": "codex", "gemini": "gemini", "cursor": "cursor-agent"}

# The mode file says how far the agent gets: "init" it only starts, "ack" it takes its prompt and
# works on, "done" it finishes the turn.
COMMON = '''\
#!{py}
import json, os, sys, time

def say(obj):
    print(json.dumps(obj), flush=True)

def mode():
    with open({mode!r}) as f:
        return f.read()

def got(text):
    with open({log!r}, "a") as f:
        f.write(json.dumps(text) + "\\n")

def mark():
    say({{"type": "x_marker", "method": "x/marker"}})

def hang():
    mark()
    time.sleep(60)
'''

FAKES = {
    "claude": '''
text = json.loads(sys.stdin.readline())["message"]["content"]
got(text)
say({{"type": "system", "subtype": "init", "session_id": "s_abc"}})
if mode() == "init":
    hang()
projects = os.path.join(os.environ["HOME"], ".claude", "projects", "-work")
os.makedirs(projects, exist_ok=True)
open(os.path.join(projects, "s_abc.jsonl"), "a").close()
say({{"type": "user", "isReplay": True, "message": {{"role": "user", "content": text}}}})
if mode() == "ack":
    hang()
say({{"type": "result", "session_id": "s_abc", "result": "all done", "is_error": False}})
''',
    "codex": '''
for line in sys.stdin:
    m = json.loads(line)
    method, rid = m.get("method"), m.get("id")
    if method == "initialize":
        say({{"id": rid, "result": {{}}}})
    elif method in ("thread/start", "thread/resume"):
        say({{"id": rid, "result": {{"thread": {{"id": "th_1"}}}}}})
    elif method == "turn/start":
        got(m["params"]["input"][0]["text"])
        say({{"id": rid, "result": {{"turn": {{"id": "u1"}}}}}})
        say({{"method": "turn/started", "params": {{"turn": {{"id": "u1"}}}}}})
        if mode() == "init":
            hang()
        say({{"method": "item/started", "params": {{"item": {{"type": "userMessage"}}}}}})
        if mode() == "ack":
            hang()
        say({{"method": "item/completed", "params": {{"item": {{"type": "agentMessage", "text": "all done"}}}}}})
        say({{"method": "turn/completed", "params": {{"turn": {{"status": "completed"}}}}}})
''',
    "gemini": '''
def update(kind, text):
    say({{"method": "session/update", "params": {{"update": {{"sessionUpdate": kind,
         "content": {{"type": "text", "text": text}}}}}}}})

prompt_id = None
for line in sys.stdin:
    m = json.loads(line)
    method, rid = m.get("method"), m.get("id")
    if method == "initialize":
        say({{"id": rid, "result": {{}}}})
    elif method == "session/new":
        say({{"id": rid, "result": {{"sessionId": "s_1"}}}})
    elif method == "session/load":
        # a loaded session replays its conversation before it answers
        update("agent_message_chunk", "Old plan.\\nReply approve to start")
        say({{"method": "session/update", "params": {{"update": {{"sessionUpdate": "tool_call",
             "kind": "edit", "title": "old.py"}}}}}})
        say({{"id": rid, "result": {{}}}})
    elif method == "session/prompt":
        got(m["params"]["prompt"][0]["text"])
        if mode().startswith("quiet"):  # no work shows until, perhaps, the third prompt
            if prompt_id is not None:
                say({{"id": prompt_id, "result": {{"stopReason": "cancelled"}}}})
            prompt_id = rid
            with open({log!r}) as f:
                said = len(f.readlines())
            if said == 3 and mode() == "quiet_then_works":
                update("agent_message_chunk", "working")
            if said in (1, 3):
                mark()
            continue
        if prompt_id is not None:  # a nudge: the cancelled prompt answers first
            say({{"id": prompt_id, "result": {{"stopReason": "cancelled"}}}})
            if mode() == "nudge_init":
                hang()
            update("agent_message_chunk", "on it")
            if mode() == "nudge_ack":
                hang()
            say({{"id": rid, "result": {{"stopReason": "end_turn"}}}})
            continue
        prompt_id = rid
        if mode() == "init":
            hang()
        if mode() == "plan":
            update("agent_message_chunk", "Old plan.\\nReply approve to start")
            say({{"id": rid, "result": {{"stopReason": "end_turn"}}}})
            continue
        update("agent_message_chunk", "working")
        if mode() == "ack":
            hang()
        if mode().startswith("nudge") or mode() == "take":
            mark()
            continue
        say({{"id": rid, "result": {{"stopReason": "end_turn"}}}})
''',
    "cursor": '''
text = sys.argv[-1]
got(text)
say({{"type": "system", "subtype": "init", "session_id": "c_1"}})
reply = {{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "working"}}]}}}}
if mode().startswith("nudge") or mode() == "take":
    with open({log!r}) as f:
        second = len(f.readlines()) % 2 == 0
    if second:  # the turn the nudge resumed
        if mode() != "nudge_init":
            say(reply)
        if mode() != "take":
            hang()
    else:
        say(reply)
        mark()
        while not os.path.exists({log!r} + ".go"):
            time.sleep(0.02)
elif mode() == "init":
    hang()
else:
    say(reply)
    if mode() == "ack":
        hang()
say({{"type": "result", "session_id": "c_1", "result": "all done", "is_error": False}})
''',
}


@pytest.fixture
def fake(env, monkeypatch, request):
    env.deps.settings.retain_hours = 12
    mode, log = env.tmp / "mode", env.tmp / "agent.log"
    for agent, body in FAKES.items():
        path = env.tmp / "bin" / BINARIES[agent]
        src = textwrap.dedent(COMMON) + body
        path.write_text(src.format(py=sys.executable, mode=str(mode), log=str(log)))
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    for provider in PROVIDERS.values():
        env.deps.vault.set("w1", provider, "sk-test-0123456789abcdef")
    f = SimpleNamespace(env=env, marked=threading.Event(), queued=threading.Event(),
                        recorded=threading.Event(), log=log, go=env.tmp / "agent.log.go", threads=[])
    marking = env.eng.mark_nudge

    def mark_nudge(*a, **kw):
        marking(*a, **kw)
        f.recorded.set()

    monkeypatch.setattr(env.eng, "mark_nudge", mark_nudge)
    real = worker.get_driver

    def get_driver(*a, **kw):
        d = real(*a, **kw)
        events, nudged = d.events, d.nudge

        def seen(line):
            out = events(line)
            if '"x_marker"' in line or "x/marker" in line:
                f.marked.set()  # every line before it has been handled
            return out

        def hand(text):
            res = nudged(text)
            f.queued.set()
            return res

        d.events, d.nudge = seen, hand
        return d

    monkeypatch.setattr(worker, "get_driver", get_driver)

    def set_mode(m):
        mode.write_text(m)

    def prompts():
        return [json.loads(x) for x in open(log)]

    def submit(agent, prompt="Fix the login redirect"):
        env.eng.submit("w1", env.remote, prompt, agent, "main", owner=env.chris, name="red")
        return env.eng.claim()

    def start(task, m):
        set_mode(m)
        f.marked.clear()
        th = threading.Thread(target=worker.run_task, args=(task, env.deps), daemon=True)
        th.start()
        f.threads.append(th)
        return th

    def marked():
        assert f.marked.wait(30), env.eng.events(f.task.id)[-6:]
        f.marked.clear()

    def stop(th):
        worker.stop_attempts(env.deps)
        join(th)

    def again(text="go on", m="done"):
        set_mode(m)
        r = nudge(env, f.task, text)
        assert r.status == "done", (r.error, env.eng.events(f.task.id)[-6:])
        return prompts()[-1]

    def reopened(agent, m, text="use postgres"):
        """A run that once finished, reopened with `text`, and started as far as mode `m`."""
        f.task = submit(agent)
        set_mode("done")
        r = worker.run_task(f.task, env.deps)
        assert r.status == "done", r.error
        env.eng.reopen(f.task.id, env.chris, text)
        f.task = env.eng.claim()
        th = start(f.task, m)
        marked()
        return th

    def first(agent, m):
        f.task = submit(agent)
        th = start(f.task, m)
        marked()
        return th

    f.__dict__.update(set_mode=set_mode, submit=submit, prompts=prompts, start=start, marked_wait=marked, stop=stop,
                      again=again, reopened=reopened, first=first)
    yield f
    if f.threads and f.threads[-1].is_alive():
        worker.stop_attempts(env.deps)


def undelivered(f):
    return row(f.env, f.task.id)["undelivered"]


def in_order(text, *parts):
    assert [text.count(p) for p in parts] == [1] * len(parts), text
    assert sorted(parts, key=text.index) == list(parts), text


@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_that_only_started_is_sent_the_answer_again(fake, agent):
    th = fake.reopened(agent, "init")
    assert undelivered(fake) == 1
    fake.stop(th)
    assert undelivered(fake) == 1
    in_order(fake.again(), "use postgres", "go on")


@pytest.mark.parametrize("agent", AGENTS)
def test_an_answer_the_agent_took_is_not_sent_again(fake, agent):
    th = fake.reopened(agent, "ack")
    assert undelivered(fake) == 0  # recorded while the agent works
    fake.stop(th)
    assert "use postgres" not in fake.again()


@pytest.mark.parametrize("took", [False, True])
@pytest.mark.parametrize("agent", AGENTS)
def test_a_crash_keeps_the_answer(fake, agent, took):
    env = fake.env
    th = fake.reopened(agent, "ack" if took else "init")
    assert env.eng.recover(fake.task.id, None, "2999-01-01T00:00:00+00:00") == "queued"
    worker._kill_box(env.deps.attempts[fake.task.id][1])  # the dead worker's process
    join(th)
    assert undelivered(fake) == (0 if took else 1)
    fake.set_mode("done")
    assert worker.run_task(env.eng.claim(), env.deps).status == "done"
    assert "use postgres" in fake.prompts()[-1] and undelivered(fake) == 0


@pytest.mark.parametrize("agent", AGENTS)
def test_a_first_request_the_agent_never_took_is_sent_again(fake, agent):
    fake.stop(fake.first(agent, "init"))
    sent = fake.again()  # claude's session file is not there, so it gets the brief, which quotes both
    assert sent.count("Fix the login redirect") == 1 and sent.index("Fix the login redirect") < sent.rindex("go on")
    assert sent.count("superlite-cli preview") == 1  # for claude this is the brief of a lost session
    assert sent.count(STYLE_NOTE) == (0 if agent == "claude" else 1)  # claude has it in its system prompt


@pytest.mark.parametrize("agent", AGENTS)
def test_a_first_request_the_agent_took_is_not_sent_again(fake, agent):
    fake.stop(fake.first(agent, "ack"))
    assert fake.prompts()[0].count(STYLE_NOTE) == (0 if agent == "claude" else 1)
    assert "Fix the login redirect" not in fake.again()


def expire(f):
    """The retention time passes: the checkout and the agent's session go."""
    f.env.store.exec("UPDATE tasks SET retain_until='2000-01-01T00:00:00+00:00' WHERE id=?", (f.task.id,))
    assert worker._expire_retained(f.env.deps) == 1


@pytest.mark.parametrize("source", ["kept commit", "base"])
@pytest.mark.parametrize("agent", ["codex", "gemini", "cursor"])
def test_a_rebuilt_session_cut_before_its_brief_is_sent_the_brief_again(fake, agent, source):
    env = fake.env
    fake.stop(fake.reopened(agent, "ack"))  # "use postgres", which the agent took
    env.deps.closed.clear()
    expire(fake)
    if source == "base":
        files._git(cache_of(env, fake.task), ["update-ref", "-d", files.final_ref(fake.task.id)], check=False)
        git("push", "-q", env.origin, ":superlite/sessions/red", cwd=str(env.tmp / "seed"))
    env.eng.reopen(fake.task.id, env.chris, "add tests")
    fake.task = env.eng.claim()
    th = fake.start(fake.task, "init")  # rebuilt: a new session, which gets no further than opening
    fake.marked_wait()
    assert fake.prompts()[-1].count("superlite-cli preview") == 1  # the rebuild's brief
    assert fake.prompts()[-1].count(STYLE_NOTE) == 1
    fake.stop(th)
    sent = fake.again()
    assert sent.count("superlite-cli preview") == 1 and sent.count(STYLE_NOTE) == 1
    in_order(sent, "Fix the login redirect", "use postgres", "add tests", "go on")
    assert reopen.INTRO_KEPT in sent
    assert ("rebuilt from the base" in sent) is (source == "base")


def test_a_loaded_gemini_session_does_not_repeat_its_conversation(fake):
    env = fake.env
    fake.task = fake.submit("gemini")
    fake.set_mode("plan")
    assert worker.run_task(fake.task, env.deps).status == "waiting"
    env.eng.respond("w1", fake.task.id, "approve")
    fake.set_mode("done")
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", (r.status, r.error)
    said = [e for e in env.eng.events(fake.task.id) if "approve to start" in str(e["data"])]
    assert [e["kind"] for e in said] == ["text", "result"], said  # the first turn's own
    assert not any("old.py" in str(e["data"]) for e in env.eng.events(fake.task.id))


# live nudges


def nudge_status(env, nid):
    return env.store.query("SELECT status FROM nudges WHERE id=?", (nid,))[0]["status"]


@pytest.mark.parametrize("took", [False, True])
@pytest.mark.parametrize("agent", ["cursor", "gemini"])
def test_a_nudge_handed_over_without_an_echo(fake, agent, took):
    env = fake.env
    th = fake.first(agent, "nudge_ack" if took else "nudge_init")
    nid = env.eng.add_nudge(fake.task.id, env.chris, "use sqlite")
    assert fake.queued.wait(30)
    fake.go.write_text("")  # cursor: the first turn may end now
    fake.marked_wait()  # the turn that has the nudge got as far as it will
    assert fake.recorded.wait(30) and nudge_status(env, nid) == "delivered"
    fake.stop(th)
    left = [n["text"] for n in env.eng.pending_nudges(fake.task.id)]
    assert left == ([] if took else ["use sqlite"])
    before = len(fake.prompts())
    env.deps.closed.clear()
    env.eng.reopen(fake.task.id, env.chris, "go on")
    fake.go.unlink()
    fake.queued.clear()
    task = env.eng.claim()
    if took:
        fake.set_mode("done")
        assert worker.run_task(task, env.deps).status == "done"
    else:
        th = fake.start(task, "take")
        fake.marked_wait()
        assert fake.queued.wait(30)
        fake.go.write_text("")
        join(th)
        assert row(env, task.id)["status"] == "done" and not env.eng.pending_nudges(task.id)
    assert "\n".join(fake.prompts()[before:]).count("use sqlite") == (0 if took else 1), fake.prompts()


@pytest.mark.parametrize("took", [True, False])
def test_two_quick_nudges_that_cancel_an_untaken_prompt_lose_nothing(fake, took):
    env = fake.env
    th = fake.first("gemini", "quiet_then_works" if took else "quiet")
    for text in ("use sqlite", "keep it small"):
        env.eng.add_nudge(fake.task.id, env.chris, text)
    fake.marked_wait()  # the third prompt: the second nudge's, the only one gemini may work on
    third = fake.prompts()[-1]
    in_order(third, "Fix the login redirect", "use sqlite", "keep it small")
    for _ in range(2):  # both marked, whichever side of the ack that happened
        assert fake.recorded.wait(30)
        if len([x for x in env.store.query("SELECT status FROM nudges") if x["status"] == "delivered"]) == 2:
            break
        fake.recorded.clear()
    fake.stop(th)
    owed = [n["text"] for n in env.eng.pending_nudges(fake.task.id)]
    assert owed == ([] if took else ["use sqlite", "keep it small"])
    assert undelivered(fake) == 0 and row(env, fake.task.id)["unprompted"] == (0 if took else 1)
    before = len(fake.prompts())
    env.deps.closed.clear()
    env.eng.reopen(fake.task.id, env.chris, "go on")
    task = env.eng.claim()
    if took:
        fake.set_mode("done")
        assert worker.run_task(task, env.deps).status == "done"
    else:
        fake.queued.clear()
        th = fake.start(task, "take")  # its turn stays open for the owed nudges
        join(th)
    sent = "\n".join(fake.prompts()[before:])
    assert ("Fix the login redirect" in sent) is not took
    assert [x in sent for x in ("use sqlite", "keep it small")] == [not took] * 2


def test_a_cancelled_prompts_late_answer_acks_nothing():
    written, acks = [], []
    d = GeminiDriver(lambda argv: None)
    d.proc, d.session = SimpleNamespace(write=written.append), "s"
    d.on_ack = lambda lo, hi: acks.append((lo, hi))
    d._prompt("go")
    assert d.nudge("a") == "delivered"
    first, second = (json.loads(x) for x in written if "session/prompt" in x)
    assert second["params"]["prompt"][0]["text"] == "go\n\na"
    d._note_accepted({"id": first["id"], "result": {"stopReason": "end_turn"}})
    assert acks == []
    d._note_accepted({"id": second["id"], "result": {"stopReason": "end_turn"}})
    assert acks == [(0, 1)]


@pytest.mark.parametrize("a_works", [True, False])
def test_each_cursor_batch_acks_its_own(a_works):
    work, argvs, acks = json.dumps({"type": "assistant", "message": {"content": []}}), [], []
    d = None

    def start(argv):
        argvs.append(argv[-1])
        turn = len(argvs)

        def lines():
            if turn == 1:
                d.nudge("a")
                yield work
            elif turn == 2:
                d.nudge("b")
                if a_works:
                    yield work
            elif not a_works:
                yield work

        return SimpleNamespace(lines=lines)

    d = CursorDriver(start)
    d.on_ack = lambda lo, hi: acks.append((lo, hi))
    d.start("go")
    list(d.lines())
    # a turn that showed no work leaves its text to the next, which then answers for both
    assert argvs == ["go", "a", "b" if a_works else "a\n\nb"]
    assert acks == ([(0, 1)] if a_works else [(0, 2)])


def test_an_ack_that_arrives_while_the_nudge_is_marked_is_kept(env, monkeypatch):
    env.eng.submit("w1", env.remote, "Fix it", "claude", "main", owner=env.chris)
    t = env.eng.claim()
    nid = env.eng.add_nudge(t.id, env.chris, "use v2")
    stop, threads = threading.Event(), []
    driver = SimpleNamespace(acks=True, on_ack=None, stopped=False, nudge=lambda text: "delivered",
                             tick=stop.set)
    marking = env.eng.mark_nudge

    def mark_nudge(*a, **kw):
        threads.append(threading.Thread(target=driver.on_ack, args=(0, 1), daemon=True))
        threads[0].start()
        marking(*a, **kw)

    monkeypatch.setattr(env.eng, "mark_nudge", mark_nudge)
    worker._pump_nudges(t, env.deps, driver, stop, [], threading.Event())
    join(threads[0])
    assert nudge_status(env, nid) == "delivered" and env.eng.pending_nudges(t.id) == []


def pump(env, result, stopped=False, raises=None):
    """_pump_nudges over one nudge with a driver that answers `result`; two polls, then it stops."""
    env.eng.submit("w1", env.remote, "Fix it", "claude", "main", owner=env.chris)
    t = env.eng.claim()
    nid = env.eng.add_nudge(t.id, env.chris, "use v2")
    stop, offered, ticks = threading.Event(), [], []

    def hand(text):
        offered.append(text)
        if raises:
            raise raises
        return result

    def tick():
        ticks.append(1)
        if len(ticks) == 2:
            stop.set()

    env.deps.poll = 0.01
    worker._pump_nudges(t, env.deps, SimpleNamespace(nudge=hand, tick=tick, stopped=stopped), stop, [],
                        threading.Event())
    return nudge_status(env, nid), len(offered)


@pytest.mark.parametrize("case", [
    {"result": "unsupported", "stopped": True},  # the driver was stopped under the pump
    {"result": "unsupported", "raises": BrokenPipeError()},  # the agent has gone
    {"result": "failed"},
])
def test_a_nudge_that_could_not_be_written_stays_queued(env, case):
    assert pump(env, **case) == ("queued", 1)


def test_an_echo_during_a_stop_is_still_recorded(env):
    env.eng.submit("w1", env.remote, "Fix it", "claude", "main", owner=env.chris)
    t = env.eng.claim()
    nid, other = (env.eng.add_nudge(t.id, env.chris, x) for x in ("one", "two"))
    env.deps.closed.set()
    eng = worker._AttemptEngine(env.deps, t, {})
    eng.mark_nudge(nid, "delivered")
    eng.mark_nudge(other, "unsupported")
    assert (nudge_status(env, nid), nudge_status(env, other)) == ("delivered", "queued")


# what each driver counts as taking the prompt


def test_a_driver_that_does_not_say_has_not_taken_it():
    assert Driver.accepted is False


@pytest.mark.parametrize("line, took", [
    ({"type": "system", "subtype": "init", "session_id": "s"}, False),
    ({"type": "assistant", "message": {"model": "<synthetic>", "content": []}}, False),
    ({"type": "assistant", "parent_tool_use_id": "x", "message": {"content": []}}, False),
    ({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}, True),
    ({"type": "result", "is_error": True}, False),
    ({"type": "result", "is_error": False, "result": "ok"}, True),
    ({"type": "user", "isReplay": True, "message": {"content": "go"}}, True),
])
def test_claude_without_a_replay(line, took):
    d = ClaudeDriver(lambda argv: SimpleNamespace(write=lambda text: None))
    d.start("go")
    d.observe(json.dumps(line))
    assert d.accepted is took


@pytest.mark.parametrize("cls, line, took", [
    (CursorDriver, {"type": "user", "message": {}}, False),
    (CursorDriver, {"type": "thinking"}, True),
    (CursorDriver, {"type": "tool_call", "subtype": "started"}, True),
    (CodexDriver, {"method": "turn/started"}, False),
    (CodexDriver, {"method": "item/agentMessage/delta"}, True),
    (GeminiDriver, {"method": "session/update", "params": {"update": {"sessionUpdate": "tool_call"}}}, True),
])
def test_the_output_that_shows_the_prompt_was_taken(cls, line, took):
    d = cls(lambda argv: SimpleNamespace(write=lambda text: None))
    if cls is CursorDriver:
        d.observe(json.dumps(line))
    else:
        d._note_accepted(line)
        assert d.accepted is False  # nothing before the prompt is sent counts
        d._prompted = True
        d._note_accepted(line)
    assert d.accepted is took
