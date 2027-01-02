// PR #10 round 1, group D: page behaviour (give navigation, repo runs, new-run URL, signed-out redirect).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, fireEvent, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail, RunSummary } from "@/lib/types";

const push = vi.fn();
let params: Record<string, string[]> = { ref: ["chris", "csv_export"] };
vi.mock("next/navigation", () => ({
  useParams: () => params,
  useRouter: () => ({ push: (...a: unknown[]) => push(...a), replace: (...a: unknown[]) => push(...a) }),
  usePathname: () => "/runs",
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/lib/api", () => ({
  api: { me: vi.fn(), run: vi.fn(), plans: vi.fn() },
}));
let data: RunSummary[] = [];
vi.mock("@/lib/sse", () => ({
  useRuns: () => ({ runs: data, live: true, refresh: vi.fn() }),
  useRunFeed: () => ({ events: [], open: true }),
}));
vi.mock("@/lib/apiRuns", () => ({ runsApi: { give: vi.fn(), create: vi.fn(), check: vi.fn(async () => ({ base: "trunk", problems: [] })), remove: vi.fn(), files: vi.fn(), diff: vi.fn() } }));
vi.mock("@/lib/apiWorkspace", () => ({ wsApi: { repos: vi.fn() } }));

import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";
import { wsApi } from "@/lib/apiWorkspace";
import RunPage from "@/app/runs/[...ref]/page";
import RunsPage from "@/app/runs/page";
import NewRun from "@/app/runs/new/page";
import Repos from "@/app/repos/page";
import RepoDetail from "@/app/repos/[...name]/page";

