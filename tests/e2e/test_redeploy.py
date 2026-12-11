"""A redeploy (both servers restarted on the same data dir) keeps accounts, repos and keys."""
from __future__ import annotations

import re

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright (Python) is not installed")
from playwright.sync_api import expect  # noqa: E402

from .conftest import FAKE_KEY, PASSWORD, REPO_URL
from .test_real_stack import sign_in

pytestmark = pytest.mark.slow


def test_redeploy_keeps_data(stack, browser):
    import httpx

    link = stack.first_admin()
    code = link.split("code=")[1]
    api = f"{stack.url}/web/api"
    h = {"Origin": stack.url}
    with httpx.Client(timeout=30) as c:  # seed through the front door, like the browser does
        assert c.post(f"{api}/register", json={"code": code, "password": PASSWORD}, headers=h).status_code == 200
        assert c.put(f"{api}/provider-keys/anthropic", json={"key": FAKE_KEY}, headers=h).status_code == 200
        assert c.post(f"{api}/repos", json={"url": REPO_URL}, headers=h).status_code == 200

    stack.restart()  # same SLCLOUD_DATA and master key, new processes

    page = browser.new_context(viewport={"width": 1400, "height": 900}).new_page()
    errors: list[str] = []
    page.on("console", lambda m: m.type == "error" and errors.append(m.text[:200]))
    page.goto(f"{stack.url}/runs")  # no cookie survives in this fresh context: the admin signs in again
    page.wait_for_url(re.compile(r"/signin"), timeout=15000)
    assert page.url.startswith(stack.url)  # the redirect stays on the front door, not the web app's own port
    sign_in(page, "admin", PASSWORD)

    page.get_by_role("link", name="Repos", exact=True).click()
    expect(page.get_by_role("link", name="demo")).to_be_visible()

    page.get_by_role("button", name=re.compile("Account menu")).click()
    page.get_by_role("menuitem", name="Settings").click()
    page.get_by_role("tab", name="Model keys").click()
    expect(page.get_by_text("…abcd")).to_be_visible()
    assert FAKE_KEY not in page.content()
    assert errors == []
