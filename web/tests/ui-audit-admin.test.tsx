import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { HStack } from "@astryxdesign/core/HStack";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

vi.mock("@/lib/api", () => ({
  api: {
    me: vi.fn(),
    signout: vi.fn(),
    tokens: vi.fn(),
    createToken: vi.fn(),
    revokeToken: vi.fn(),
    members: vi.fn(),
    invites: vi.fn(),
    cancelInvite: vi.fn(),
    createInvite: vi.fn(),
    removeMember: vi.fn(),
  },
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/tokens",
}));

import { api } from "@/lib/api";
import Tokens from "../app/tokens/page";
import Members from "../app/members/page";

const m = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
const tk = { id: "tk_1", name: "laptop-key", created: "2026-11-30T09:12:00Z", last_used: null };
const dana = { code: "c_dana", handle: "dana", created: "2026-12-11T10:00:00Z" };
const eli = { code: "c_eli", handle: "eli", created: "2026-12-12T10:00:00Z" };

beforeEach(() => {
  vi.clearAllMocks();
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
  m.me.mockResolvedValue({ handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo" });
  m.members.mockResolvedValue([]);
  m.invites.mockResolvedValue([]);
});
afterEach(cleanup);

const dialog = () => screen.getByRole("dialog");
const opened = () => screen.findByRole("dialog");

describe("tokens", () => {
  it("revoke confirms", async () => {
    m.tokens.mockResolvedValue([tk]);
    m.revokeToken.mockResolvedValue({});
    render(wrap(<Tokens />));
    fireEvent.click(await screen.findByRole("button", { name: "Revoke" }));
    await opened();
    expect(within(dialog()).getByText(/laptop-key/)).toBeTruthy();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(m.revokeToken).not.toHaveBeenCalled();
    expect(screen.getByText("laptop-key")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Revoke" }));
    await opened();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(m.revokeToken).toHaveBeenCalledWith("tk_1"));
    await waitFor(() => expect(screen.queryByText("laptop-key")).toBeNull());
  });

  it("dates", async () => {
    m.tokens.mockResolvedValue([tk, { ...tk, id: "tk_2", name: "ci", last_used: "2026-12-01T08:00:00Z" }]);
    const { container } = render(wrap(<Tokens />));
    await screen.findByText("ci");
    expect(screen.getAllByText("never")).toHaveLength(1);
    expect(container.querySelectorAll("time")).toHaveLength(3);
    expect(container.textContent).not.toContain("T09:12:00Z");
  });
});

describe("members", () => {
  it("cancel invite confirms", async () => {
    m.invites.mockResolvedValue([dana]);
    m.cancelInvite.mockResolvedValue({});
    render(wrap(<Members />));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel invite" }));
    await opened();
    expect(within(dialog()).getByText(/dana/, { selector: "h2" })).toBeTruthy();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(m.cancelInvite).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel invite" }));
    await opened();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Cancel invite" }));
    await waitFor(() => expect(m.cancelInvite).toHaveBeenCalledWith("c_dana"));
  });

  it("invite validity", async () => {
    m.invites.mockResolvedValue([dana, eli]);
    m.createInvite.mockResolvedValue({ url: "/register?code=c_dana" });
    m.cancelInvite.mockResolvedValue({});
    render(wrap(<Members />));
    fireEvent.change(await screen.findByLabelText(/invite handle/i), { target: { value: "dana" } });
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "dana@example.com" } });
    expect(screen.queryByText("Valid for 7 days, works once.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    const link = `${window.location.origin}/register?code=c_dana`;
    expect(await screen.findByText(link)).toBeTruthy();
    expect(screen.getByText("Valid for 7 days, works once.")).toBeTruthy();
    const cancel = async (handle: string, code: string) => {
      const row = screen.getByRole("cell", { name: handle }).closest("tr")!;
      fireEvent.click(within(row).getByRole("button", { name: "Cancel invite" }));
      await opened();
      fireEvent.click(within(dialog()).getByRole("button", { name: "Cancel invite" }));
      await waitFor(() => expect(m.cancelInvite).toHaveBeenCalledWith(code));
    };
    await cancel("eli", "c_eli");
    await waitFor(() => expect(m.invites).toHaveBeenCalledTimes(3));
    expect(screen.getByText(link)).toBeTruthy();
    await cancel("dana", "c_dana");
    await waitFor(() => expect(screen.queryByText(link)).toBeNull());
    expect(screen.queryByText("Valid for 7 days, works once.")).toBeNull();
  });

  it("locking a person hides their link", async () => {
    m.members.mockResolvedValue([{ id: "m_dana", handle: "dana", email: "d@x.io", role: "member", locked: false }]);
    m.createInvite.mockResolvedValue({ url: "/register?code=new", row: "c_dana" });
    m.lockMember = vi.fn().mockResolvedValueOnce({ error: "not now" }).mockResolvedValue({});
    (api as unknown as Record<string, unknown>).lockMember = m.lockMember;
    render(wrap(<Members />));
    fireEvent.change(await screen.findByLabelText(/invite handle/i), { target: { value: "dana" } });
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "d@x.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    const link = `${window.location.origin}/register?code=new`;
    await screen.findByText(link);
    fireEvent.click(screen.getByRole("button", { name: "Lock" }));
    await screen.findByText("not now");
    expect(screen.getByText(link)).toBeTruthy();
    await waitFor(() => {
      // a click is ignored while the first one is still ending
      if (m.lockMember.mock.calls.length < 2) fireEvent.click(screen.getByRole("button", { name: "Lock" }));
      expect(m.lockMember).toHaveBeenCalledTimes(2);
    });
    await waitFor(() => expect(screen.queryByText(link)).toBeNull());
  });

  it("invite dates", async () => {
    m.invites.mockResolvedValue([dana]);
    const { container } = render(wrap(<Members />));
    await screen.findByRole("cell", { name: "dana" });
    expect(container.querySelectorAll("time")).toHaveLength(1);
    expect(container.textContent).not.toContain("T10:00:00Z");
  });
});

// The classes `wrap="wrap"` adds to a stack.
function expectWraps(el: Element) {
  const classes = (n: React.ReactElement) =>
    [...render(<Theme theme={themes.neutral}>{n}</Theme>).container.querySelector(".astryx-stack")!.classList];
  const plain = classes(<HStack>x</HStack>);
  const added = classes(<HStack wrap="wrap">x</HStack>).filter((c) => !plain.includes(c));
  expect(added.length).toBeGreaterThan(0);
  for (const c of added) expect(el.classList.contains(c)).toBe(true);
}

const inWide = () => {
  const tables = screen.getAllByRole("table");
  for (const t of tables) expect(t.closest('[class*="wide"]')).toBeTruthy();
  return tables.length;
};

describe("G38 wide wrapper", () => {
  it("tokens and members", async () => {
    m.tokens.mockResolvedValue([tk]);
    render(wrap(<Tokens />));
    await screen.findByText("laptop-key");
    expect(inWide()).toBe(1);
    cleanup();
    m.invites.mockResolvedValue([dana]);
    render(wrap(<Members />));
    await screen.findByRole("cell", { name: "dana" });
    expect(inWide()).toBe(2);
  });
});

describe("two invites for one person", () => {
  it("cancelling the older one keeps the newer link", async () => {
    const old = { code: "c_old", handle: "dana", created: "2026-12-10T10:00:00Z" };
    m.invites.mockResolvedValueOnce([old]).mockResolvedValue([old, dana]);
    m.createInvite.mockResolvedValue({ url: "/register?code=new", row: "c_dana" });
    m.cancelInvite.mockResolvedValue({});
    render(wrap(<Members />));
    await screen.findByRole("cell", { name: "dana" });
    fireEvent.change(screen.getByLabelText(/invite handle/i), { target: { value: "dana" } });
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "d@x.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    const link = `${window.location.origin}/register?code=new`;
    await screen.findByText(link);
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Cancel invite" })).toHaveLength(2));
    const cancel = async (n: number, calls: number) => {
      fireEvent.click(screen.getAllByRole("button", { name: "Cancel invite" })[n]);
      await opened();
      fireEvent.click(within(dialog()).getByRole("button", { name: "Cancel invite" }));
      await waitFor(() => expect(m.invites).toHaveBeenCalledTimes(calls));
    };
    await cancel(0, 3);
    expect(m.cancelInvite).toHaveBeenLastCalledWith("c_old");
    expect(screen.getByText(link)).toBeTruthy();
    await cancel(1, 4);
    expect(screen.queryByText(link)).toBeNull();
  });
});

// Before the hung tests below: their actions never end, which holds back every later transition.
describe("F-T14-3 form rows on a phone", () => {
  const rowOf = (el: Element) => el.closest(".astryx-stack:has(button)")!;

  it("token and invite rows wrap", async () => {
    m.tokens.mockResolvedValue([]);
    render(wrap(<Tokens />));
    expectWraps(rowOf(await screen.findByRole("button", { name: "Create token" })));
    cleanup();
    m.members.mockResolvedValue([sam]);
    render(wrap(<Members />));
    fireEvent.click(await screen.findByRole("button", { name: "Edit email of sam" }));
    expectWraps(rowOf(await screen.findByRole("button", { name: "Save email" })));
    expectWraps(rowOf(screen.getByRole("button", { name: "Create invite" })));
  });
});

// A confirm opened from `clickAction` is a transition update, so React held it back while any other action ran.
const hung = () => new Promise<never>(() => {});
const sam = { id: "m_sam", handle: "sam", email: "s@x.io", role: "member", locked: false };
const invite = (handle: string) => {
  fireEvent.change(screen.getByLabelText(/invite handle/i), { target: { value: handle } });
  fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "s@x.io" } });
  fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
};

