import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, cleanup, fireEvent, waitFor, within, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { HStack } from "@astryxdesign/core/HStack";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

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

describe("one range at a time", () => {
  it("totals and medians change together", async () => {
    let late: (v: unknown) => void = () => {};
    show();
    await screen.findByText("12 min");
    w.stats.mockImplementationOnce(() => new Promise((r) => (late = r)));
    an.query.mockImplementation(async (p: { group_by: string }) => ({
      groups: p.group_by === "agent" ? [{ ...grp("claude"), runs: 77 }] : [],
    }));
    fireEvent.click(screen.getByRole("combobox", { name: "Range" }));
    fireEvent.click(await screen.findByRole("option", { name: "Last 7 days" }));
    await waitFor(() => expect(w.stats).toHaveBeenCalledWith("7d"));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryAllByText("77")).toHaveLength(0);
    expect(screen.getByText("12 min")).toBeTruthy();
    late({ ...stats, median_min: 3 });
    expect(await screen.findByText("3 min")).toBeTruthy();
    expect(screen.getAllByText("77").length).toBeGreaterThan(0);
  });

  it("people and the grouped table wait for their range too", async () => {
    let late: (v: unknown) => void = () => {};
    const groups = (p: { group_by: string }, n: number) => [{ ...grp(`${p.group_by}-${n}`), runs: n }];
    an.query.mockImplementation(async (p: { group_by: string }) => ({ groups: groups(p, 30) }));
    show();
    await screen.findByText("person-30");
    await screen.findByText("repo-30");
    an.query.mockImplementation((p: { group_by: string }) =>
      p.group_by === "agent" ? new Promise((r) => (late = r)) : Promise.resolve({ groups: groups(p, 7) }));
    fireEvent.click(screen.getByRole("combobox", { name: "Range" }));
    fireEvent.click(await screen.findByRole("option", { name: "Last 7 days" }));
    await waitFor(() => expect(w.stats).toHaveBeenCalledWith("7d"));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByText("person-7")).toBeNull();
    expect(screen.queryByText("repo-7")).toBeNull();
    expect(screen.queryByText("Download CSV")).toBeNull(); // it would already be of the new range
    late({ groups: groups({ group_by: "agent" }, 7) });
    for (const t of ["agent-7", "person-7", "repo-7"]) expect(await screen.findByText(t)).toBeTruthy();
    expect(screen.queryByText("person-30")).toBeNull();
    expect(screen.getByText("Download CSV")).toBeTruthy();
  });

  it.each(["agent", "person"])("a failed %s query is an error, not zero runs", async (by) => {
    an.query.mockImplementation(async (p: { group_by: string }) =>
      p.group_by === by ? { groups: [], failed: true } : { groups: [grp("claude")] });
    show();
    expect(await screen.findByText("Insights could not be loaded")).toBeTruthy();
    expect(screen.queryByText("Total minutes")).toBeNull();
  });

  it("a failed grouped query does not read as no runs", async () => {
    an.query.mockImplementation(async (p: { group_by: string }) =>
      p.group_by === "repo" ? { groups: [], failed: true } : { groups: [grp("claude")] });
    show();
    expect(await screen.findByText("Not loaded")).toBeTruthy();
    expect(screen.queryByText("No runs in this range")).toBeNull();
  });

  it("a failed stats call is an error, not an empty range", async () => {
    w.stats.mockResolvedValue(null);
    show();
    expect(await screen.findByText("Medians and tiers could not be loaded")).toBeTruthy();
    expect(screen.queryByText("No tiered tasks in this range")).toBeNull();
    expect(screen.getByText("claude")).toBeTruthy();
  });
});
