// UI audit G29-G31, G38: the setup page's factory tokens and connect command.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, within, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { HStack } from "@astryxdesign/core/HStack";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), signout: vi.fn(), agents: vi.fn(), connect: vi.fn() } }));
vi.mock("@/lib/apiFactory", () => ({
  factoryApi: { tokens: vi.fn(), saveToken: vi.fn(), removeToken: vi.fn() },
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/setup",
}));

import { api } from "@/lib/api";
import { factoryApi } from "@/lib/apiFactory";
import Setup from "../app/setup/page";

const a = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const f = factoryApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const operator = { handle: "chris", email: "c@example.com", role: "admin" as const, workspace: "demo", operator: true };
const row = (agent: string, extra: Record<string, unknown> = {}) => ({
  agent, version: "1.0", installed: true, masked: "****x9Qa", set_by: "m_1a2b", set_by_name: "chris", tested_at: "2026-12-20T10:00:00+00:00",
  ready: true, hint: "", ...extra,
});
const rows = [
  row("claude"),
  row("codex", { set_by_name: null }),
  row("gemini", { tested_at: null }),
  row("cursor", { masked: null, set_by: null, set_by_name: null, tested_at: null }),
];
const cmd = (agent: string) => ({ command: `superlite-cli connect ${agent}` });

HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) { this.setAttribute("open", ""); };
HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) { this.removeAttribute("open"); };

const settle = () => act(async () => {});
const page = async () => {
  const out = render(<Theme theme={themes.neutral}><Setup /></Theme>);
  await settle();
  return out;
};
const click = async (el: HTMLElement) => {
  await act(async () => { fireEvent.click(el); });
};
const cell = (agent: string) => screen.getByText(agent, { selector: "td *, td" }).closest("tr")!;
const pick = async (agent: string) => {
  await click(screen.getByRole("combobox", { name: "Agent" }));
  await click(screen.getByRole("option", { name: agent }));
};

beforeEach(() => {
  vi.clearAllMocks();
  a.me.mockResolvedValue(operator);
  a.agents.mockResolvedValue([{ name: "claude" }, { name: "codex" }, { name: "gemini" }]);
  a.connect.mockImplementation(async (n: string) => cmd(n));
  f.tokens.mockResolvedValue(rows);
  f.removeToken.mockResolvedValue({});
});
afterEach(cleanup);

// First: a hung action in a later test holds back every later transition.
describe("one token change at a time", () => {
  it.each([["a saved", {}], ["a refused", { error: "token did not work" }]])("a removal waits for %s token", async (_what, answer) => {
    let saved: (v: unknown) => void = () => {};
    f.saveToken.mockImplementationOnce(() => new Promise((r) => (saved = r)));
    await page();
    await click(screen.getByRole("button", { name: "Replace token for claude" }));
    fireEvent.change(screen.getByLabelText("Replace claude token"), { target: { value: "sk-new" } });
    await click(screen.getByRole("button", { name: "Test and save claude" }));
    expect(f.saveToken).toHaveBeenCalledWith("claude", "sk-new");
    await click(screen.getByRole("button", { name: "Remove token for codex" }));
    await click(screen.getByRole("button", { name: "Remove" }));
    expect(f.removeToken).not.toHaveBeenCalled();
    await act(async () => saved(answer));
    expect(f.removeToken).toHaveBeenCalledWith("codex");
    expect(screen.queryByText("token did not work") !== null).toBe("error" in answer);
  });
});