describe("confirms while another action runs", () => {
  it("token revoke opens during a create", async () => {
    m.tokens.mockResolvedValue([tk]);
    m.createToken.mockReturnValue(hung());
    render(wrap(<Tokens />));
    const revoke = await screen.findByRole("button", { name: "Revoke" });
    fireEvent.change(screen.getByLabelText(/token name/i), { target: { value: "ci" } });
    fireEvent.click(screen.getByRole("button", { name: "Create token" }));
    fireEvent.click(revoke);
    expect(screen.queryByRole("dialog")).not.toBeNull();
  });

  it.each(["Cancel invite", "Remove"])("members %s opens during an invite", async (name) => {
    m.members.mockResolvedValue([sam]);
    m.invites.mockResolvedValue([dana]);
    m.createInvite.mockReturnValue(hung());
    render(wrap(<Members />));
    const button = await screen.findByRole("button", { name });
    invite("eli");
    fireEvent.click(button);
    expect(screen.queryByRole("dialog")).not.toBeNull();
  });
});

describe("stale invite link", () => {
  const link = () => `${window.location.origin}/register?code=c_sam`;

  it("goes when its invite is cancelled, however the handle was typed", async () => {
    m.invites.mockResolvedValue([{ ...dana, handle: "sam" }]);
    m.createInvite.mockResolvedValue({ url: "/register?code=c_sam" });
    m.cancelInvite.mockResolvedValue({});
    render(wrap(<Members />));
    await screen.findByRole("cell", { name: "sam" });
    invite("Sam");
    await screen.findByText(link());
    fireEvent.click(screen.getByRole("button", { name: "Cancel invite" }));
    await opened();
    fireEvent.click(within(dialog()).getByRole("button", { name: "Cancel invite" }));
    await waitFor(() => expect(screen.queryByText(link())).toBeNull());
  });

  it("goes when its member is removed", async () => {
    m.members.mockResolvedValue([sam]);
    m.createInvite.mockResolvedValue({ url: "/register?code=c_sam" });
    m.removeMember.mockResolvedValue({});
    render(wrap(<Members />));
    const remove = await screen.findByRole("button", { name: "Remove" });
    invite("sam");
    await screen.findByText(link());
    fireEvent.click(remove);
    await opened();
    fireEvent.click(within(dialog()).getByRole("button", { name: /remove/i }));
    await waitFor(() => expect(screen.queryByText(link())).toBeNull());
  });
});
