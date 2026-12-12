import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { act, render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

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
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
const admin = { handle: "sam", email: "s@example.com", role: "admin" as const, workspace: "demo" };
const rows = [
  { agent: "claude", version: "2.4.1", installed: true, masked: "****x9Qa", set_by: "chris", tested_at: null, ready: true, hint: "claude setup-token" },
  { agent: "codex", version: "0.9.0", installed: true, masked: null, set_by: null, tested_at: null, ready: false, hint: "codex login" },
  { agent: "gemini", version: null, installed: false, masked: null, set_by: null, tested_at: null, ready: false, hint: "install gemini" },
];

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
  a.agents.mockResolvedValue([{ name: "claude", version: "2.4.1", ok: true }]);
  a.connect.mockResolvedValue({ command: "superlite-cli cloud login --url http://localhost:3100" });
  f.tokens.mockResolvedValue(rows);
  f.saveToken.mockResolvedValue({});
});

describe("setup page", () => {
  it("operator_sees_inputs", async () => {
    a.me.mockResolvedValue({ ...admin, handle: "chris", operator: true });
    render(wrap(<Setup />));
    expect(await screen.findByText("****x9Qa")).toBeTruthy();
    expect(screen.queryByLabelText(/replace claude token/i)).toBeNull();
    await clickReady("Replace token for claude");
    expect(await screen.findByLabelText(/replace claude token/i)).toBeTruthy();
    await clickReady("Add token for codex");
    expect(await screen.findByLabelText(/add codex token/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /token for gemini/i })).toBeNull();
    expect(screen.queryByLabelText(/gemini token/i)).toBeNull();
    expect(screen.getByText("✓ ready")).toBeTruthy();
    expect(screen.getByText("✗ no token")).toBeTruthy();
    expect(screen.getByText("✗ not installed")).toBeTruthy();
    expect(screen.getByText("claude setup-token")).toBeTruthy();
    expect(screen.getByText(/which wins|, which wins\./)).toBeTruthy();
    expect(await screen.findByText("superlite-cli cloud login --url http://localhost:3100")).toBeTruthy();
  });

  it("non_operator_admin_sees_none", async () => {
    a.me.mockResolvedValue(admin);
    render(wrap(<Setup />));
    await screen.findByText("✓ ready");
    expect(screen.queryByLabelText(/token/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /test and save/i })).toBeNull();
  });

  it("retries_pending_inventory_until_worker_report_is_available", async () => {
    vi.useFakeTimers();
    a.me.mockResolvedValue(admin);
    f.tokens
      .mockResolvedValueOnce(rows.map((row) => ({
        ...row,
        installed: false,
        ready: false,
        hint: "worker inventory unavailable",
      })))
      .mockResolvedValueOnce(rows);
    try {
      await act(async () => { render(wrap(<Setup />)); });
      expect(screen.getAllByText("Checking worker sandbox…")).toHaveLength(rows.length);
      expect(f.tokens).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(499); });
      expect(f.tokens).toHaveBeenCalledTimes(1);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(screen.getByText("✓ ready")).toBeTruthy();
      expect(f.tokens).toHaveBeenCalledTimes(2);
    } finally {
      cleanup();
      vi.useRealTimers();
    }
  });

  it("cancels inventory retries on unmount", async () => {
    vi.useFakeTimers();
    a.me.mockResolvedValue(admin);
    f.tokens.mockResolvedValue(rows.map((row) => ({ ...row, hint: "worker inventory unavailable" })));
    try {
      const { unmount } = render(wrap(<Setup />));
      await act(async () => {});
      expect(f.tokens).toHaveBeenCalledTimes(1);
      unmount();
      await act(async () => { await vi.advanceTimersByTimeAsync(70000); });
      expect(f.tokens).toHaveBeenCalledTimes(1);
    } finally {
      cleanup();
      vi.useRealTimers();
    }
  });

  it("ignores an older retry response after saving starts a new load", async () => {
    vi.useFakeTimers();
    a.me.mockResolvedValue({ ...admin, operator: true });
    let resolveOld!: (value: typeof rows) => void;
    const oldResponse = new Promise<typeof rows>((resolve) => { resolveOld = resolve; });
    f.tokens
      .mockResolvedValueOnce(rows.map((row) => ({ ...row, hint: "worker inventory unavailable" })))
      .mockReturnValueOnce(oldResponse)
      .mockResolvedValueOnce(rows);
    try {
      await act(async () => { render(wrap(<Setup />)); });
      await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      expect(f.tokens).toHaveBeenCalledTimes(2);
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Add token for codex" })); });
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Test and save codex" })); });
      expect(f.tokens).toHaveBeenCalledTimes(3);
      expect(screen.getByText("✓ ready")).toBeTruthy();
      await act(async () => { resolveOld(rows.map((row) => ({ ...row, ready: false, hint: "worker inventory unavailable" }))); });
      expect(screen.getByText("✓ ready")).toBeTruthy();
      await act(async () => { await vi.advanceTimersByTimeAsync(70000); });
      expect(f.tokens).toHaveBeenCalledTimes(3);
    } finally {
      cleanup();
      vi.useRealTimers();
    }
  });

  it("saving_clears_input", async () => {
    a.me.mockResolvedValue({ ...admin, handle: "chris", operator: true });
    render(wrap(<Setup />));
    await clickReady("Add token for codex");
    const input = (await screen.findByLabelText(/add codex token/i)) as HTMLInputElement;
    expect(input.type).toBe("password");
    fireEvent.change(input, { target: { value: "sk-1234" } });
    expect(input.value).toBe("sk-1234");
    await clickReady(/test and save codex/i);
    await waitFor(() => expect(f.saveToken).toHaveBeenCalledWith("codex", "sk-1234"));
    await waitFor(() => expect(screen.queryByLabelText(/add codex token/i)).toBeNull());
    f.saveToken.mockResolvedValue({ error: "token rejected: 401" });
    await clickReady("Add token for codex");
    fireEvent.change(await screen.findByLabelText(/add codex token/i), { target: { value: "bad1" } });
    await clickReady(/test and save codex/i);
    expect(await screen.findByText("token rejected: 401")).toBeTruthy();
    expect((screen.getByLabelText(/add codex token/i) as HTMLInputElement).value).toBe("");
  });
});
