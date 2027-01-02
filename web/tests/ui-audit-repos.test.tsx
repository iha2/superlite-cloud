import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup, within, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { HStack } from "@astryxdesign/core/HStack";
import { themes } from "../astryx-themes";
import type { Repo, RunSummary } from "@/lib/types";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

// jsdom has no dialog methods.
HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) { this.setAttribute("open", ""); };
HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) { this.removeAttribute("open"); };

const push = vi.fn();
let params: { name: string[] } = { name: ["acme", "web"] };
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: push }),
  useParams: () => params,
  usePathname: () => "/repos",
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
const me = vi.fn();
vi.mock("@/lib/api", () => ({ api: { me: () => me() } }));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
let data: RunSummary[] = [];
let loaded = false;
vi.mock("@/lib/sse", () => ({ useRuns: () => ({ runs: data, loaded, live: true, refresh: () => {} }) }));
vi.mock("@/lib/apiWorkspace", () => ({
  wsApi: {
    repos: vi.fn(), checkRepo: vi.fn(), addRepo: vi.fn(), recheckRepo: vi.fn(), removeRepo: vi.fn(),
    setStartBranch: vi.fn(), repoBranches: vi.fn(), repoPush: vi.fn(),
  },
}));

import { wsApi } from "@/lib/apiWorkspace";
import Repos from "@/app/repos/page";
import RepoDetail from "@/app/repos/[...name]/page";

const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const ui = (n: React.ReactElement) => <Theme theme={themes.neutral}>{n}</Theme>;
const wrap = (n: React.ReactElement) => render(ui(n));
const admin = { handle: "chris", email: "c@x.io", role: "admin", workspace: "demo" };
const member = { ...admin, handle: "pat", role: "member" };
const URL_WEB = "https://github.com/acme/web";
const repo = (o: Partial<Repo> = {}): Repo => ({
  url: URL_WEB, name: "acme/web", default_branch: "main", live_runs: 7, last_run: null,
  read: true, push: true, error: null, source: "added", ...o,
});
const run = (o: Partial<RunSummary>): RunSummary => ({
  id: "r1", name: "a", ref: "chris/a", owner_handle: "chris", started_by: "chris", repo: URL_WEB, agent: "claude",
  status: "running", step: "", doing: "", created: "2026-12-11T10:00:00Z", updated: "2026-12-11T10:00:00Z",
  access: "owner", shared_with_me: false, ...o,
});
const NO_PUSH = "Runs cannot push here. Connect a git host in Settings.";
const dialogButton = (name: string) => within(screen.getByRole("dialog")).getByRole("button", { name });

beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/");
  params = { name: ["acme", "web"] };
  me.mockResolvedValue(admin);
  w.repos.mockResolvedValue([repo()]);
  w.repoBranches.mockResolvedValue([]);
  w.repoPush.mockResolvedValue(null);
  w.recheckRepo.mockResolvedValue({});
  w.removeRepo.mockResolvedValue({});
  data = [];
  loaded = false;
  window.history.replaceState(null, "", "/");
});
afterEach(cleanup);