describe("setup page audit", () => {
  it("token details", async () => {
    await page();
    expect(cell("claude").textContent).toContain("set by chris · tested ");
    expect(cell("claude").querySelector("time")).toBeTruthy();
    expect(cell("codex").textContent).toContain("tested ");
    expect(cell("codex").textContent).not.toContain("set by");
    expect(cell("gemini").textContent).toContain("set by chris");
    expect(cell("gemini").textContent).not.toContain("tested");
    expect(cell("cursor").textContent).not.toMatch(/set by|tested|null|·/);
  });

  it("an older server without the name shows no raw id", async () => {
    f.tokens.mockResolvedValue([row("claude", { set_by_name: undefined })]);
    await page();
    expect(cell("claude").textContent).not.toMatch(/set by|m_1a2b/);
    expect(cell("claude").textContent).toContain("tested ");
  });

  it("members see no token details and cannot remove", async () => {
    a.me.mockResolvedValue({ ...operator, operator: false });
    f.tokens.mockResolvedValue(rows);
    await page();
    expect(document.body.textContent).not.toContain("set by");
    expect(screen.queryByRole("button", { name: /remove token/i })).toBeNull();
  });

  it("remove token", async () => {
    await page();
    expect(screen.queryByRole("button", { name: "Remove token for cursor" })).toBeNull();
    await click(screen.getByRole("button", { name: "Remove token for claude" }));
    const dialog = () => screen.getByRole("dialog", { name: /remove claude token/i });
    await click(within(dialog()).getByRole("button", { name: "Cancel" }));
    expect(f.removeToken).not.toHaveBeenCalled();
    expect(f.tokens).toHaveBeenCalledTimes(1);
    await click(screen.getByRole("button", { name: "Remove token for claude" }));
    await click(within(dialog()).getByRole("button", { name: "Remove" }));
    expect(f.removeToken).toHaveBeenCalledExactlyOnceWith("claude");
    expect(f.tokens).toHaveBeenCalledTimes(2);
  });

  it("remove opens while a save is still running", async () => {
    f.saveToken.mockReturnValue(new Promise(() => {}));
    await page();
    await click(screen.getByRole("button", { name: "Replace token for claude" }));
    await click(screen.getByRole("button", { name: "Test and save claude" }));
    await click(screen.getByRole("button", { name: "Remove token for claude" }));
    expect(screen.queryByRole("dialog", { name: /remove claude token/i })).not.toBeNull();
  });

  it("remove token shows an error", async () => {
    f.removeToken.mockResolvedValue({ error: "no such token" });
    await page();
    await click(screen.getByRole("button", { name: "Remove token for claude" }));
    await click(within(screen.getByRole("dialog", { name: /remove claude token/i })).getByRole("button", { name: "Remove" }));
    expect(screen.getByText("no such token")).toBeTruthy();
  });

  it("connect agent", async () => {
    await page();
    expect(screen.getByText("superlite-cli connect claude")).toBeTruthy();
    await pick("codex");
    expect(a.connect).toHaveBeenLastCalledWith("codex");
    expect(screen.getByText("superlite-cli connect codex")).toBeTruthy();
  });

  it("a slow earlier answer never replaces a later pick", async () => {
    await page();
    let late: (v: { command: string }) => void = () => {};
    a.connect.mockReturnValueOnce(new Promise((res) => (late = res)));
    await pick("codex");
    expect(screen.queryByText("superlite-cli connect claude")).toBeNull();
    await pick("gemini");
    await act(async () => late(cmd("codex")));
    expect(screen.getByText("superlite-cli connect gemini")).toBeTruthy();
    expect(screen.queryByText("superlite-cli connect codex")).toBeNull();
  });

  it("a refused connect shows its error and no command", async () => {
    await page();
    a.connect.mockResolvedValueOnce({ error: "unknown agent" });
    await pick("codex");
    expect(screen.getByText("unknown agent")).toBeTruthy();
    expect(screen.queryByText(/superlite-cli connect/)).toBeNull();
  });

  it("the table scrolls sideways", async () => {
    await page();
    expect(screen.getByRole("table").closest('[class*="wide"]')).toBeTruthy();
  });

  it("both token buttons stay whole: the cell wraps", async () => {
    await page();
    const row = screen.getByRole("button", { name: "Remove token for claude" }).parentElement!;
    const ref = render(<HStack gap={3} align="center" wrap="wrap">x</HStack>).container.firstElementChild!;
    expect(row.className).toBe(ref.className);
  });

  it("the connect section says loading, empty or failed", async () => {
    let answer: (v: unknown[]) => void = () => {};
    a.agents.mockReturnValueOnce(new Promise((res) => (answer = res)));
    await page();
    expect(screen.getByText("Loading…")).toBeTruthy();
    await act(async () => answer([]));
    expect(screen.getByText("No agents to connect yet")).toBeTruthy();
    expect(screen.queryByText("Loading…")).toBeNull();
    cleanup();
    a.agents.mockRejectedValueOnce(new Error("offline"));
    await page();
    expect(screen.getByText("Could not load the agents")).toBeTruthy();
    expect(screen.queryByText("Loading…")).toBeNull();
    cleanup();
    let command: (v: { command: string }) => void = () => {};
    a.connect.mockReturnValueOnce(new Promise((res) => (command = res)));
    await page();
    expect(screen.getByText("Loading…")).toBeTruthy();
    await act(async () => command(cmd("claude")));
    expect(screen.queryByText("Loading…")).toBeNull();
  });
});
