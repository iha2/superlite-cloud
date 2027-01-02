import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup, within } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { Repo, RunSummary } from "@/lib/types";

// jsdom has no dialog methods.
HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) { this.setAttribute("open", ""); };
HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) { this.removeAttribute("open"); };

const push = vi.fn();
let params: { name: string[] } = { name: ["iha2", "superlite"] };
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
vi.mock("@/lib/sse", () => ({ useRuns: () => ({ runs: data, live: true }) }));
vi.mock("@/lib/apiRuns", () => ({ runsApi: { create: vi.fn(), check: vi.fn() } }));
vi.mock("@/lib/apiWorkspace", () => ({
  wsApi: {
    repos: vi.fn(),
    checkRepo: vi.fn(),
    addRepo: vi.fn(),
    recheckRepo: vi.fn(),
    removeRepo: vi.fn(),
    repoBranches: vi.fn(async () => []),
  },
}));

import { runsApi } from "@/lib/apiRuns";
import { wsApi } from "@/lib/apiWorkspace";
import NewRun from "@/app/runs/new/page";
import Repos from "@/app/repos/page";
import RepoDetail from "@/app/repos/[...name]/page";
import RunsPage from "@/app/runs/page";

const r = runsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
// Start stays off until the run check has answered.
const clickStart = async () => {
  const start = screen.getByRole("button", { name: "Start run" }) as HTMLButtonElement;
  await waitFor(() => expect(start.disabled || start.getAttribute("aria-disabled") === "true").toBe(false));
  fireEvent.click(start);
};
const addOff = () => {
  const b = screen.getByRole("button", { name: "Add" });
  return (b as HTMLButtonElement).disabled || b.getAttribute("aria-disabled") === "true";
};
const chris = { handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo" };
const pat = { handle: "pat", email: "pat@example.com", role: "member", workspace: "demo" };
const repo = (o: Partial<Repo>): Repo => ({
  url: "https://github.com/iha2/superlite", name: "iha2/superlite", default_branch: "main",
  live_runs: 1, last_run: "2026-12-11T10:42:00Z", read: true, push: true, error: null, ...o,
});
const run = (o: Partial<RunSummary>): RunSummary => ({
  id: "r1", name: "a", ref: "chris/a", owner_handle: "chris", started_by: "chris", repo: "iha2/superlite", agent: "claude",
  status: "running", step: "", doing: "", created: "2026-12-11T10:00:00Z", updated: new Date().toISOString(),
  access: "owner", shared_with_me: false, ...o,
});

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/");
  params = { name: ["iha2", "superlite"] };
  me.mockResolvedValue(chris);
  r.check.mockResolvedValue({ base: "main", problems: [] });
  w.repos.mockResolvedValue([repo({}), repo({ name: "acme/billing", url: "https://github.com/acme/billing", default_branch: "develop" })]);
  data = [];
});

