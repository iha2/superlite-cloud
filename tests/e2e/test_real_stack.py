"""The whole product through Python's front door, on the real Python + Next.js stack."""
from __future__ import annotations

import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright (Python) is not installed")
from playwright.sync_api import expect  # noqa: E402

from .conftest import FAKE_KEY, PASSWORD, SHOTS, REPO_URL

pytestmark = pytest.mark.slow


class Walk:
    """What the browser saw: console errors, every captured response body and rendered page."""

    def __init__(self, page):
        self.page = page
        self.console_errors: list[str] = []
        self.bodies: list[tuple[str, str]] = []  # (what, text) of documents and /web/api responses
        self._pending: list = []
        page.on("console", lambda m: m.type == "error" and self.console_errors.append(f"{page.url}: {m.text[:200]}"))
        page.on("pageerror", lambda e: self.console_errors.append(f"{page.url}: PAGEERROR {str(e)[:200]}"))
        page.on("response", lambda r: self._pending.append(r))

    def drain(self) -> None:
        """Read the bodies of finished responses (event streams never finish: skipped)."""
        pending, self._pending = self._pending, []
        for r in pending:
            ct = r.headers.get("content-type", "")
            if "event-stream" in ct or not ("html" in ct or "json" in ct or "javascript" in ct):
                continue
            try:
                self.bodies.append((f"{r.request.method} {r.url}", r.text()))
            except Exception:  # noqa: BLE001  redirects and aborted loads carry no body
                pass

    def shot(self, name: str) -> None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        self.drain()
        self.bodies.append((f"DOM {self.page.url}", self.page.content()))
        self.page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)


def sign_in(page, handle: str, password: str) -> None:
    """Sign in on the sign-in page the browser is already on."""
    page.get_by_label("Handle").fill(handle)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(re.compile(r"^http://[^/]+/runs$"), timeout=15000)


@pytest.fixture
def walked(stack, browser):
    link = stack.first_admin()
    ctx = browser.new_context(viewport={"width": 1400, "height": 900})
    page = ctx.new_page()
    w = Walk(page)

    # setup the first admin: redeem the invite from the CLI
    page.goto(link)
    expect(page.get_by_text("admin", exact=True).first).to_be_visible()
    w.shot("01-register")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Create account").click()
    page.wait_for_url(re.compile(r"^http://[^/]+/runs$"), timeout=15000)

    # sign out, then sign in again with the new password
    page.get_by_role("button", name=re.compile("Account menu")).click()
    page.get_by_text("Sign out").click()
    page.wait_for_url(re.compile(r"/signin"), timeout=15000)
    w.shot("02-signin")
    sign_in(page, "admin", PASSWORD)

    # Runs: team and mine
    expect(page.get_by_role("heading", name="Runs")).to_be_visible()
    for tab in ("Team", "Mine"):
        page.get_by_role("button", name=re.compile(rf"^{tab} \(\d+\)")).click()
        w.shot(f"03-runs-{tab.lower()}")

    # New run is refused until an email is set: the notice links to Settings
    page.get_by_role("link", name=re.compile("New run")).first.click()
    page.wait_for_url(re.compile(r"/runs/new$"), timeout=15000)
    expect(page.get_by_text(re.compile("Set your email first"))).to_be_visible()
    page.get_by_role("link", name="Open Settings").click()
    page.wait_for_url(re.compile(r"/settings$"), timeout=15000)

    # Settings: set the email in the Account tab (it sticks after a reload), add a model key
    page.get_by_role("tab", name="Account").click()
    page.get_by_label("Email").fill("admin@example.test")
    page.get_by_role("button", name="Save email").click()
    expect(page.get_by_text("Email saved")).to_be_visible()
    page.reload()
    page.get_by_role("tab", name="Account").click()
    expect(page.get_by_label("Email")).to_have_value("admin@example.test")
    w.shot("04-settings-account")
    page.get_by_role("tab", name="Model keys").click()
    page.get_by_label("anthropic key").fill(FAKE_KEY)
    page.get_by_role("button", name="Add anthropic").click()
    expect(page.get_by_text("…abcd")).to_be_visible()
    assert FAKE_KEY not in page.content()
    w.shot("05-settings-keys")

    # Repos: check, then add
    page.get_by_role("link", name="Repos", exact=True).click()
    page.wait_for_url(re.compile(r"/repos$"), timeout=15000)
    page.get_by_label("Repo URL").fill(REPO_URL)
    page.get_by_role("button", name="Check access").click()
    expect(page.get_by_text(re.compile("read ok"))).to_be_visible()
    page.get_by_role("button", name="Add", exact=True).click()
    expect(page.get_by_role("link", name="demo")).to_be_visible()
    w.shot("06-repos")

    # Insights
    page.get_by_role("link", name="Insights", exact=True).click()
    page.wait_for_url(re.compile(r"/insights$"), timeout=15000)
    expect(page.get_by_text("People").first).to_be_visible()
    w.shot("07-insights")

    # Operator: the first admin is an operator and sees the workspace
    page.get_by_role("link", name="Operator", exact=True).click()
    page.wait_for_url(re.compile(r"/operator$"), timeout=15000)
    expect(page.get_by_role("link", name="team", exact=True)).to_be_visible()
    w.shot("08-operator")

    # sign out
    page.get_by_role("button", name=re.compile("Account menu")).click()
    page.get_by_text("Sign out").click()
    page.wait_for_url(re.compile(r"/signin"), timeout=15000)
    w.shot("09-signed-out")
    w.drain()
    try:
        yield w
    finally:
        ctx.close()


def test_walkthrough(walked):
    assert walked.console_errors == []


def test_no_secret_in_html(walked):
    assert len(walked.bodies) > 20  # the walk really captured pages and API answers
    assert any("/web/api/provider-keys" in what for what, _ in walked.bodies)
    leaks = [what for what, text in walked.bodies if FAKE_KEY in text or "0123456789wxyz" in text]
    assert leaks == []
