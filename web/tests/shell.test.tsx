import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { NextRequest } from "next/server";
import { themes } from "../astryx-themes";

vi.mock("@/lib/api", () => ({
  api: {
    me: vi.fn(),
    signin: vi.fn(),
    signout: vi.fn(),
    invite: vi.fn(),
    register: vi.fn(),
  },
}));
const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: push }),
  usePathname: () => "/runs",
  redirect: vi.fn(),
}));

import { api } from "@/lib/api";
import { middleware } from "../middleware";
import { AppShell } from "@/components/AppShell";
import SignIn from "../app/signin/page";
import Register from "../app/register/page";
import Settings from "../app/settings/page";
import { ThemeModeProvider } from "@/components/ThemeMode";

const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
const pat = { handle: "pat", email: "pat@example.com", role: "member" as const, workspace: "demo" };
const chris = { handle: "chris", email: "chris@example.com", role: "admin" as const, workspace: "demo" };
const mocked = api as unknown as Record<string, ReturnType<typeof vi.fn>>;

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

function req(path: string, sid?: string) {
  return new NextRequest(`http://localhost:3100${path}`, {
    headers: sid ? { cookie: `sid=${sid}` } : {},
  });
}

describe("middleware", () => {
  it("middleware_redirects", async () => {
    const f = vi.fn(async () => new Response(JSON.stringify(pat), { status: 200 }));
    vi.stubGlobal("fetch", f);
    const r = await middleware(req("/runs"));
    const to = new URL(r.headers.get("x-middleware-rewrite")!);  // see app/auth-redirect: a relative Location
    expect(to.searchParams.get("to")).toMatch(/^\/signin\?next=/);
    for (const p of ["/signin", "/register", "/web/api/me", "/_next/static/x.js"]) {
      const res = await middleware(req(p));
      expect(res.headers.get("location")).toBeNull();
      expect(res.headers.get("x-middleware-next")).toBe("1");
    }
    expect(f).not.toHaveBeenCalled();
  });

  it("root_redirect", async () => {
    vi.stubGlobal("fetch", vi.fn());
    const r = await middleware(req("/", "pat"));
    expect(new URL(r.headers.get("x-middleware-rewrite")!).searchParams.get("to")).toBe("/runs");
  });
});

