import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, configure } from "@testing-library/react";

// Under full-suite load the dialog animation can exceed the 1s default.
configure({ asyncUtilTimeout: 4000 });
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), signout: vi.fn() } }));
vi.mock("@/lib/apiOperator", () => ({
  opApi: {
    workspaces: vi.fn(),
    createWorkspace: vi.fn(),
    workspace: vi.fn(),
    setRole: vi.fn(),
    lock: vi.fn(),
    invite: vi.fn(),
    operators: vi.fn(),
    grant: vi.fn(),
    revoke: vi.fn(),
    deleteWorkspace: vi.fn(),
    restoreWorkspace: vi.fn(),
    unlock: vi.fn(),
    removeMember: vi.fn(),
  },
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/operator",
  useParams: () => ({ name: "acme" }),
}));

import { api } from "@/lib/api";
import { opApi } from "@/lib/apiOperator";
import Operator from "../app/operator/page";
import Drill from "../app/operator/[name]/page";
import { AppShell } from "@/components/AppShell";

const a = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const o = opApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
const base = { handle: "chris", email: "chris@example.com", role: "admin" as const, workspace: "demo" };
const op = { ...base, operator: true };
const writeText = vi.fn();
const wss = [
  { name: "demo", members: 3, admins: ["chris"], live_runs: 2, runs_30d: 42, created: "2026-11-26T00:00:00Z" },
  { name: "acme", members: 5, admins: ["dana"], live_runs: 0, runs_30d: 17, created: "2026-12-01T00:00:00Z" },
];
const detail = {
  members: [
    { id: "m_dana", handle: "dana", email: "dana@acme.com", role: "admin", locked: false },
    { id: "m_lee", handle: "lee", email: "lee@acme.com", role: "member", locked: false },
  ],
  runs: [],
  audit: [{ at: "2026-12-11T10:40:00Z", actor: "chris", action: "created workspace", target: "acme" }],
};

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  a.me.mockResolvedValue(op);
  o.workspaces.mockResolvedValue(wss);
  o.operators.mockResolvedValue(["chris"]);
  o.workspace.mockResolvedValue(detail);
  Object.assign(navigator, { clipboard: { writeText } });
});