describe("new run", () => {
  it("sends a typed branch when the selected repo has no known default", async () => {
    w.repos.mockResolvedValue([
      repo({}),
      repo({ name: "acme/legacy", default_branch: null, url: "https://github.com/acme/legacy" }),
    ]);
    r.create.mockResolvedValue({ ref: "t_123" });
    wrap(<NewRun />);
    const picker = await screen.findByRole("combobox", { name: /repo/i });
    await waitFor(() => expect((screen.getByLabelText(/base branch/i) as HTMLInputElement).value).toBe("main"));
    fireEvent.click(picker);
    fireEvent.click(await screen.findByRole("option", { name: "acme/legacy" }));
    const branch = screen.getByLabelText(/base branch/i) as HTMLInputElement;
    const start = screen.getByRole("button", { name: "Start run" }) as HTMLButtonElement;
    expect(branch.value).toBe("");
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Fix it" } });
    expect(start).toBeTruthy();
    fireEvent.change(branch, { target: { value: " develop " } });
    await clickStart();
    await waitFor(() => expect(r.create).toHaveBeenCalledWith(expect.objectContaining({
      repo: "https://github.com/acme/legacy", base: "develop",
    })));
  });

  it("codex forces AI orchestration and human is selectable again for claude", async () => {
    r.create.mockResolvedValue({ ref: "chris/task" });
    wrap(<NewRun />);
    fireEvent.click(await screen.findByRole("combobox", { name: "Agent" }));
    fireEvent.click(await screen.findByRole("option", { name: "codex" }));
    expect(screen.queryByRole("radio", { name: "Human" })).toBeNull();
    expect((screen.getByRole("radio", { name: "AI" }) as HTMLInputElement).checked).toBe(true);
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Fix it" } });
    await clickStart();
    await waitFor(() => expect(r.create).toHaveBeenCalledWith(expect.objectContaining({ agent: "codex", orchestrator: "ai" })));
    fireEvent.click(screen.getByRole("combobox", { name: "Agent" }));
    fireEvent.click(await screen.findByRole("option", { name: "claude" }));
    fireEvent.click(screen.getByRole("radio", { name: "Human" }));
    expect((screen.getByRole("radio", { name: "Human" }) as HTMLInputElement).checked).toBe(true);
  });

  it("new_run_repo_picker", async () => {
    wrap(<NewRun />);
    fireEvent.click(await screen.findByRole("combobox", { name: /repo/i }));
    expect(await screen.findByRole("option", { name: "iha2/superlite" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "acme/billing" })).toBeTruthy();
  });

  it("new_run_email_notice_links_settings", async () => {
    me.mockResolvedValue({ ...chris, email: "" });
    wrap(<NewRun />);
    expect(await screen.findByText(/Set your email first/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open Settings" }).getAttribute("href")).toBe("/settings");
    cleanup();
    me.mockResolvedValue(chris);
    wrap(<NewRun />);
    await screen.findByRole("combobox", { name: /repo/i });
    expect(screen.queryByText(/Set your email first/)).toBeNull();
  });

  it("new_run_submits", async () => {
    r.create.mockResolvedValue({ ref: "t_123" });
    wrap(<NewRun />);
    await screen.findByRole("combobox", { name: /repo/i });
    await waitFor(() => expect((screen.getByLabelText(/base branch/i) as HTMLInputElement).value).toBe("main"));
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Fix the login redirect" } });
    await clickStart();
    await waitFor(() =>
      expect(r.create).toHaveBeenCalledWith({
        repo: "https://github.com/iha2/superlite", base: "main", agent: "claude", orchestrator: "human", prompt: "Fix the login redirect",
      }),
    );
    expect(push).toHaveBeenCalledWith("/runs/t_123");
  });

  it("new_run_error_stays", async () => {
    r.create.mockResolvedValue({ error: "repo has no access" });
    wrap(<NewRun />);
    await waitFor(() => expect(w.repos).toHaveBeenCalled());
    await screen.findByLabelText(/prompt/i);
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "x" } });
    await clickStart();
    expect(await screen.findByText("repo has no access")).toBeTruthy();
    expect(push).not.toHaveBeenCalled();
  });

  it("prefills_repo_from_query", async () => {
    window.history.replaceState(null, "", "/runs/new?repo=acme%2Fbilling");
    wrap(<NewRun />);
    await waitFor(() => expect((screen.getByLabelText(/base branch/i) as HTMLInputElement).value).toBe("develop"));
  });

  it("keeps one owner/name on two hosts and https/git@ entries apart, by url", async () => {
    w.repos.mockResolvedValue([
      repo({ url: "https://github.com/acme/app", name: "acme/app", default_branch: "main" }),
      repo({ url: "git@github.com:acme/app", name: "acme/app", default_branch: "trunk" }),
      repo({ url: "https://gitlab.example.com/acme/app", name: "acme/app", default_branch: "dev" }),
    ]);
    r.create.mockResolvedValue({ ref: "t_9" });
    window.history.replaceState(null, "", "/runs/new?repo=" + encodeURIComponent("git@github.com:acme/app"));
    wrap(<NewRun />);
    await waitFor(() => expect((screen.getByLabelText(/base branch/i) as HTMLInputElement).value).toBe("trunk"));
    fireEvent.click(screen.getByRole("combobox", { name: /repo/i }));
    expect(await screen.findByRole("option", { name: "https://github.com/acme/app" })).toBeTruthy();
    fireEvent.click(screen.getByRole("option", { name: "https://gitlab.example.com/acme/app" }));
    await waitFor(() => expect((screen.getByLabelText(/base branch/i) as HTMLInputElement).value).toBe("dev"));
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Go" } });
    await clickStart();
    await waitFor(() => expect(r.create).toHaveBeenCalledWith(expect.objectContaining({
      repo: "https://gitlab.example.com/acme/app", base: "dev",
    })));
  });

  it("prompt_preview", async () => {
    wrap(<NewRun />);
    fireEvent.change(await screen.findByLabelText(/prompt/i), {
      target: { value: "**bold** <script>alert(1)</script> <b>raw</b>" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const strong = await waitFor(() => {
      const s = document.querySelector("strong");
      expect(s).toBeTruthy();
      return s!;
    });
    expect(strong.textContent).toBe("bold");
    expect(document.querySelector("script")).toBeNull();
    expect(document.querySelector("b")).toBeNull();
    expect(document.body.textContent).toContain("<script>alert(1)</script>");
  });
});

describe("plan realignment F-PLN-2", () => {
  it("new run picker lists history repos and accepts a typed unlisted URL", async () => {
    w.repos.mockResolvedValue([
      repo({ source: "added" }),
      repo({ name: "old/hist", url: "https://github.com/old/hist", default_branch: "trunk", source: "history" }),
    ]);
    r.create.mockResolvedValue({ ref: "t_7" });
    wrap(<NewRun />);
    fireEvent.click(await screen.findByRole("combobox", { name: /repo/i }));
    expect(await screen.findByRole("option", { name: "old/hist" })).toBeTruthy();
    fireEvent.click(screen.getByRole("option", { name: "old/hist" }));
    await waitFor(() => expect((screen.getByLabelText(/base branch/i) as HTMLInputElement).value).toBe("trunk"));
    fireEvent.change(screen.getByLabelText(/paste a git url/i), { target: { value: " https://example.com/x/unlisted.git " } });
    fireEvent.change(screen.getByLabelText(/base branch/i), { target: { value: "dev" } });
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Go" } });
    await clickStart();
    await waitFor(() => expect(r.create).toHaveBeenCalledWith(expect.objectContaining({
      repo: "https://example.com/x/unlisted.git", base: "dev",
    })));
  });

  it("new run warns that pasted secrets are visible to sharees", async () => {
    wrap(<NewRun />);
    expect(await screen.findByText("Secrets you paste here are visible to anyone the run is shared with.")).toBeTruthy();
    expect(screen.queryByText(/masked/i)).toBeNull();
  });

  it("repos marks history rows and offers Remove only on added rows, to admins", async () => {
    w.repos.mockResolvedValue([
      repo({ source: "added" }),
      repo({ name: "old/hist", url: "https://github.com/old/hist", source: "history" }),
    ]);
    wrap(<Repos />);
    await screen.findByText("old/hist");
    expect(screen.getAllByText("used by runs")).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "Remove" })).toHaveLength(1);
    cleanup();
    me.mockResolvedValue(pat);
    wrap(<Repos />);
    await screen.findByText("old/hist");
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
    expect(screen.getByLabelText(/repo url/i)).toBeTruthy();
  });

  it("shows an add-repo git error inline", async () => {
    me.mockResolvedValue(pat);
    w.checkRepo.mockResolvedValue({ read: true, push: null, default_branch: "main", error: null });
    w.addRepo.mockResolvedValue({ error: "fatal: repository not found" });
    wrap(<Repos />);
    await screen.findByText("acme/billing");
    fireEvent.change(screen.getByLabelText(/repo url/i), { target: { value: "https://github.com/acme/nope" } });
    fireEvent.click(screen.getByRole("button", { name: "Check access" }));
    await waitFor(() => expect(addOff()).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("fatal: repository not found")).toBeTruthy();
  });
});

