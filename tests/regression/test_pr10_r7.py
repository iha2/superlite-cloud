"""PR #10 round 7 review: a Claude setup-token reaches the agent as an OAuth token, not an API key."""
from slcloud import worker
from test_worker import env, submit  # noqa: F401  (env is a fixture)

OAT = "sk-ant-oat01-" + "A" * 40


def _jobs(env):
    jobs = []
    start = env.deps.runner.start

    def spy(job):
        jobs.append(job)
        return start(job)

    env.deps.runner.start = spy
    return jobs


def test_setup_token_passed_as_oauth_token(env):
    """F-R7-1: a `sk-ant-oat` token went in ANTHROPIC_API_KEY, so every run with one failed auth."""
    env.deps.vault.set("w1", "anthropic", OAT)
    jobs = _jobs(env)
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert r.status == "done", r.error
    assert jobs
    for j in jobs:
        assert j.env.get("CLAUDE_CODE_OAUTH_TOKEN") == OAT
        assert "ANTHROPIC_API_KEY" not in j.env
    assert OAT not in str([e["data"] for e in env.eng.events(r.id)])


def test_api_key_still_passed_as_api_key(env):
    jobs = _jobs(env)
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert r.status == "done", r.error
    assert jobs and all(j.env.get("ANTHROPIC_API_KEY") == "sk-ant-xyz1234" and "CLAUDE_CODE_OAUTH_TOKEN" not in j.env
                        for j in jobs)
