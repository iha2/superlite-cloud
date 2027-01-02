import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, cleanup, within } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { HStack } from "@astryxdesign/core/HStack";

vi.mock("@/lib/api", () => ({ api: { me: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/insights",
}));
vi.mock("@/lib/apiWorkspace", () => ({ wsApi: { stats: vi.fn(), lessons: vi.fn() } }));
vi.mock("@/lib/apiAnalytics", () => ({ analyticsApi: { query: vi.fn(), csvUrl: vi.fn(), curl: vi.fn() } }));

import { api } from "@/lib/api";
import { analyticsApi } from "@/lib/apiAnalytics";
import { wsApi } from "@/lib/apiWorkspace";
import { ThemeModeProvider } from "@/components/ThemeMode";
import Insights from "@/app/insights/page";

const me = (api as unknown as { me: ReturnType<typeof vi.fn> }).me;
const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const an = analyticsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const grp = (key: string) => ({
  key, runs: 3, done: 2, failed: 1, cancelled: 0, done_rate: 0.5, total_min: 40, human_wait_min: 0,
  cost_usd: null, tokens_in: 0, tokens_out: 0, pushed: 0,
});
const stats = {
  runs: 6, done: 4, failed: 2, cancelled: 0, median_min: 12, cost_usd: 0,
  by_agent: [{ agent: "claude", runs: 3, done: 2, median_min: 7.25, cost_usd: 0 }],
  by_tier: [{ tier: "haiku", tasks: 8, first_pass: 0.91, avg_min: 2 }],
};

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  me.mockResolvedValue({ handle: "chris", role: "admin", workspace: "demo", workspace_id: "w_demo" });
  w.stats.mockResolvedValue(stats);
  w.lessons.mockResolvedValue([]);
  an.query.mockImplementation(async (p: { group_by: string }) => ({
    groups: p.group_by === "agent" ? [grp("claude"), grp("codex")] : [],
  }));
  an.csvUrl.mockReturnValue("/x.csv");
  an.curl.mockReturnValue("curl x");
});

const show = () =>
  render(
    <Theme theme={themes.neutral}>
      <ThemeModeProvider>
        <Insights />
      </ThemeModeProvider>
    </Theme>,
  );
const row = (name: string) => screen.getByRole("row", { name: new RegExp(`^${name}`) });

describe("insights audit", () => {
  it("median shown", async () => {
    show();
    const label = await screen.findByText("Median", { selector: ":not(th):not(th *)" });
    expect(await within(label.parentElement!).findByText("12 min")).toBeTruthy();
    expect(within(row("claude")).getByText("7.3 min")).toBeTruthy();
    expect(within(row("codex")).getByText("-")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Median" })).toBeTruthy();
  });

  it("tier numbers", async () => {
    show();
    await screen.findByText("haiku");
    expect(within(row("haiku")).getByText("2.0")).toBeTruthy();
    expect(within(row("haiku")).getByText("91%")).toBeTruthy();
    expect(screen.getByText("First pass: finished by the first agent that took the task.")).toBeTruthy();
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

describe("F-T14-3 summary row on a phone", () => {
  it("wraps", async () => {
    show();
    const label = await screen.findByText("Median", { selector: ":not(th):not(th *)" });
    expectWraps(label.parentElement!.parentElement!);
  });
});

describe("insights edges", () => {
  it("a failed stats answer leaves the page standing", async () => {
    const real = await vi.importActual<typeof import("@/lib/apiWorkspace")>("@/lib/apiWorkspace");
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ detail: "boom" }, { status: 500 })));
    w.stats.mockImplementation((r: "30d") => real.wsApi.stats(r));
    show();
    expect(await screen.findByRole("row", { name: /^claude/ })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Insights" })).toBeTruthy();
    vi.unstubAllGlobals();
  });

  it("every table scrolls sideways on a phone", async () => {
    show();
    await screen.findByText("haiku");
    const tables = screen.getAllByRole("table");
    expect(tables.length).toBeGreaterThan(2);
    for (const t of tables) expect(t.closest('[class*="wide"]')).toBeTruthy();
  });
});