describe("nav", () => {
  it("nav_items_full", () => {
    const names = () => screen.getAllByRole("link").map((l) => l.textContent).filter((t) => !["Skip to content", "Superlite Cloud"].includes(t ?? ""));
    const { unmount } = render(wrap(<AppShell me={{ ...base, role: "member" }}>x</AppShell>));
    expect(names()).toEqual(["Runs", "Repos", "Insights", "Tokens", "Setup"]);
    expect(screen.queryByText("Members")).toBeNull();
    expect(screen.queryByText("Operator")).toBeNull();
    unmount();
    render(wrap(<AppShell me={op}>x</AppShell>));
    expect(names()).toEqual(["Runs", "Repos", "Insights", "Tokens", "Members", "Operator", "Setup"]);
    expect(screen.getByRole("link", { name: "Members" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Operator" }).getAttribute("href")).toBe("/operator");
    expect(screen.getByRole("link", { name: "Repos" }).getAttribute("href")).toBe("/repos");
    expect(screen.getByRole("link", { name: "Insights" }).getAttribute("href")).toBe("/insights");
  });
});

describe("operator console", () => {
  it("operator_list", async () => {
    render(wrap(<Operator />));
    const link = await screen.findByRole("link", { name: "acme" });
    expect(link.getAttribute("href")).toBe("/operator/acme");
    expect(screen.getByText("dana")).toBeTruthy();
    expect(screen.getByText("42")).toBeTruthy();
    expect(screen.getByText("17")).toBeTruthy();
    expect(screen.getByText("2026-12-01")).toBeTruthy();
  });

  it("create_workspace_invite", async () => {
    o.createWorkspace.mockResolvedValue({ invite_url: "/register?code=c0de" });
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    fireEvent.change(screen.getByLabelText(/workspace name/i), { target: { value: "zeta" } });
    fireEvent.change(screen.getByLabelText(/admin email/i), { target: { value: "zed@zeta.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
    expect(await screen.findByText(`${window.location.origin}/register?code=c0de`)).toBeTruthy();
    expect(o.createWorkspace).toHaveBeenCalledWith("zeta", "zed@zeta.io");
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/register?code=c0de`);
  });

  it("grant_revoke", async () => {
    o.grant.mockResolvedValue({});
    o.revoke.mockResolvedValue({ error: "can't revoke the last operator" });
    o.operators.mockResolvedValue(["chris", "pat"]);
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    fireEvent.change(screen.getByLabelText(/grant operator to/i), { target: { value: "pat" } });
    fireEvent.click(screen.getByRole("button", { name: "Grant" }));
    await waitFor(() => expect(o.grant).toHaveBeenCalledWith("pat"));
    fireEvent.click(await screen.findByRole("button", { name: "Revoke chris" }));
    await waitFor(() => expect(o.revoke).toHaveBeenCalledWith("chris"));
    expect(await screen.findByText("can't revoke the last operator")).toBeTruthy();
  });

  it("revoke_disabled_for_last_operator", async () => {
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    const btn = await screen.findByRole("button", { name: "Revoke chris" });
    expect((btn as HTMLButtonElement).disabled || btn.getAttribute("aria-disabled") === "true").toBe(true);
    expect(screen.getByText("last operator")).toBeTruthy();
  });

  it("non_operator_page", async () => {
    a.me.mockResolvedValue(base);
    render(wrap(<Operator />));
    expect(await screen.findByText("Not found")).toBeTruthy();
    expect(o.workspaces).not.toHaveBeenCalled();
  });
});

describe("operator drill", () => {
  it("retains a failed invite and clears the error after success", async () => {
    o.invite.mockResolvedValueOnce({ error: "invite denied" }).mockResolvedValueOnce({ url: "/register?code=ok" });
    render(wrap(<Drill />));
    const input = await screen.findByLabelText(/invite handle/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "sam" } });
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    expect(await screen.findByText("invite denied")).toBeTruthy();
    expect(input.value).toBe("sam");
    expect(screen.queryByText(/undefined/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    expect(await screen.findByText(`${window.location.origin}/register?code=ok`)).toBeTruthy();
    expect(input.value).toBe("");
    expect(screen.queryByText("invite denied")).toBeNull();
  });

  it("links operator runs by task id", async () => {
    o.workspace.mockResolvedValue({ ...detail, runs: [
      { id: "t_1", ref: "dana/duplicate", name: "duplicate", owner_handle: "dana", started_by: "dana", repo: "acme/web", status: "done", updated: new Date().toISOString() },
    ] });
    render(wrap(<Drill />));
    fireEvent.click(await screen.findByRole("tab", { name: "Runs" }));
    expect((await screen.findByRole("link", { name: "duplicate" })).getAttribute("href")).toBe("/operator/acme/runs/t_1");
  });

  it("operator_drill", async () => {
    o.setRole.mockResolvedValue({});
    o.lock.mockResolvedValue({});
    render(wrap(<Drill />));
    expect(await screen.findByText("dana@acme.com")).toBeTruthy();
    expect(o.workspace).toHaveBeenCalledWith("acme");
    fireEvent.click(screen.getByRole("button", { name: "Make admin lee" }));
    await waitFor(() => expect(o.setRole).toHaveBeenCalledWith("acme", "m_lee", "admin"));
    fireEvent.click(screen.getByRole("button", { name: "Make member dana" }));
    await waitFor(() => expect(o.setRole).toHaveBeenCalledWith("acme", "m_dana", "member"));
    fireEvent.click(screen.getByRole("button", { name: "Lock lee" }));
    await waitFor(() => expect(o.lock).toHaveBeenCalledWith("acme", "m_lee"));
    expect(screen.getByRole("tab", { name: "Runs" })).toBeTruthy();
  });

  it("drill_audit_tab_and_missing", async () => {
    render(wrap(<Drill />));
    await screen.findByText("dana@acme.com");
    fireEvent.click(screen.getByRole("tab", { name: "Audit" }));
    expect(await screen.findByText("created workspace")).toBeTruthy();
    cleanup();
    o.workspace.mockResolvedValue(null);
    render(wrap(<Drill />));
    expect(await screen.findByText("Not found")).toBeTruthy();
  });

  it("drill_non_operator", async () => {
    a.me.mockResolvedValue(base);
    render(wrap(<Drill />));
    expect(await screen.findByText("Not found")).toBeTruthy();
    expect(o.workspace).not.toHaveBeenCalled();
  });
});

const polyfill = () => {
  const d = HTMLDialogElement.prototype as Partial<HTMLDialogElement>;
  d.showModal ??= function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  d.close ??= function (this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
};

describe("delete and undo", () => {
  it("delete_disabled_with_reason", async () => {
    o.workspaces.mockResolvedValue([
      ...wss,
      { name: "busy", members: 1, admins: ["x"], live_runs: 3, runs_30d: 1, created: "2026-12-01T00:00:00Z" },
    ]);
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    const off = (el: HTMLElement) => (el as HTMLButtonElement).disabled || el.getAttribute("aria-disabled") === "true";
    expect(off(screen.getByRole("button", { name: "Delete demo" }))).toBe(true);
    expect(screen.getByText("your workspace")).toBeTruthy();
    expect(off(screen.getByRole("button", { name: "Delete busy" }))).toBe(true);
    expect(screen.getByText("has live runs")).toBeTruthy();
    expect(off(screen.getByRole("button", { name: "Delete acme" }))).toBe(false);
  });

  it("delete_dialog_needs_name_then_undo", async () => {
    polyfill();
    o.deleteWorkspace.mockResolvedValue({});
    o.restoreWorkspace.mockResolvedValue({});
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    fireEvent.click(screen.getByRole("button", { name: "Delete acme" }));
    const off = (el: HTMLElement) => (el as HTMLButtonElement).disabled || el.getAttribute("aria-disabled") === "true";
    // The dialog is mounted before it is opened and its title and label follow the clicked row's name,
    // so wait for the labelled input (not just any "Delete" button) before touching anything.
    fireEvent.change(await screen.findByLabelText(/type acme to confirm/i), { target: { value: "acm" } });
    await waitFor(() => expect(off(screen.getByRole("button", { name: "Delete" }))).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(o.deleteWorkspace).not.toHaveBeenCalled();
    fireEvent.change(await screen.findByLabelText(/type acme to confirm/i), { target: { value: "acme" } });
    o.workspaces.mockResolvedValue([
      wss[0],
      { ...wss[1], deleted_at: "2026-12-11T00:00:00Z", purge_at: "2027-01-10T00:00:00Z" },
    ]);
    await waitFor(() => expect(off(screen.getByRole("button", { name: "Delete" }))).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(o.deleteWorkspace).toHaveBeenCalledWith("acme", "acme"));
    expect(await screen.findByText("Deleted · purges 2027-01-10")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Undo delete acme" }));
    await waitFor(() => expect(o.restoreWorkspace).toHaveBeenCalledWith("acme"));
  });

  it("delete_error_in_banner", async () => {
    polyfill();
    o.deleteWorkspace.mockResolvedValue({ error: "workspace has live runs" });
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    fireEvent.click(screen.getByRole("button", { name: "Delete acme" }));
    fireEvent.change(await screen.findByLabelText(/type acme to confirm/i), { target: { value: "acme" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("workspace has live runs")).toBeTruthy();
  });

  it("drill_unlock_remove", async () => {
    polyfill();
    o.unlock.mockResolvedValue({});
    o.removeMember.mockResolvedValue({});
    o.workspace.mockResolvedValue({
      ...detail,
      members: [detail.members[0], { ...detail.members[1], locked: true }],
    });
    render(wrap(<Drill />));
    fireEvent.click(await screen.findByRole("button", { name: "Unlock lee" }));
    await waitFor(() => expect(o.unlock).toHaveBeenCalledWith("acme", "m_lee"));
    fireEvent.click(screen.getByRole("button", { name: "Remove lee" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(o.removeMember).toHaveBeenCalledWith("acme", "m_lee"));
    expect(screen.getByRole("button", { name: "Delete workspace" })).toBeTruthy();
  });
});
