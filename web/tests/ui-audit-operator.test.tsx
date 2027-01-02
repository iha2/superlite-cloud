import { describe, expect, it, vi, beforeAll, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { HStack } from "@astryxdesign/core/HStack";

configure({ asyncUtilTimeout: 4000 });

vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), signout: vi.fn() } }));
vi.mock("@/lib/apiOperator", () => ({
  opApi: { workspaces: vi.fn(), createWorkspace: vi.fn(), workspace: vi.fn(), invite: vi.fn(), operators: vi.fn(), revoke: vi.fn(), grant: vi.fn(), setRole: vi.fn(), removeMember: vi.fn(), lock: vi.fn(), deleteWorkspace: vi.fn() },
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

const a = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const o = opApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
const VALID = "Valid for 7 days, works once.";
const AT = "2026-12-11T10:40:00Z";
const detail = {
  id: "w_acme",
  name: "acme",
  deleted_at: "2026-12-11T00:00:00Z",
  purge_at: "2027-01-10T12:00:00Z",
  members: [{ id: "m_dana", handle: "dana", email: "dana@acme.com", role: "admin", locked: false }],
  runs: [],
  audit: [
    { at: AT, actor: "m_op", actor_name: "chris", action: "member.lock", target: "m_dana", target_name: "dana" },
    { at: AT, actor: "m_old", action: "run.cancel", target: "t_old" },
  ],
};

beforeAll(() => {
  const d = HTMLDialogElement.prototype as Partial<HTMLDialogElement>;
  d.showModal ??= function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  d.close ??= function (this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});
afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  a.me.mockResolvedValue({ handle: "chris", role: "admin", workspace: "demo", workspace_id: "w_demo", operator: true });
  o.workspaces.mockResolvedValue([
    { id: "w_acme", name: "acme", members: 1, admins: ["dana"], live_runs: 0, runs_30d: 1, created: "2026-12-01T12:00:00Z" },
  ]);
  o.operators.mockResolvedValue(["chris", "pat"]);
  o.workspace.mockResolvedValue(detail);
  o.revoke.mockResolvedValue({});
});

const times = () => Array.from(document.querySelectorAll("time")).map((t) => t.getAttribute("datetime") ?? "");

describe("operator audit", () => {
  it("audit names", async () => {
    render(wrap(<Drill />));
    fireEvent.click(await screen.findByRole("tab", { name: "Audit" }));
    await screen.findByText("t_old");
    const table = within(screen.getByRole("table"));
    expect(table.getByText("chris")).toBeTruthy();
    expect(table.getByText("dana")).toBeTruthy();
    expect(table.queryByText("m_dana")).toBeNull();
    expect(table.getByText("m_old")).toBeTruthy();
  });

  it("dates", async () => {
    render(wrap(<Drill />));
    fireEvent.click(await screen.findByRole("tab", { name: "Audit" }));
    await screen.findByText("m_old");
    expect(screen.queryByText(AT)).toBeNull();
    expect(times().filter((t) => t.startsWith("2026-12-11T10:40"))).toHaveLength(2);
    expect(times().some((t) => t.startsWith("2027-01-10"))).toBe(true);
    cleanup();
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    expect(times().some((t) => t.startsWith("2026-12-01"))).toBe(true);
    expect(screen.queryByText("2026-12-01T12:00:00Z")).toBeNull();
  });
});

describe("operator revoke", () => {
  it("revoke confirms", async () => {
    render(wrap(<Operator />));
    fireEvent.click(await screen.findByRole("button", { name: "Revoke pat" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(o.revoke).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Revoke pat" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Revoke" }));
    await waitFor(() => expect(o.revoke).toHaveBeenCalledWith("pat"));
  });
});

describe("invite validity", () => {
  it("shows on a new workspace's link", async () => {
    o.createWorkspace.mockResolvedValue({ invite_url: "/register?code=c0de" });
    render(wrap(<Operator />));
    await screen.findByRole("link", { name: "acme" });
    expect(screen.queryByText(VALID)).toBeNull();
    fireEvent.change(screen.getByLabelText(/workspace name/i), { target: { value: "zeta" } });
    fireEvent.change(screen.getByLabelText(/admin email/i), { target: { value: "zed@zeta.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
    expect(await screen.findByText(VALID)).toBeTruthy();
  });

  it("shows on a member's link", async () => {
    o.invite.mockResolvedValue({ url: "/register?code=ok" });
    render(wrap(<Drill />));
    fireEvent.change(await screen.findByLabelText(/invite handle/i), { target: { value: "sam" } });
    expect(screen.queryByText(VALID)).toBeNull();
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "sam@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    expect(await screen.findByText(VALID)).toBeTruthy();
  });
});

describe("an invite that stops working", () => {
  const drop = async (name: string) => {
    fireEvent.change(await screen.findByLabelText(`Type ${name} to confirm`), { target: { value: name } });
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  };
  const invited = async () => {
    o.workspace.mockResolvedValue({ ...detail, deleted_at: undefined, purge_at: undefined });
    o.invite.mockResolvedValue({ url: "/register?code=ok" });
    render(wrap(<Drill />));
    fireEvent.change(await screen.findByLabelText(/invite handle/i), { target: { value: "dana" } });
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "dana@acme.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    await screen.findByText(VALID);
  };

  it("goes when its member is locked", async () => {
    o.lock.mockResolvedValue({});
    await invited();
    fireEvent.click(screen.getByRole("button", { name: "Lock dana" }));
    await waitFor(() => expect(screen.queryByText(VALID)).toBeNull());
  });

  it("goes when its workspace is deleted on the workspace page", async () => {
    o.deleteWorkspace.mockResolvedValue({});
    await invited();
    fireEvent.click(screen.getByRole("button", { name: "Delete workspace" }));
    await drop("acme");
    await waitFor(() => expect(screen.queryByText(VALID)).toBeNull());
  });

  it.each([["zeta", false], ["acme", true]])("in the workspace list: deleting %s", async (gone, stays) => {
    const ws = { members: 1, admins: [], live_runs: 0, runs_30d: 0, created: AT };
    o.workspaces.mockResolvedValue([{ id: "w_acme", name: "acme", ...ws }, { id: "w_zeta", name: "zeta", ...ws }]);
    o.createWorkspace.mockResolvedValue({ invite_url: "/register?code=c0de" });
    o.deleteWorkspace.mockResolvedValue({});
    render(wrap(<Operator />));
    fireEvent.change(await screen.findByLabelText(/workspace name/i), { target: { value: "zeta" } });
    fireEvent.change(screen.getByLabelText(/admin email/i), { target: { value: "zed@zeta.io" } });
    fireEvent.click(screen.getByRole("button", { name: "Create workspace" }));
    await screen.findByText(VALID);
    const row = screen.getByRole("link", { name: gone }).closest("tr")!;
    const loads = o.workspaces.mock.calls.length;
    fireEvent.click(within(row).getByRole("button", { name: /delete/i }));
    await drop(gone);
    await waitFor(() => expect(o.workspaces.mock.calls.length).toBeGreaterThan(loads));
    expect(screen.queryByText(VALID) !== null).toBe(stays);
  });
});

describe("G38 wide wrapper", () => {
  it("operator pages", async () => {
    const inWide = () => {
      const tables = screen.getAllByRole("table");
      for (const t of tables) expect(t.closest('[class*="wide"]')).toBeTruthy();
      return tables.length;
    };
    render(wrap(<Operator />));
    await screen.findByRole("button", { name: "Revoke pat" });
    expect(inWide()).toBe(2);
    cleanup();
    render(wrap(<Drill />));
    await screen.findByRole("button", { name: "Remove dana" });
    expect(inWide()).toBe(1);
    fireEvent.click(screen.getByRole("tab", { name: "Audit" }));
    await screen.findByText("t_old");
    expect(inWide()).toBe(1);
  });
});

describe("a removed member's invite link", () => {
  it("goes away", async () => {
    o.invite.mockResolvedValue({ url: "/register?code=ok" });
    o.removeMember.mockResolvedValue({});
    render(wrap(<Drill />));
    fireEvent.change(await screen.findByLabelText(/invite handle/i), { target: { value: "Dana" } });
    fireEvent.change(screen.getByLabelText(/invite email/i), { target: { value: "dana@acme.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Create invite" }));
    await screen.findByText(VALID);
    fireEvent.click(screen.getByRole("button", { name: "Remove dana" }));
    const d = await screen.findByRole("dialog");
    fireEvent.click(within(d).getAllByRole("button").find((b) => /remove/i.test(b.textContent ?? ""))!);
    await waitFor(() => expect(screen.queryByText(VALID)).toBeNull());
  });
});

// A dialog opened from `clickAction` is a transition update, so React held it back while any other action ran.
describe("dialogs while another action runs", () => {
  const hung = () => new Promise<never>(() => {});

  it("workspace delete opens during a grant", async () => {
    o.grant.mockReturnValue(hung());
    render(wrap(<Operator />));
    const del = await screen.findByRole("button", { name: "Delete acme" });
    fireEvent.change(screen.getByLabelText(/grant operator to/i), { target: { value: "sam" } });
    fireEvent.click(screen.getByRole("button", { name: "Grant" }));
    fireEvent.click(del);
    expect(screen.queryByRole("dialog")).not.toBeNull();
  });

  it.each(["Remove dana", "Delete workspace"])("%s opens during a role change", async (name) => {
    o.workspace.mockResolvedValue({ ...detail, deleted_at: undefined, purge_at: undefined });
    o.setRole.mockReturnValue(hung());
    render(wrap(<Drill />));
    fireEvent.click(await screen.findByRole("button", { name: "Make member dana" }));
    fireEvent.click(screen.getByRole("button", { name }));
    expect(screen.queryByRole("dialog")).not.toBeNull();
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

describe("F-T14-3 form rows on a phone", () => {
  it("operator rows wrap", async () => {
    const rowOf = (name: string) => screen.getByRole("button", { name }).closest(".astryx-stack")!;
    render(wrap(<Operator />));
    await screen.findByRole("button", { name: "Grant" });
    expectWraps(rowOf("Grant"));
    expectWraps(rowOf("Create workspace"));
    cleanup();
    render(wrap(<Drill />));
    await screen.findByRole("button", { name: "Create invite" });
    expectWraps(rowOf("Create invite"));
  });
});