const m = <T,>(f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => T>>;
const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
const me = { handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo" };
const detail = (o: Partial<RunDetail>): RunDetail => ({
  id: "t_1", name: "csv_export", ref: "chris/csv_export", owner_handle: "chris", started_by: "chris",
  repo: "app", agent: "claude", status: "running", step: "T1", doing: "", created: "", updated: "",
  access: "owner", shared_with_me: false, shares: [], ...o,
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

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/");
  params = { ref: ["chris", "csv_export"] };
  data = [];
  m(api.me).mockResolvedValue(me);
  m(api.plans).mockResolvedValue([]);
  m(wsApi.repos).mockResolvedValue([]);
});

async function give(newRef: string | undefined) {
  polyfill();
  m(runsApi.give).mockResolvedValue(newRef ? { ref: newRef } : {});
  wrap(<RunPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Give…" }));
  fireEvent.change(await screen.findByLabelText("Give to"), { target: { value: "pat" } });
  fireEvent.click(screen.getByRole("button", { name: "Give run" }));
  await waitFor(() => expect(runsApi.give).toHaveBeenCalledWith("chris/csv_export", "pat"));
}

describe("after give (c4893987175)", () => {
  it("follows_the_task_id_when_still_visible", async () => {
    m(api.run).mockImplementation(async (ref) =>
      ref === "chris/csv_export" ? detail({}) : detail({ ref: "pat/csv_export", owner_handle: "pat", access: "view" }));
    await give("pat/csv_export");
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs/t_1"));
    expect(api.run).toHaveBeenCalledWith("t_1");
    expect(m(api.run).mock.calls.filter((c) => c[0] === "chris/csv_export")).toHaveLength(1); // old ref not reloaded
  });

  it("goes_to_the_dashboard_when_the_caller_lost_access", async () => {
    m(api.run).mockImplementation(async (ref) =>
      ref === "chris/csv_export" ? detail({}) : detail({ ref: "pat/csv_export", owner_handle: "pat", access: "none" }));
    await give("pat/csv_export");
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs"));
  });
});

describe("repo detail (c4893987019)", () => {
  it("shows URL runs before repos load, then filters by host", async () => {
    params = { name: ["acme.inc", "web"] };
    let resolveRepos!: (value: unknown) => void;
    m(wsApi.repos).mockReturnValue(new Promise((resolve) => { resolveRepos = resolve; }));
    const run = (id: string, repo: string): RunSummary => ({
      id, name: id, ref: `chris/${id}`, owner_handle: "chris", started_by: "chris",
      repo, agent: "claude", status: "running", step: "", doing: "",
      created: "2026-12-11T10:00:00Z", updated: new Date().toISOString(), access: "owner", shared_with_me: false,
    });
    data = [
      run("matching", "git@github.com:acme.inc/web.git"),
      run("legacy", "acme.inc/web"),
      run("other-host", "https://gitlab.com/acme.inc/web"),
    ];
    wrap(<RepoDetail />);
    expect(await screen.findByText("matching")).toBeTruthy();
    expect(screen.getByText("legacy")).toBeTruthy();
    expect(screen.getByText("other-host")).toBeTruthy();
    await act(async () => resolveRepos([
      { url: "https://github.com/acme.inc/web", name: "acme.inc/web", default_branch: "main" },
    ]));
    expect(screen.getByText("matching")).toBeTruthy();
    expect(screen.getByText("legacy")).toBeTruthy();
    expect(screen.queryByText("other-host")).toBeNull();
  });

  it("lists_runs_stored_with_the_git_url", async () => {
    params = { name: ["acme", "web"] };
    m(wsApi.repos).mockResolvedValue([
      { url: "https://github.com/acme/web", name: "acme/web", default_branch: "main", live_runs: 1, last_run: null, read: true, push: true, error: null },
    ]);
    const run = (o: Partial<RunSummary>): RunSummary => ({
      id: "r1", name: "term_run", ref: "chris/term_run", owner_handle: "chris", started_by: "chris",
      repo: "git@github.com:acme/web.git", agent: "claude", status: "running", step: "", doing: "",
      created: "2026-12-11T10:00:00Z", updated: new Date().toISOString(), access: "owner", shared_with_me: false, ...o,
    });
    data = [run({}), run({ id: "r2", name: "elsewhere", ref: "chris/elsewhere", repo: "https://github.com/acme/other" })];
    wrap(<RepoDetail />);
    expect(await screen.findByText("term_run")).toBeTruthy();
    expect(screen.queryByText("elsewhere")).toBeNull();
  });
});

describe("new run (c4893987056)", () => {
  it("submits_the_repo_url_not_its_name", async () => {
    m(wsApi.repos).mockResolvedValue([
      { url: "https://github.com/acme/web", name: "acme/web", default_branch: "trunk", live_runs: 0, last_run: null, read: true, push: true, error: null },
    ]);
    m(runsApi.create).mockResolvedValue({ ref: "chris/x" });
    wrap(<NewRun />);
    await waitFor(() => expect(wsApi.repos).toHaveBeenCalled());
    fireEvent.change(await screen.findByLabelText("Prompt"), { target: { value: "do it" } });
    await waitFor(() => expect((screen.getByRole("button", { name: "Start run" }) as HTMLButtonElement).disabled).toBe(false));
    await waitFor(() => expect(screen.getByRole("button", { name: "Start run" }).getAttribute("aria-disabled")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => expect(runsApi.create).toHaveBeenCalled());
    expect(m(runsApi.create).mock.calls[0][0]).toMatchObject({ repo: "https://github.com/acme/web", base: "trunk" });
  });
});

describe("expired session (c4893987369)", () => {
  it("every_page_sends_a_401_to_signin", async () => {
    m(api.me).mockResolvedValue(null);
    for (const [ui, path] of [
      [<RunsPage key="a" />, "/runs"],
      [<NewRun key="b" />, "/runs/new"],
      [<Repos key="c" />, "/repos"],
      [<RunPage key="d" />, "/runs/chris/csv_export"],
    ] as const) {
      push.mockClear();
      window.history.replaceState(null, "", path);
      const { unmount } = wrap(ui);
      await waitFor(() => expect(push).toHaveBeenCalledWith(`/signin?next=${path}`));
      unmount();
    }
  });
});
