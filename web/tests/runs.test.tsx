import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunSummary } from "@/lib/types";

const mk = (o: Partial<RunSummary>): RunSummary => ({
  id: "r1", name: "docs_site", ref: "pat/docs_site", owner_handle: "pat", started_by: "pat", repo: "acme/web",
  agent: "claude", status: "waiting", step: "T2", doing: "waiting for plan approval",
  created: "2026-12-11T10:00:00Z", updated: new Date().toISOString(), access: "owner", shared_with_me: false, ...o,
});
let data: RunSummary[] = [];
let live = true;
const useRuns = vi.fn((_scope: string) => ({ runs: data, live }));
vi.mock("@/lib/sse", () => ({ useRuns: (s: string) => useRuns(s) }));
vi.mock("@/lib/api", () => ({
  api: { me: vi.fn(async () => ({ handle: "pat", email: "pat@example.com", role: "member", workspace: "demo" })) },
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

import RunsPage from "@/app/runs/page";
import { RunsTable } from "@/components/RunsTable";

const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);

afterEach(cleanup);
beforeEach(() => {
  data = [mk({}), mk({ id: "r2", name: "login_fix", ref: "chris/login_fix", owner_handle: "chris", status: "running" })];
  live = true;
  useRuns.mockClear();
});

describe("runs dashboard", () => {
  it("tabs_scope", async () => {
    wrap(<RunsPage />);
    const mine = await screen.findByRole("button", { name: /Mine/ });
    fireEvent.click(mine);
    await waitFor(() => expect(screen.queryByText("login_fix")).toBeNull());
    expect(screen.getByText("docs_site")).toBeTruthy();
  });

  it("single_stream", async () => {
    wrap(<RunsPage />);
    await screen.findByRole("button", { name: /Mine/ });
    expect(useRuns.mock.calls.length).toBeGreaterThan(0);
    for (const c of useRuns.mock.calls) expect(c[0]).toBe("team");
  });

  it("status_badge_square", async () => {
    wrap(<RunsPage />);
    const badge = (await screen.findAllByTitle("waiting"))[0];
    expect(badge.className).toContain("square");
  });

  it("columns", async () => {
    wrap(<RunsPage />);
    for (const h of ["Run", "Started by", "Repo", "Status", "Doing", "Updated"]) {
      expect(await screen.findByRole("columnheader", { name: h })).toBeTruthy();
    }
    expect(screen.queryByRole("columnheader", { name: "Owner" })).toBeNull();
    expect(screen.getAllByText("waiting").length).toBeGreaterThan(0);
  });

  it("started_by_shows_owner_only_when_different", () => {
    wrap(
      <RunsTable
        runs={[
          mk({}),
          mk({ id: "r3", name: "moved", ref: "chris/moved", owner_handle: "chris", started_by: "pat" }),
        ]}
      />,
    );
    expect(screen.getAllByText("pat").length).toBe(2);
    expect(screen.getAllByText("→ chris").length).toBe(1);
    expect(screen.queryByText("→ pat")).toBeNull();
  });

  it("row_link", () => {
    wrap(<RunsTable runs={[mk({ id: "t_1", name: "old" }), mk({ id: "t_2", name: "new" })]} />);
    expect(screen.getByRole("link", { name: "old" }).getAttribute("href")).toBe("/runs/t_1");
    expect(screen.getByRole("link", { name: "new" }).getAttribute("href")).toBe("/runs/t_2");
  });

  it("live_dot", async () => {
    wrap(<RunsPage />);
    expect(await screen.findByText("live")).toBeTruthy();
  });

  it("status_cell_centered", () => {
    wrap(<RunsTable runs={[mk({ status: "done" })]} />);
    const cell = screen.getByText("done").closest('[class*="center"]');
    expect(cell).toBeTruthy();
  });

  it("empty_state_text", () => {
    wrap(<RunsTable runs={[]} />);
    expect(screen.getByText("No runs yet")).toBeTruthy();
  });

  it("escapes", () => {
    wrap(<RunsTable runs={[mk({ name: "<b>x</b>" })]} />);
    expect(screen.getByText("<b>x</b>")).toBeTruthy();
    expect(document.querySelector("b")).toBeNull();
  });
});