describe("G17 recheck only for admins", () => {
  it.each([["list", Repos], ["repo", RepoDetail]] as const)("recheck only for admins: %s page", async (_, Page) => {
    me.mockResolvedValue(member);
    wrap(<Page />);
    await screen.findByText("read ok");
    expect(screen.queryByRole("button", { name: "Recheck" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
    cleanup();
    me.mockResolvedValue(admin);
    w.repos.mockResolvedValue([repo({ source: "history" })]);
    wrap(<Page />);
    await screen.findByText("read ok");
    expect(screen.queryByRole("button", { name: "Recheck" })).toBeNull();
    cleanup();
    w.repos.mockResolvedValue([repo()]);
    wrap(<Page />);
    fireEvent.click(await screen.findByRole("button", { name: "Recheck" }));
    await waitFor(() => expect(w.recheckRepo).toHaveBeenCalledWith(URL_WEB));
    await waitFor(() => expect(w.repos.mock.calls.length).toBeGreaterThan(3));
  });
});

describe("G18 remove confirms", () => {
  it.each([["list", Repos], ["repo", RepoDetail]] as const)("remove confirms: %s page", async (kind, Page) => {
    wrap(<Page />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    expect(w.removeRepo).not.toHaveBeenCalled();
    fireEvent.click(dialogButton("Cancel"));
    expect(w.removeRepo).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    fireEvent.click(dialogButton("Remove"));
    await waitFor(() => expect(w.removeRepo).toHaveBeenCalledWith(URL_WEB));
    if (kind === "repo") await waitFor(() => expect(push).toHaveBeenCalledWith("/repos"));
    else expect(push).not.toHaveBeenCalled();
  });

  it("stays on the repo page and shows why a remove failed", async () => {
    w.removeRepo.mockResolvedValue({ error: "repo has live runs" });
    wrap(<RepoDetail />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    fireEvent.click(dialogButton("Remove"));
    expect(await screen.findByText("repo has live runs")).toBeTruthy();
    expect(push).not.toHaveBeenCalled();
  });

  it("never shows a credential from the url", async () => {
    w.repos.mockResolvedValue([repo({ url: "https://bot:tok3n@github.com/acme/web" })]);
    wrap(<Repos />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    expect(screen.getByRole("dialog").textContent).toContain("github.com/acme/web");
    expect(screen.getByRole("dialog").textContent).not.toContain("tok3n");
  });
});

describe("G19 live counts", () => {
  it("live counts follow the team runs without a reload, matched by repo", async () => {
    loaded = true;
    data = [
      run({}),
      run({ id: "r2", repo: "git@github.com:acme/web.git", status: "waiting" }),
      run({ id: "r3", repo: "acme/web", status: "queued" }),
      run({ id: "r4", status: "done" }),
      run({ id: "r5", repo: "https://github.com/acme/other" }),
    ];
    const view = wrap(<Repos />);
    const cell = () => screen.getByRole("link", { name: "acme/web" }).closest("tr")!.querySelectorAll("td")[2];
    await screen.findByRole("link", { name: "acme/web" });
    expect(cell().textContent).toBe("3");
    data = data.map((r) => ({ ...r, status: "done" as const }));
    view.rerender(ui(<Repos />));
    expect(cell().textContent).toBe("0");
    expect(w.repos).toHaveBeenCalledTimes(1);
  });

  it("keeps the server's count until the runs arrive", async () => {
    wrap(<Repos />);
    await screen.findByRole("link", { name: "acme/web" });
    expect(screen.getByText("7")).toBeTruthy();
  });

  it("an empty list of runs that did arrive counts as none", async () => {
    loaded = true;
    wrap(<Repos />);
    await screen.findByRole("link", { name: "acme/web" });
    expect(screen.queryByText("7")).toBeNull();
  });
});

describe("G20 push missing", () => {
  it.each([["list", Repos], ["repo", RepoDetail]] as const)("push missing: %s page", async (_, Page) => {
    w.repos.mockResolvedValue([repo({ push: false })]);
    wrap(<Page />);
    expect(await screen.findByText(NO_PUSH, { exact: false })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open Settings" }).getAttribute("href")).toBe("/settings");
    cleanup();
    w.repos.mockResolvedValue([repo({ push: null })]);
    wrap(<Page />);
    await screen.findByText("push unknown");
    expect(screen.queryByText(NO_PUSH, { exact: false })).toBeNull();
  });
});

describe("G21 repo page", () => {
  it("repo page has a back link, access badges and pushed branches", async () => {
    w.repoBranches.mockResolvedValue([
      { branch: "superlite/a", run_id: "t_1", run: "a", at: "2026-12-28T00:00:00+00:00" },
      { branch: "superlite/b#2", run_id: "t/2?x", run: "b", at: "2026-12-27T00:00:00+00:00" },
    ]);
    wrap(<RepoDetail />);
    const a = await screen.findByRole("link", { name: "superlite/a" });
    expect(a.getAttribute("href")).toBe("/runs/t_1");
    expect(screen.getByRole("link", { name: "superlite/b#2" }).getAttribute("href")).toBe("/runs/t%2F2%3Fx");
    expect(screen.getByRole("heading", { name: "Pushed branches" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "‹ Repos" }).getAttribute("href")).toBe("/repos");
    expect(screen.getByText("read ok")).toBeTruthy();
    expect(screen.getByText("push ok")).toBeTruthy();
    expect(w.repoBranches).toHaveBeenCalledWith(URL_WEB);
  });

  it("says when there are no pushed branches", async () => {
    wrap(<RepoDetail />);
    expect(await screen.findByText("No pushed branches yet")).toBeTruthy();
  });
});

describe("G38 wide wrapper", () => {
  it.each([["list", Repos], ["repo", RepoDetail]] as const)("wraps the tables: %s page", async (kind, Page) => {
    wrap(<Page />);
    await screen.findByText("read ok");
    if (kind === "repo") await screen.findByText("No pushed branches yet");
    const tables = screen.getAllByRole("table");
    const wide = tables.filter((t) => t.closest('[class*="wide"]'));
    expect(wide.length).toBeGreaterThan(0);
    if (kind === "list") expect(wide.length).toBe(tables.length);
  });
});

describe("wsApi.repoBranches", () => {
  it("encodes the url in the query", async () => {
    const f = vi.fn(async () => new Response("[]", { status: 200 }));
    vi.stubGlobal("fetch", f);
    const real = await vi.importActual<typeof import("@/lib/apiWorkspace")>("@/lib/apiWorkspace");
    await real.wsApi.repoBranches("https://github.com/acme/web?a=1&b#c");
    expect(f.mock.calls[0]).toEqual(expect.arrayContaining(["/web/api/repo-branches?url=https%3A%2F%2Fgithub.com%2Facme%2Fweb%3Fa%3D1%26b%23c"]));
    vi.unstubAllGlobals();
  });
});

describe("F-T9-1 check without push", () => {
  it("says why runs cannot push", async () => {
    w.checkRepo.mockResolvedValue({ read: true, push: false, default_branch: "main", error: null });
    w.repos.mockResolvedValue([]);
    wrap(<Repos />);
    fireEvent.change(await screen.findByLabelText("Repo URL"), { target: { value: URL_WEB } });
    fireEvent.click(screen.getByRole("button", { name: "Check access" }));
    expect(await screen.findByText(NO_PUSH)).toBeTruthy();
  });
});

describe("F-T14-1 add form on a phone", () => {
  it("wraps the add row", async () => {
    wrap(<Repos />);
    const row = (await screen.findByRole("button", { name: "Check access" })).closest(".astryx-stack")!;
    const plain = render(ui(<HStack>x</HStack>)).container.querySelector(".astryx-stack")!;
    const wrapping = render(ui(<HStack wrap="wrap">x</HStack>)).container.querySelector(".astryx-stack")!;
    const only = [...wrapping.classList].filter((c) => !plain.classList.contains(c));
    expect(only.length).toBeGreaterThan(0);
    for (const c of only) expect(row.classList.contains(c)).toBe(true);
  });
});

describe("pushed branches that cannot be read", () => {
  it.each([["a refusal", async () => new Response("{}", { status: 500 })], ["no network", async () => { throw new TypeError("x"); }]])(
    "the client rejects on %s",
    async (_what, answer) => {
      vi.stubGlobal("fetch", vi.fn(answer));
      const real = await vi.importActual<typeof import("@/lib/apiWorkspace")>("@/lib/apiWorkspace");
      await expect(real.wsApi.repoBranches(URL_WEB)).rejects.toThrow();
      vi.unstubAllGlobals();
    },
  );

  it("the page never calls that no branches", async () => {
    w.repoBranches.mockRejectedValue(new Error("x"));
    wrap(<RepoDetail />);
    await screen.findByText("read ok");
    await waitFor(() => expect(w.repoBranches).toHaveBeenCalled());
    expect(screen.queryByText("No pushed branches yet")).toBeNull();
  });
});

describe("G20 your own push access", () => {
  beforeEach(() => w.repos.mockResolvedValue([repo({ push: null })]));

  it("the repo page asks for it", async () => {
    w.repoPush.mockResolvedValue(false);
    wrap(<RepoDetail />);
    expect(await screen.findByText(NO_PUSH, { exact: false })).toBeTruthy();
    expect(w.repoPush).toHaveBeenCalledWith(URL_WEB);
    expect(screen.getByText("push no")).toBeTruthy();
  });

  it.each([["list", Repos], ["repo", RepoDetail]] as const)("a recheck tells it: %s page", async (_, Page) => {
    w.recheckRepo.mockResolvedValue({ push: false });
    wrap(<Page />);
    await screen.findByText("push unknown");
    fireEvent.click(screen.getByRole("button", { name: "Recheck" }));
    expect(await screen.findByText(NO_PUSH, { exact: false })).toBeTruthy();
  });

  it("what the check said stays with the added repo", async () => {
    w.repos.mockResolvedValueOnce([]);
    w.checkRepo.mockResolvedValue({ read: true, push: false, default_branch: "main", error: null });
    w.addRepo.mockResolvedValue({ repo: repo({ push: null }) });
    wrap(<Repos />);
    fireEvent.change(await screen.findByLabelText("Repo URL"), { target: { value: URL_WEB } });
    fireEvent.click(screen.getByRole("button", { name: "Check access" }));
    await screen.findByText(NO_PUSH);
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("push no")).toBeTruthy();
  });

  it("the list shows it beside a failed read", async () => {
    w.repos.mockResolvedValue([repo({ push: null, error: "cannot read" })]);
    w.recheckRepo.mockResolvedValue({ push: false });
    wrap(<Repos />);
    await screen.findByText("cannot read");
    fireEvent.click(screen.getByRole("button", { name: "Recheck" }));
    expect(await screen.findByText(NO_PUSH, { exact: false })).toBeTruthy();
    expect(screen.getByText("cannot read")).toBeTruthy();
  });

  it("an older answer does not overwrite the recheck's, and a typed branch stays", async () => {
    let old: (v: unknown) => void = () => {};
    w.repoPush.mockImplementationOnce(() => new Promise((r) => (old = r)));
    w.recheckRepo.mockResolvedValue({ push: true });
    wrap(<RepoDetail />);
    fireEvent.change(await screen.findByLabelText("Starting branch"), { target: { value: "develop" } });
    fireEvent.click(screen.getByRole("button", { name: "Recheck" }));
    await screen.findByText("push ok");
    await waitFor(() => expect(w.repos).toHaveBeenCalledTimes(2));
    old(false);
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByText("push ok")).toBeTruthy();
    expect((screen.getByLabelText("Starting branch") as HTMLInputElement).value).toBe("develop");
  });

  it("an address with another URL never offers the repo of the same name", async () => {
    window.history.replaceState(null, "", "/repos/acme/web?url=" + encodeURIComponent("https://gitlab.example.com/acme/web"));
    wrap(<RepoDetail />);
    await screen.findByRole("heading", { name: "acme/web" });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole("button", { name: "Recheck" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
    expect(screen.queryByRole("link", { name: "New run here" })).toBeNull();
  });

  it("another URL under the same name drops the last repo's actions at once", async () => {
    const gitlab = "https://gitlab.example.com/acme/web";
    const at = (u: string) => window.history.replaceState(null, "", "/repos/acme/web?url=" + encodeURIComponent(u));
    let late: (v: unknown) => void = () => {};
    w.repos.mockResolvedValueOnce([repo()]);
    at(URL_WEB);
    const view = wrap(<RepoDetail />);
    await screen.findByRole("button", { name: "Recheck" });
    w.repos.mockImplementationOnce(() => new Promise((r) => (late = r)));
    at(gitlab);
    view.rerender(ui(<RepoDetail />));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Recheck" })).toBeNull());
    late([repo(), repo({ url: gitlab })]);
    fireEvent.click(await screen.findByRole("button", { name: "Recheck" }));
    await waitFor(() => expect(w.recheckRepo).toHaveBeenCalledWith(gitlab));
  });

  it.each([["newer", "release"], ["the old name again", "main2"]])("a branch typed during a save stays: %s", async (_, typed) => {
    let done: (v: unknown) => void = () => {};
    w.setStartBranch.mockImplementationOnce(() => new Promise((r) => (done = r)));
    w.repos.mockResolvedValueOnce([repo({ start_branch: "main2" })]).mockResolvedValue([repo({ start_branch: "develop" })]);
    wrap(<RepoDetail />);
    const box = (await screen.findByLabelText("Starting branch")) as HTMLInputElement;
    await waitFor(() => expect(box.value).toBe("main2"));
    fireEvent.change(box, { target: { value: "develop " } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(w.setStartBranch).toHaveBeenCalledWith(URL_WEB, "develop"));
    fireEvent.change(box, { target: { value: typed } });
    done({});
    await waitFor(() => expect(w.repos).toHaveBeenCalledTimes(2));
    await new Promise((r) => setTimeout(r, 20));
    expect(box.value).toBe(typed);
  });

  it("a push without a recorded time says unknown", async () => {
    w.repoBranches.mockResolvedValue([{ branch: "superlite/a", run_id: "t_1", run: "a", at: null }]);
    wrap(<RepoDetail />);
    const row = (await screen.findByRole("link", { name: "superlite/a" })).closest("tr")!;
    expect(within(row).getByText("unknown")).toBeTruthy();
  });
});
