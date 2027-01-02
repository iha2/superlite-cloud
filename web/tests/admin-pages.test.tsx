import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

vi.mock("@/lib/api", () => ({
  api: {
    me: vi.fn(),
    signout: vi.fn(),
    tokens: vi.fn(),
    createToken: vi.fn(),
    revokeToken: vi.fn(),
    members: vi.fn(),
    lockMember: vi.fn(),
    unlockMember: vi.fn(),
    removeMember: vi.fn(),
    invites: vi.fn(),
    cancelInvite: vi.fn(),
    createInvite: vi.fn(),
    setMemberEmail: vi.fn(),
    agents: vi.fn(),
    keys: vi.fn(),
    saveKey: vi.fn(),
    connect: vi.fn(),
  },
}));
vi.mock("@/lib/apiFactory", () => ({
  factoryApi: { tokens: vi.fn(), saveToken: vi.fn(), removeToken: vi.fn() },
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/tokens",
}));

import { api } from "@/lib/api";
import { factoryApi } from "@/lib/apiFactory";
import Tokens from "../app/tokens/page";
import Members from "../app/members/page";
import Setup from "../app/setup/page";

const m = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
const pat = { handle: "pat", email: "pat@example.com", role: "member", workspace: "demo" };
const chris = { handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo" };
const tk = { id: "tk_1", name: "ci", created: "2026-11-30T09:12:00Z", last_used: null };
const env = "SUPERLITE_CLOUD_URL=http://localhost:3100\nSUPERLITE_CLOUD_TOKEN=slc_4f9c";
const writeText = vi.fn();

async function clickReady(name: RegExp | string) {
  const button = await screen.findByRole("button", { name });
  await waitFor(() => {
    expect(button.getAttribute("aria-busy")).not.toBe("true");
    expect(button.getAttribute("aria-disabled")).not.toBe("true");
    expect((button as HTMLButtonElement).disabled).toBe(false);
  });
  fireEvent.click(button);
}

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  m.me.mockResolvedValue(chris);
  m.invites.mockResolvedValue([]);
  Object.assign(navigator, { clipboard: { writeText } });
});

describe("tokens", () => {
  it("retains the name on failure and clears the error after success", async () => {
    m.tokens.mockResolvedValue([]);
    m.createToken.mockResolvedValueOnce({ error: "token denied" }).mockResolvedValueOnce({ env });
    render(wrap(<Tokens />));
    const input = await screen.findByLabelText(/token name/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "laptop" } });
    await clickReady("Create token");
    expect(await screen.findByText("token denied")).toBeTruthy();
    expect(input.value).toBe("laptop");
    await clickReady("Create token");
    expect(await screen.findByText(/SUPERLITE_CLOUD_TOKEN/)).toBeTruthy();
    expect(input.value).toBe("");
    expect(screen.queryByText("token denied")).toBeNull();
  });

  it("token_once", async () => {
    m.tokens.mockResolvedValue([tk]);
    m.createToken.mockResolvedValue({ token: "slc_4f9c", env });
    const { unmount } = render(wrap(<Tokens />));
    await screen.findByText("ci");
    fireEvent.change(screen.getByLabelText(/token name/i), { target: { value: "laptop" } });
    fireEvent.click(screen.getByRole("button", { name: /create token/i }));
    expect(await screen.findByText(/SUPERLITE_CLOUD_TOKEN=slc_4f9c/)).toBeTruthy();
    expect(m.createToken).toHaveBeenCalledWith("laptop");
    fireEvent.click(screen.getByRole("button", { name: /copy/i }));
    expect(writeText).toHaveBeenCalledWith(env);
    unmount();
    const { container } = render(wrap(<Tokens />));
    await screen.findByText("ci");
    expect(container.textContent).not.toContain("slc_");
  });

  it("token_dismiss_clears", async () => {
    m.tokens.mockResolvedValue([]);
    m.createToken.mockResolvedValue({ token: "slc_4f9c", env });
    const { container } = render(wrap(<Tokens />));
    await screen.findByLabelText(/token name/i);
    fireEvent.change(screen.getByLabelText(/token name/i), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: /create token/i }));
    await screen.findByText(/slc_4f9c/);
    fireEvent.click(screen.getByRole("button", { name: /done/i }));
    expect(container.textContent).not.toContain("slc_");
  });

  it("token_name_limit", async () => {
    m.tokens.mockResolvedValue([]);
    m.createToken.mockResolvedValue({ token: "slc_1", env });
    render(wrap(<Tokens />));
    const input = await screen.findByLabelText(/token name/i);
    fireEvent.change(input, { target: { value: "a".repeat(80) } });
    fireEvent.click(screen.getByRole("button", { name: /create token/i }));
    await waitFor(() => expect(m.createToken).toHaveBeenCalledWith("a".repeat(60)));
  });

  it("revoke", async () => {
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    };
    m.tokens.mockResolvedValue([tk]);
    m.revokeToken.mockResolvedValue({});
    render(wrap(<Tokens />));
    await screen.findByText("ci");
    fireEvent.click(screen.getByRole("button", { name: /revoke/i }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(m.revokeToken).toHaveBeenCalledWith("tk_1"));
    await waitFor(() => expect(screen.queryByText("ci")).toBeNull());
  });
});

