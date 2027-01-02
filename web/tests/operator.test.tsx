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
  useParams: () => ({ name: "w_acme" }),
}));

import { api } from "@/lib/api";
import { opApi } from "@/lib/apiOperator";
import Operator from "../app/operator/page";
import Drill from "../app/operator/[name]/page";
import { AppShell } from "@/components/AppShell";

const a = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const o = opApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
const base = { handle: "chris", email: "chris@example.com", role: "admin" as const, workspace: "demo", workspace_id: "w_demo" };
const op = { ...base, operator: true };
const writeText = vi.fn();
const wss = [
  { id: "w_demo", name: "demo", members: 3, admins: ["chris"], live_runs: 2, runs_30d: 42, created: "2026-11-26T00:00:00Z" },
  { id: "w_acme", name: "acme", members: 5, admins: ["dana"], live_runs: 0, runs_30d: 17, created: "2026-12-01T00:00:00Z" },
];
const detail = {
  id: "w_acme",
  name: "acme",
  members: [
    { id: "m_dana", handle: "dana", email: "dana@acme.com", role: "admin", locked: false },
    { id: "m_lee", handle: "lee", email: "lee@acme.com", role: "member", locked: false },
  ],
  runs: [],
  audit: [{ at: "2026-12-11T10:40:00Z", actor: "chris", action: "created workspace", target: "acme" }],
};

