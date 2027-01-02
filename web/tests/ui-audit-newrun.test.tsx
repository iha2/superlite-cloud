import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { HStack } from "@astryxdesign/core/HStack";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname: () => "/runs" }));
vi.mock("@/lib/api", () => ({
  api: { me: vi.fn(async () => ({ handle: "chris", email: "c@example.com", role: "admin", workspace: "demo" })) },
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/lib/apiRuns", () => ({ runsApi: { create: vi.fn(), check: vi.fn() } }));
vi.mock("@/lib/apiWorkspace", () => ({ wsApi: { repos: vi.fn() } }));
vi.mock("@/lib/apiFactory", () => ({ factoryApi: { tokens: vi.fn() } }));

import { runsApi } from "@/lib/apiRuns";
import { wsApi } from "@/lib/apiWorkspace";
import { factoryApi } from "@/lib/apiFactory";
import NewRun from "@/app/runs/new/page";

const m = (f: unknown) => f as ReturnType<typeof vi.fn>;
const wrap = () => render(<Theme theme={themes.neutral}><NewRun /></Theme>);
const pick = async (name: RegExp) => {
  fireEvent.click(await screen.findByRole("combobox", { name: "Agent" }));
  fireEvent.click(await screen.findByRole("option", { name }));
};
const start = async () => {
  const b = screen.getByRole("button", { name: "Start run" }) as HTMLButtonElement;
  await waitFor(() => expect(b.disabled || b.getAttribute("aria-disabled") === "true").toBe(false));
  fireEvent.click(b);
};
const token = (agent: string, installed: boolean, hint = "") => ({ agent, installed, hint });

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/");
  m(wsApi.repos).mockResolvedValue([{ url: "https://github.com/acme/web", name: "acme/web", default_branch: "main" }]);
  m(runsApi.check).mockResolvedValue({ base: "main", problems: [] });
  m(runsApi.create).mockResolvedValue({ ref: "t_1" });
  m(factoryApi.tokens).mockResolvedValue([]);
});

describe("new run", () => {
  it("four agents", async () => {
    wrap();
    fireEvent.click(await screen.findByRole("combobox", { name: "Agent" }));
    const options = await screen.findAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["claude", "codex", "gemini", "cursor"]);
    expect(screen.getByRole("radio", { name: /Human/ })).toBeTruthy();
    for (const agent of ["codex", "gemini", "cursor"]) {
      cleanup();
      vi.mocked(runsApi.create).mockClear();
      wrap();
      await pick(new RegExp(agent));
      expect(screen.queryByRole("radio", { name: /Human/ })).toBeNull();
      fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Go" } });
      await start();
      await waitFor(() => expect(runsApi.create).toHaveBeenCalledWith(
        expect.objectContaining({ agent, orchestrator: "ai" })));
    }
  });

  it("not ready agents", async () => {
    m(factoryApi.tokens).mockResolvedValue([token("claude", true), token("gemini", false)]);
    wrap();
    await waitFor(() => expect(factoryApi.tokens).toHaveBeenCalled());
    await pick(/gemini \(not installed\)/);
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Go" } });
    await start();
    await waitFor(() => expect(runsApi.create).toHaveBeenCalledWith(expect.objectContaining({ agent: "gemini" })));
  });

  it("does not call agents missing while the worker inventory is unknown", async () => {
    m(factoryApi.tokens).mockResolvedValue([token("gemini", false, "worker inventory unavailable")]);
    wrap();
    await waitFor(() => expect(factoryApi.tokens).toHaveBeenCalled());
    fireEvent.click(await screen.findByRole("combobox", { name: "Agent" }));
    expect(await screen.findByRole("option", { name: "gemini" })).toBeTruthy();
  });

  it("explained", async () => {
    wrap();
    expect(await screen.findByText("You approve the plan before it builds")).toBeTruthy();
    expect(screen.getByText("Plans and builds on its own")).toBeTruthy();
  });

  it("cancel", async () => {
    wrap();
    expect((await screen.findByRole("link", { name: "Cancel" })).getAttribute("href")).toBe("/runs");
  });

  it("the branch, agent and name row wraps on a phone", async () => {
    wrap();
    let row: HTMLElement = await screen.findByRole("combobox", { name: "Agent" });
    while (!row.contains(screen.getByLabelText("Base branch")) || !row.contains(screen.getByLabelText(/^Name/))) {
      row = row.parentElement!;
    }
    const ref = render(<HStack gap={3} align="end" wrap="wrap">x</HStack>).container.firstElementChild!;
    expect(row.className).toBe(ref.className);
  });
});