describe("members", () => {
  const mem = { id: "m_1", handle: "pat", email: "pat@example.com", role: "member", locked: false };

  it("retains the invite handle on failure and clears the error on success", async () => {
    m.members.mockResolvedValue([]);
    m.createInvite.mockResolvedValueOnce({ error: "handle taken" }).mockResolvedValueOnce({ url: "/register?code=ok" });
    render(wrap(<Members />));
    const input = await screen.findByLabelText(/invite handle/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "dana" } });
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "dana@example.com" } });
    await clickReady("Create invite");
    expect(await screen.findByText("handle taken")).toBeTruthy();
    expect(input.value).toBe("dana");
    expect(screen.queryByText(/undefined/)).toBeNull();
    await clickReady("Create invite");
    expect(await screen.findByText(`${window.location.origin}/register?code=ok`)).toBeTruthy();
    expect(input.value).toBe("");
    expect(screen.queryByText("handle taken")).toBeNull();
  });

  it("members_lock_invite", async () => {
    m.members.mockResolvedValue([mem]);
    m.lockMember.mockResolvedValue({});
    m.createInvite.mockResolvedValue({ code: "c0de", url: "/register?code=c0de" });
    render(wrap(<Members />));
    await clickReady(/^lock/i);
    await waitFor(() => expect(m.lockMember).toHaveBeenCalledWith("m_1"));
    fireEvent.change(await screen.findByLabelText(/invite handle/i), { target: { value: "dana" } });
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "dana@example.com" } });
    await clickReady(/create invite/i);
    expect(
      await screen.findByText(`${window.location.origin}/register?code=c0de`),
    ).toBeTruthy();
    expect(m.createInvite).toHaveBeenCalledWith("dana", "dana@example.com");
  });

  it("invite_requires_an_email", async () => {
    m.members.mockResolvedValue([]);
    render(wrap(<Members />));
    fireEvent.change(await screen.findByLabelText(/invite handle/i), { target: { value: "dana" } });
    await clickReady(/create invite/i);
    expect(await screen.findByText("enter the new member's email address")).toBeTruthy();
    expect(m.createInvite).not.toHaveBeenCalled();
  });

  it("member_email_edit", async () => {
    m.members.mockResolvedValue([mem]);
    m.setMemberEmail.mockResolvedValueOnce({ error: "email already in use" }).mockResolvedValueOnce({});
    render(wrap(<Members />));
    await clickReady(/edit email of pat/i);
    const input = (await screen.findByLabelText(/email for pat/i)) as HTMLInputElement;
    expect(input.value).toBe("pat@example.com");
    fireEvent.change(input, { target: { value: "pat2@example.com" } });
    await clickReady("Save email");
    expect(await screen.findByText("email already in use")).toBeTruthy();
    expect(m.setMemberEmail).toHaveBeenCalledWith("m_1", "pat2@example.com");
    await clickReady("Save email");
    await waitFor(() => expect(screen.queryByLabelText(/email for pat/i)).toBeNull());
    expect(screen.queryByText("email already in use")).toBeNull();
  });

  it("members_unlock_remove_cancel", async () => {
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    };
    m.members.mockResolvedValue([
      { ...mem, locked: true },
      { id: "m_2", handle: "sam", email: "sam@example.com", role: "member", locked: false, removed: true },
    ]);
    m.invites.mockResolvedValue([{ code: "c0de", handle: "dana", created: "2026-12-11T10:00:00Z" }]);
    m.unlockMember.mockResolvedValue({});
    m.removeMember.mockResolvedValue({});
    m.cancelInvite.mockResolvedValue({});
    render(wrap(<Members />));
    await screen.findByText("pat@example.com");
    expect(screen.getByText("removed")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Remove" })).toHaveLength(1);
    expect(screen.getByText("Pending invites")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(await screen.findByText(/Their runs move to you as owner; they stay credited as the starter/)).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(m.removeMember).toHaveBeenCalledWith("m_1"));
    fireEvent.click(screen.getByRole("button", { name: "Unlock" }));
    await waitFor(() => expect(m.unlockMember).toHaveBeenCalledWith("m_1"));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel invite" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel invite" }));
    await waitFor(() => expect(m.cancelInvite).toHaveBeenCalledWith("c0de"));
  });

  it("members_self_row_badge_no_actions", async () => {
    m.members.mockResolvedValue([
      { id: "m_0", handle: "chris", email: "chris@example.com", role: "admin", locked: false },
      mem,
    ]);
    render(wrap(<Members />));
    await screen.findByText("pat@example.com");
    expect(screen.getByText("you")).toBeTruthy();
    const row = screen.getByText("chris@example.com").closest("tr")!;
    expect(row.querySelectorAll("button").length).toBe(0);
    expect(screen.getAllByRole("button", { name: "Remove" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Lock" })).toHaveLength(1);
    expect(screen.getByText("No pending invites")).toBeTruthy();
    expect(screen.queryByText("No data")).toBeNull();
  });

  it("members_hidden_for_member", async () => {
    m.me.mockResolvedValue(pat);
    render(wrap(<Members />));
    expect(await screen.findByText("Admins only")).toBeTruthy();
    expect(m.members).not.toHaveBeenCalled();
    expect(m.invites).not.toHaveBeenCalled();
  });
});

describe("setup", () => {
  beforeEach(() => {
    m.agents.mockResolvedValue([{ name: "claude", version: "2.4.1", ok: true }]);
    m.keys.mockResolvedValue([
      { provider: "anthropic", masked: "****a1b2" },
      { provider: "openai", masked: null },
    ]);
    m.connect.mockResolvedValue({ command: "superlite-cli cloud login --url http://localhost:3100" });
    m.saveKey.mockResolvedValue({});
    (factoryApi.tokens as ReturnType<typeof vi.fn>).mockResolvedValue([
      { agent: "claude", version: "2.4.1", installed: true, masked: "set", set_by: "chris", tested_at: null, ready: true, hint: "h" },
    ]);
  });

  it("setup_no_keys", async () => {
    render(wrap(<Setup />));
    await screen.findByText(/2\.4\.1/);
    expect(screen.queryByText("****a1b2")).toBeNull();
    expect(screen.queryByLabelText(/openai key/i)).toBeNull();
    expect(m.keys).not.toHaveBeenCalled();
    const link = screen.getByRole("link", { name: /Model keys/ });
    expect(link.getAttribute("href")).toBe("/settings");
  });

  it("connect_command", async () => {
    render(wrap(<Setup />));
    const cmd = "superlite-cli cloud login --url http://localhost:3100";
    expect(await screen.findByText(cmd)).toBeTruthy();
    expect(screen.getByText(/2\.4\.1/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /copy/i }));
    expect(writeText).toHaveBeenCalledWith(cmd);
  });
});