async function clickReady(name: RegExp | string, role: "button" | "tab" = "button", allowDisabled = false) {
  const element = await screen.findByRole(role, { name });
  await waitFor(() => {
    expect(element.getAttribute("aria-busy")).not.toBe("true");
    if (!allowDisabled) {
      expect(element.getAttribute("aria-disabled")).not.toBe("true");
      expect((element as HTMLButtonElement).disabled).toBe(false);
    }
  });
  fireEvent.click(element);
}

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
    expect(link.getAttribute("href")).toBe("/operator/w_acme");
    expect(screen.getByText("dana")).toBeTruthy();
    expect(screen.getByText("42")).toBeTruthy();
    expect(screen.getByText("17")).toBeTruthy();
    expect(document.querySelector('time[datetime^="2026-12-01"]')).toBeTruthy();
  });

  it("create_workspace_invite", async () => {
    o.createWorkspace.mockResolvedValue({ invite_url: "/register?code=c0de" });
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    fireEvent.change(screen.getByLabelText(/workspace name/i), { target: { value: "zeta" } });
    fireEvent.change(screen.getByLabelText(/admin email/i), { target: { value: "zed@zeta.io" } });
    await clickReady("Create workspace");
    expect(await screen.findByText(`${window.location.origin}/register?code=c0de`)).toBeTruthy();
    expect(o.createWorkspace).toHaveBeenCalledWith("zeta", "zed@zeta.io");
    await clickReady("Copy");
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/register?code=c0de`);
  });

  it("grant_revoke", async () => {
    polyfill();
    o.grant.mockResolvedValue({});
    o.revoke.mockResolvedValue({ error: "can't revoke the last operator" });
    o.operators.mockResolvedValue(["chris", "pat"]);
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    fireEvent.change(screen.getByLabelText(/grant operator to/i), { target: { value: "pat" } });
    await clickReady("Grant");
    await waitFor(() => expect(o.grant).toHaveBeenCalledWith("pat"));
    await clickReady("Revoke chris");
    await clickReady("Revoke");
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
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "sam@example.com" } });
    await clickReady("Create invite");
    expect(await screen.findByText("invite denied")).toBeTruthy();
    expect(o.invite).toHaveBeenCalledWith(expect.anything(), "sam", "sam@example.com");
    expect(input.value).toBe("sam");
    expect(screen.queryByText(/undefined/)).toBeNull();
    await clickReady("Create invite");
    expect(await screen.findByText(`${window.location.origin}/register?code=ok`)).toBeTruthy();
    expect(input.value).toBe("");
    expect(screen.queryByText("invite denied")).toBeNull();
  });

  it("links operator runs by task id", async () => {
    o.workspace.mockResolvedValue({ ...detail, runs: [
      { id: "t_1", ref: "dana/duplicate", name: "duplicate", owner_handle: "dana", started_by: "dana", repo: "acme/web", status: "done", updated: new Date().toISOString() },
    ] });
    render(wrap(<Drill />));
    await clickReady("Runs", "tab");
    expect((await screen.findByRole("link", { name: "duplicate" })).getAttribute("href")).toBe("/operator/w_acme/runs/t_1");
  });

  it("operator_drill", async () => {
    o.setRole.mockResolvedValue({});
    o.lock.mockResolvedValue({});
    render(wrap(<Drill />));
    expect(await screen.findByText("dana@acme.com")).toBeTruthy();
    expect(o.workspace).toHaveBeenCalledWith("w_acme");
    await clickReady("Make admin lee");
    await waitFor(() => expect(o.setRole).toHaveBeenCalledWith("w_acme", "m_lee", "admin"));
    await clickReady("Make member dana");
    await waitFor(() => expect(o.setRole).toHaveBeenCalledWith("w_acme", "m_dana", "member"));
    await clickReady("Lock lee");
    await waitFor(() => expect(o.lock).toHaveBeenCalledWith("w_acme", "m_lee"));
    expect(screen.getByRole("tab", { name: "Runs" })).toBeTruthy();
  });

  it("drill_audit_tab_and_missing", async () => {
    render(wrap(<Drill />));
    await screen.findByText("dana@acme.com");
    await clickReady("Audit", "tab");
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
      { id: "w_busy", name: "busy", members: 1, admins: ["x"], live_runs: 3, runs_30d: 1, created: "2026-12-01T00:00:00Z" },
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

  it("identifies_current_workspace_by_id_when_names_are_duplicated", async () => {
    o.workspaces.mockResolvedValue([
      wss[0],
      { ...wss[0], id: "w_demo_legacy", live_runs: 0 },
    ]);
    render(wrap(<Operator />));
    await screen.findAllByRole("link", { name: "demo" });

    const deletes = screen.getAllByRole("button", { name: "Delete demo" });
    const off = (el: HTMLElement) => (el as HTMLButtonElement).disabled || el.getAttribute("aria-disabled") === "true";
    expect(deletes.map(off)).toEqual([true, false]);
    expect(screen.getAllByText("your workspace")).toHaveLength(1);
  });

  it("delete_dialog_needs_name_then_undo", async () => {
    polyfill();
    o.deleteWorkspace.mockResolvedValue({});
    o.restoreWorkspace.mockResolvedValue({});
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    await clickReady("Delete acme");
    const off = (el: HTMLElement) => (el as HTMLButtonElement).disabled || el.getAttribute("aria-disabled") === "true";
    // The dialog is mounted before it is opened and its title and label follow the clicked row's name,
    // so wait for the labelled input (not just any "Delete" button) before touching anything.
    fireEvent.change(await screen.findByLabelText(/type acme to confirm/i), { target: { value: "acm" } });
    await waitFor(() => expect(off(screen.getByRole("button", { name: "Delete" }))).toBe(true));
    await clickReady("Delete", "button", true);
    expect(o.deleteWorkspace).not.toHaveBeenCalled();
    fireEvent.change(await screen.findByLabelText(/type acme to confirm/i), { target: { value: "acme" } });
    o.workspaces.mockResolvedValue([
      wss[0],
      { ...wss[1], deleted_at: "2026-12-11T00:00:00Z", purge_at: "2027-01-10T00:00:00Z" },
    ]);
    await waitFor(() => expect(off(screen.getByRole("button", { name: "Delete" }))).toBe(false));
    await clickReady("Delete");
    await waitFor(() => expect(o.deleteWorkspace).toHaveBeenCalledWith("w_acme", "acme"));
    expect(await screen.findByText("Deleted")).toBeTruthy();
    expect(document.querySelector('time[datetime^="2027-01-10"]')).toBeTruthy();
    await clickReady("Undo delete acme");
    await waitFor(() => expect(o.restoreWorkspace).toHaveBeenCalledWith("w_acme"));
  });

  it("same_name_workspaces_are_addressed_by_id", async () => {
    polyfill();
    o.deleteWorkspace.mockResolvedValue({});
    o.workspaces.mockResolvedValue([
      wss[0],
      { ...wss[1], id: "w_acme1" },
      { ...wss[1], id: "w_acme2", name: "acme" },
    ]);
    render(wrap(<Operator />));
    const links = await screen.findAllByRole("link", { name: "acme" });
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/operator/w_acme1", "/operator/w_acme2"]);
    const del = screen.getAllByRole("button", { name: "Delete acme" });
    expect(del).toHaveLength(2);
    fireEvent.click(del[1]);
    fireEvent.change(await screen.findByLabelText(/type acme to confirm/i), { target: { value: "acme" } });
    await clickReady("Delete");
    await waitFor(() => expect(o.deleteWorkspace).toHaveBeenCalledWith("w_acme2", "acme"));
  });

  it("delete_error_in_banner", async () => {
    polyfill();
    o.deleteWorkspace.mockResolvedValue({ error: "workspace has live runs" });
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    await clickReady("Delete acme");
    fireEvent.change(await screen.findByLabelText(/type acme to confirm/i), { target: { value: "acme" } });
    await clickReady("Delete");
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
    await clickReady("Unlock lee");
    await waitFor(() => expect(o.unlock).toHaveBeenCalledWith("w_acme", "m_lee"));
    await clickReady("Remove lee");
    await clickReady("Confirm remove");
    await waitFor(() => expect(o.removeMember).toHaveBeenCalledWith("w_acme", "m_lee"));
    expect(screen.getByRole("button", { name: "Delete workspace" })).toBeTruthy();
  });
});