describe("AppShell", () => {
  it("shell_member_nav", () => {
    render(wrap(<AppShell me={pat}>x</AppShell>));
    expect(screen.getByText("Runs")).toBeTruthy();
    expect(screen.getByText("Tokens")).toBeTruthy();
    expect(screen.getByText("Setup")).toBeTruthy();
    expect(screen.queryByText("Members")).toBeNull();
    expect(screen.getByText("pat")).toBeTruthy();
    expect(screen.getByText("x")).toBeTruthy();
  });

  it("shell_admin_nav", () => {
    render(wrap(<AppShell me={chris}>x</AppShell>));
    expect(screen.getByText("Members")).toBeTruthy();
  });

  it("nav_items_present", () => {
    render(wrap(<AppShell me={pat}>x</AppShell>));
    const runs = screen.getByRole("link", { name: "Runs" });
    expect(runs.getAttribute("href")).toBe("/runs");
    expect(runs.getAttribute("aria-current")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Tokens" }).getAttribute("aria-current")).toBeNull();
  });

  it("nav_narrow_has_toggle", () => {
    vi.stubGlobal("innerWidth", 500);
    vi.stubGlobal(
      "matchMedia",
      vi.fn((q: string) => ({
        matches: (() => { const m = /\(width < (\d+)px\)/.exec(q); return m ? window.innerWidth < Number(m[1]) : false; })(),
        media: q,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );
    render(wrap(<AppShell me={pat}>x</AppShell>));
    // narrow mode really engaged: inline links are gone
    expect(screen.queryByRole("link", { name: "Tokens" })).toBeNull();
    const runsLink = screen.queryByRole("link", { name: "Runs" });
    const toggle = screen.queryAllByRole("button").find((b) => b.getAttribute("aria-controls"));
    expect(runsLink || toggle).toBeTruthy();
  });

  it("shell_signout", async () => {
    mocked.signout.mockResolvedValue(undefined);
    render(wrap(<AppShell me={pat}>x</AppShell>));
    fireEvent.click(screen.getByRole("button", { name: /account menu/i }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Sign out" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/signin"));
    expect(mocked.signout).toHaveBeenCalled();
  });

  it("user_menu_links", async () => {
    render(wrap(<AppShell me={pat}>x</AppShell>));
    expect(screen.queryByRole("menuitem", { name: "Sign out" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /account menu/i }));
    const settings = await screen.findByRole("menuitem", { name: "Settings" });
    expect((settings.closest("a") ?? settings).getAttribute("href")).toBe("/settings");
    expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeTruthy();
  });

  it("nav_end_aligned", () => {
    render(wrap(<AppShell me={pat}>x</AppShell>));
    const end = screen.getByTestId("nav-end");
    expect(end.className).toMatch(/end/);
    expect(end.querySelector("[aria-haspopup]")?.textContent).toContain("pat");
    expect(screen.queryByRole("button", { name: /^sign out$/i })).toBeNull();
  });
});

describe("theme", () => {
  const themed = (n: React.ReactNode) => <ThemeModeProvider>{n}</ThemeModeProvider>;
  beforeEach(() => window.localStorage.clear());

  it("theme_default_system", async () => {
    mocked.me.mockResolvedValue(pat);
    render(themed(<Settings />));
    const sys = await screen.findByRole("radio", { name: "System" });
    expect(sys.getAttribute("aria-checked")).toBe("true");
    expect(window.localStorage.getItem("slc-theme")).toBeNull();
  });

  it("theme_toggle_sets_mode", async () => {
    mocked.me.mockResolvedValue(pat);
    render(themed(<Settings />));
    fireEvent.click(await screen.findByRole("radio", { name: "Dark" }));
    expect(window.localStorage.getItem("slc-theme")).toBe("dark");
    await waitFor(() => expect(document.documentElement.getAttribute("data-theme")).toBe("dark"));
  });

  it("settings_theme_control", async () => {
    mocked.me.mockResolvedValue(pat);
    render(themed(<Settings />));
    expect(await screen.findByRole("tab", { name: "Appearance" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Appearance" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Account" })).toBeTruthy();
    expect(screen.queryByText("pat@example.com")).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: "Dark" }));
    expect(window.localStorage.getItem("slc-theme")).toBe("dark");
  });

  it("theme_restored_from_storage", async () => {
    window.localStorage.setItem("slc-theme", "light");
    mocked.me.mockResolvedValue(pat);
    render(themed(<Settings />));
    const light = await screen.findByRole("radio", { name: "Light" });
    expect(light.getAttribute("aria-checked")).toBe("true");
  });
});

describe("signin", () => {
  it("signin_error", async () => {
    mocked.signin.mockResolvedValue({ error: "wrong handle or password" });
    render(wrap(<SignIn />));
    fireEvent.change(screen.getByLabelText(/handle/i), { target: { value: "chris" } });
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "bad" } });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(await screen.findByText("wrong handle or password")).toBeTruthy();
    expect(mocked.signin).toHaveBeenCalledWith("chris", "bad");
    expect(push).not.toHaveBeenCalled();
  });

  it("signin_ok", async () => {
    mocked.signin.mockResolvedValue({});
    render(wrap(<SignIn />));
    fireEvent.change(screen.getByLabelText(/handle/i), { target: { value: "chris" } });
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "password1234" } });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs"));
  });

  it.each([
    ["https://evil.com", "/runs"],
    ["//evil.com", "/runs"],
    ["/runs/chris%2Fx", "/runs/chris%2Fx"],
  ])("signin_next_%s", async (next, want) => {
    window.history.pushState({}, "", "/signin?next=" + encodeURIComponent(next));
    mocked.signin.mockResolvedValue({});
    render(wrap(<SignIn />));
    fireEvent.change(screen.getByLabelText(/handle/i), { target: { value: "chris" } });
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "password1234" } });
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() => expect(push).toHaveBeenCalledWith(want));
    window.history.pushState({}, "", "/");
  });
});

describe("register", () => {
  it("register_invite", async () => {
    window.history.pushState({}, "", "/register?code=c0de");
    mocked.invite.mockResolvedValue({ handle: "dana", email: "dana@example.com" });
    render(wrap(<Register />));
    expect(await screen.findByText("dana")).toBeTruthy();
    expect(screen.getByText("dana@example.com")).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "short" } });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByText(/at least 12 characters/)).toBeTruthy();
    expect(mocked.invite).toHaveBeenCalledWith("c0de");
    expect(mocked.register).not.toHaveBeenCalled();
  });

  it("register_ok", async () => {
    window.history.pushState({}, "", "/register?code=c0de");
    mocked.invite.mockResolvedValue({ handle: "dana", email: "dana@example.com" });
    mocked.register.mockResolvedValue({});
    render(wrap(<Register />));
    await screen.findByText("dana");
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "password1234" } });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));
    await waitFor(() => expect(mocked.register).toHaveBeenCalledWith("c0de", "password1234"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs"));
  });

  it("register_bad_code", async () => {
    window.history.pushState({}, "", "/register?code=nope");
    mocked.invite.mockResolvedValue(null);
    render(wrap(<Register />));
    expect(await screen.findByText(/invalid or expired/i)).toBeTruthy();
  });
});