describe("runs", () => {
  it("runs_new_button", async () => {
    me.mockResolvedValue(pat);
    wrap(<RunsPage />);
    const b = await screen.findByRole("link", { name: "New run" });
    expect(b.getAttribute("href")).toBe("/runs/new");
  });
});

describe("repos", () => {
  it("distinguishes unknown access from denied access", async () => {
    w.repos.mockResolvedValue([
      repo({ read: null, push: null }),
      repo({ name: "acme/denied", read: false, push: false }),
    ]);
    w.checkRepo.mockResolvedValue({ read: true, push: null, default_branch: null, error: null });
    wrap(<Repos />);
    expect(await screen.findByText("read unknown")).toBeTruthy();
    expect(screen.getByText("push unknown")).toBeTruthy();
    expect(screen.getByText("read no")).toBeTruthy();
    expect(screen.getByText("push no")).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/repo url/i), { target: { value: "https://github.com/acme/web" } });
    fireEvent.click(screen.getByRole("button", { name: "Check access" }));
    expect(await screen.findByText("read ok, push unknown")).toBeTruthy();
  });

  it("repos_table", async () => {
    wrap(<Repos />);
    await screen.findByText("acme/billing");
    for (const h of ["Repo", "Default", "Live runs", "Last run", "Access"]) {
      expect(screen.getByRole("columnheader", { name: h })).toBeTruthy();
    }
    expect(screen.getByRole("link", { name: "iha2/superlite" }).getAttribute("href")).toBe(
      "/repos/iha2/superlite?url=https%3A%2F%2Fgithub.com%2Fiha2%2Fsuperlite",
    );
  });

  it("add_repo_check_first", async () => {
    w.checkRepo.mockResolvedValueOnce({ read: false, push: false, default_branch: null, error: "needs auth" });
    w.checkRepo.mockResolvedValueOnce({ read: true, push: false, default_branch: "develop", error: null });
    w.addRepo.mockResolvedValue({ repo: repo({ name: "acme/billing" }) });
    wrap(<Repos />);
    await screen.findByText("acme/billing");
    expect(addOff()).toBe(true);
    fireEvent.change(screen.getByLabelText(/repo url/i), { target: { value: "https://github.com/acme/private-api" } });
    fireEvent.click(screen.getByRole("button", { name: "Check access" }));
    expect(await screen.findByText("needs auth")).toBeTruthy();
    expect(addOff()).toBe(true);
    fireEvent.change(screen.getByLabelText(/repo url/i), { target: { value: "https://github.com/acme/billing" } });
    expect(addOff()).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Check access" }));
    await waitFor(() => expect(addOff()).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(w.addRepo).toHaveBeenCalledWith("https://github.com/acme/billing"));
  });

  it("lists every url of one owner/name and acts on the row's url", async () => {
    w.repos.mockResolvedValue([
      repo({ url: "https://github.com/acme/app", name: "acme/app" }),
      repo({ url: "git@github.com:acme/app", name: "acme/app" }),
    ]);
    w.recheckRepo.mockResolvedValue({});
    wrap(<Repos />);
    const links = await screen.findAllByRole("link", { name: "acme/app" });
    expect(links.map((l) => l.getAttribute("href"))).toEqual([
      "/repos/acme/app?url=https%3A%2F%2Fgithub.com%2Facme%2Fapp",
      "/repos/acme/app?url=git%40github.com%3Aacme%2Fapp",
    ]);
    fireEvent.click(screen.getAllByRole("button", { name: "Recheck" })[1]);
    await waitFor(() => expect(w.recheckRepo).toHaveBeenCalledWith("git@github.com:acme/app"));
  });

  it("remove_admin_only", async () => {
    me.mockResolvedValue(pat);
    wrap(<Repos />);
    await screen.findByText("acme/billing");
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
    cleanup();
    me.mockResolvedValue(chris);
    w.removeRepo.mockResolvedValue({ error: "repo has live runs" });
    wrap(<Repos />);
    fireEvent.click((await screen.findAllByRole("button", { name: "Remove" }))[0]);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(w.removeRepo).toHaveBeenCalledWith("https://github.com/iha2/superlite"));
    expect(await screen.findByText("repo has live runs")).toBeTruthy();
  });

  it("repo detail picks the host named by ?url and filters runs to it", async () => {
    w.repos.mockResolvedValue([
      repo({ url: "https://github.com/acme/app", name: "acme/app", default_branch: "main" }),
      repo({ url: "https://gitlab.example.com/acme/app", name: "acme/app", default_branch: "dev" }),
    ]);
    params = { name: ["acme", "app"] };
    window.history.replaceState(null, "", "/repos/acme/app?url=" + encodeURIComponent("https://gitlab.example.com/acme/app"));
    data = [
      run({ name: "on_github", ref: "chris/on_github", repo: "https://github.com/acme/app" }),
      run({ id: "r2", name: "on_gitlab", ref: "chris/on_gitlab", repo: "https://gitlab.example.com/acme/app" }),
    ];
    wrap(<RepoDetail />);
    await screen.findByText("on_gitlab");
    expect(screen.queryByText("on_github")).toBeNull();
    expect(screen.getByText("Default branch dev")).toBeTruthy();
    expect(screen.getByRole("link", { name: "New run here" }).getAttribute("href")).toBe(
      "/runs/new?repo=https%3A%2F%2Fgitlab.example.com%2Facme%2Fapp",
    );
  });

  it("opens a scheme-containing repo name without decoding it twice", async () => {
    const url = "ssh://git@host/acme/100%25";
    params = { name: [url] };
    window.history.replaceState(null, "", "/repos/" + encodeURIComponent(url) + "?url=" + encodeURIComponent(url));
    w.repos.mockResolvedValue([repo({ name: url, url, default_branch: "develop" })]);
    data = [run({ name: "ssh_run", repo: url })];
    wrap(<RepoDetail />);
    expect(await screen.findByText("Default branch develop")).toBeTruthy();
    expect(screen.getByText("ssh_run")).toBeTruthy();
    expect(screen.getByRole("link", { name: "New run here" }).getAttribute("href")).toBe(
      "/runs/new?repo=" + encodeURIComponent(url),
    );
  });

  it("repo_detail_runs", async () => {
    data = [run({ name: "mine_a", ref: "chris/mine_a" }), run({ id: "r2", name: "other_b", ref: "pat/other_b", repo: "acme/billing" })];
    wrap(<RepoDetail />);
    await screen.findByText("mine_a");
    expect(screen.queryByText("other_b")).toBeNull();
    expect(screen.getByRole("link", { name: "New run here" }).getAttribute("href")).toBe(
      "/runs/new?repo=https%3A%2F%2Fgithub.com%2Fiha2%2Fsuperlite",
    );
  });
});
