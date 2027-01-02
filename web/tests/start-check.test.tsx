import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { Problem, Repo, RunCheck } from "@/lib/types";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useParams: () => ({ name: ["acme", "web"] }),
  usePathname: () => "/repos",
  useSearchParams: () => new URLSearchParams(window.location.search),
}));
const me = vi.fn();
vi.mock("@/lib/api", () => ({ api: { me: () => me() } }));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/lib/sse", () => ({ useRuns: () => ({ runs: [], live: true }) }));
vi.mock("@/lib/apiRuns", () => ({ runsApi: { create: vi.fn(), check: vi.fn() } }));
vi.mock("@/lib/apiWorkspace", () => ({ wsApi: { repos: vi.fn(), setStartBranch: vi.fn() } }));

import { runsApi } from "@/lib/apiRuns";
import { wsApi } from "@/lib/apiWorkspace";
import NewRun from "@/app/runs/new/page";
import RepoDetail from "@/app/repos/[...name]/page";

const check = runsApi.check as unknown as ReturnType<typeof vi.fn>;
const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
const admin = { handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo" };
const repo = (o: Partial<Repo> = {}): Repo => ({
  url: "https://github.com/acme/web", name: "acme/web", default_branch: "main", live_runs: 0, last_run: null,
  read: true, push: true, error: null, source: "added", ...o,
});
const problem = (o: Partial<Problem>): Problem => ({ code: "x", what: "W", fix: "F", blocks: true, ...o });
const ok = (problems: Problem[] = [], base = "main"): RunCheck => ({ base, problems });

const branch = () => screen.getByLabelText(/base branch/i) as HTMLInputElement;
const startOff = () => {
  const b = screen.getByRole("button", { name: "Start run" }) as HTMLButtonElement;
  return b.disabled || b.getAttribute("aria-disabled") === "true";
};
async function open() {
  wrap(<NewRun />);
  await waitFor(() => expect(branch().value).not.toBe(""));
  fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Go" } });
}

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/");
  me.mockResolvedValue(admin);
  w.repos.mockResolvedValue([repo()]);
  check.mockResolvedValue(ok());
});

describe("start check", () => {
  it("lists every problem with its fix and keeps Start off", async () => {
    check.mockResolvedValue(ok([
      problem({ code: "token", what: "No GitHub token for ada", fix: "Add one in Settings, Git hosts" }),
      problem({ code: "key", what: "This workspace has no Anthropic key.", fix: "Add one in Settings." }),
    ]));
    await open();
    expect(startOff()).toBe(true);
    expect(screen.getByText(/checking/i)).toBeTruthy();
    expect(await screen.findByText("No GitHub token for ada. Add one in Settings, Git hosts.")).toBeTruthy();
    expect(screen.getByText("This workspace has no Anthropic key. Add one in Settings.")).toBeTruthy();
    expect(screen.queryByText(/checking/i)).toBeNull();
    expect(startOff()).toBe(true);
    expect(check).toHaveBeenCalledWith({ repo: "https://github.com/acme/web", agent: "claude", base: "main" });
    expect(check).toHaveBeenCalledTimes(1);
  });

  it("a warning alone leaves Start on", async () => {
    check.mockResolvedValue(ok([problem({ what: "PR right unconfirmed", fix: "Check it", blocks: false })]));
    await open();
    expect(await screen.findByText("PR right unconfirmed. Check it.")).toBeTruthy();
    expect(startOff()).toBe(false);
  });

  it("fills in the repo's starting branch, else the default", async () => {
    w.repos.mockResolvedValue([
      repo({ start_branch: "develop" }),
      repo({ url: "https://github.com/acme/api", name: "acme/api", default_branch: "trunk", start_branch: null }),
    ]);
    await open();
    expect(branch().value).toBe("develop");
    fireEvent.click(screen.getByRole("combobox", { name: /repo/i }));
    fireEvent.click(await screen.findByRole("option", { name: "acme/api" }));
    expect(branch().value).toBe("trunk");
  });

  it("a slow older check never overwrites a newer one", async () => {
    let finishOld: (v: RunCheck) => void = () => {};
    check.mockImplementationOnce(() => new Promise<RunCheck>((res) => { finishOld = res; }));
    await open();
    await waitFor(() => expect(check).toHaveBeenCalledTimes(1));
    fireEvent.change(branch(), { target: { value: "develop" } });
    await waitFor(() => expect(check).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(startOff()).toBe(false));
    await act(async () => finishOld(ok([problem({ what: "Old news", fix: "Ignore" })])));
    expect(screen.queryByText(/Old news/)).toBeNull();
    expect(startOff()).toBe(false);
  });

  it("a failed check keeps Start off and can be retried", async () => {
    check.mockRejectedValueOnce(new Error("request failed (network error)"));
    await open();
    expect(await screen.findByText("request failed (network error)")).toBeTruthy();
    expect(startOff()).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Check again" }));
    await waitFor(() => expect(startOff()).toBe(false));
    expect(screen.queryByText("request failed (network error)")).toBeNull();
  });

  it("blocking problems offer one Check again, and hide while the new check runs", async () => {
    check.mockResolvedValueOnce(ok([
      problem({ code: "host", what: "Host unreachable", fix: "Retry" }),
      problem({ code: "key", what: "No key", fix: "Add one" }),
    ]));
    let finish: (v: RunCheck) => void = () => {};
    check.mockImplementationOnce(() => new Promise<RunCheck>((res) => { finish = res; }));
    await open();
    expect(await screen.findByText("No key. Add one.")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Check again" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Check again" }));
    expect(screen.queryByText("No key. Add one.")).toBeNull();
    await waitFor(() => expect(check).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("No key. Add one.")).toBeNull();
    expect(startOff()).toBe(true);
    await act(async () => finish(ok()));
    expect(startOff()).toBe(false);
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });
});

describe("starting branch", () => {
  it("an admin sets and clears the starting branch", async () => {
    w.setStartBranch.mockResolvedValue({});
    wrap(<RepoDetail />);
    const field = (await screen.findByLabelText("Starting branch")) as HTMLInputElement;
    expect(screen.getByText("Runs start here and their PR goes here. Empty: the default branch (main)")).toBeTruthy();
    fireEvent.change(field, { target: { value: " develop " } });
    w.repos.mockResolvedValue([repo({ start_branch: "develop" })]);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(w.setStartBranch).toHaveBeenCalledWith("https://github.com/acme/web", "develop"));
    await waitFor(() => expect(field.value).toBe("develop"));
    fireEvent.change(field, { target: { value: "" } });
    w.repos.mockResolvedValue([repo()]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" }).getAttribute("aria-busy")).toBeNull());
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(w.setStartBranch).toHaveBeenLastCalledWith("https://github.com/acme/web", null));
  });

  it("shows the server's refusal and offers no field to members", async () => {
    w.setStartBranch.mockResolvedValue({ error: "that branch name is not valid" });
    wrap(<RepoDetail />);
    fireEvent.change(await screen.findByLabelText("Starting branch"), { target: { value: "-x" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("that branch name is not valid")).toBeTruthy();
    cleanup();
    me.mockResolvedValue({ ...admin, role: "member" });
    w.repos.mockResolvedValue([repo({ start_branch: "develop" })]);
    wrap(<RepoDetail />);
    expect(await screen.findByText("Starting branch develop")).toBeTruthy();
    expect(screen.queryByLabelText("Starting branch")).toBeNull();
  });
});

describe("an empty base branch", () => {
  const noDefault = () => w.repos.mockResolvedValue([repo({ default_branch: null })]);
  const prompt = () => fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Go" } });
  const create = runsApi.create as unknown as ReturnType<typeof vi.fn>;

  it("shows and sends the branch the check resolved", async () => {
    noDefault();
    check.mockResolvedValue(ok([], "trunk"));
    create.mockResolvedValue({ ref: "t_1" });
    wrap(<NewRun />);
    await waitFor(() => expect(branch().getAttribute("placeholder")).toBe("trunk"));
    expect(branch().value).toBe("");
    expect(screen.getByText("Write a prompt to start.")).toBeTruthy();
    prompt();
    expect(startOff()).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => expect(create).toHaveBeenCalledWith(expect.objectContaining({ base: "trunk" })));
  });

  it("sends no branch when none is resolved, also after the user clears it", async () => {
    check.mockImplementation(async (i: { base: string }) => ok([], i.base || "HEAD"));
    create.mockResolvedValue({ ref: "t_1" });
    await open();
    fireEvent.change(branch(), { target: { value: "" } });
    await waitFor(() => expect(startOff()).toBe(false));
    expect(branch().value).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Start run" }));
    await waitFor(() => expect(create).toHaveBeenCalled());
    expect(create.mock.calls[0][0]).not.toHaveProperty("base");
  });

  it("does not carry the picked repo's branch to a pasted one", async () => {
    check.mockResolvedValue(ok([], "develop"));
    await open();
    fireEvent.change(screen.getByLabelText(/git url/i), { target: { value: "git@github.com:acme/other" } });
    await waitFor(() => expect(check).toHaveBeenLastCalledWith(
      { repo: "git@github.com:acme/other", agent: "claude", base: "" }));
    await waitFor(() => expect(branch().getAttribute("placeholder")).toBe("develop"));
  });

  it("says why Start is off", async () => {
    check.mockResolvedValue(ok([problem({})]));
    await open();
    expect(await screen.findByText("Start is off until the check above passes.")).toBeTruthy();
    cleanup();
    w.repos.mockResolvedValue([]);
    wrap(<NewRun />);
    expect(await screen.findByText("Choose a repo or paste a git URL to start.")).toBeTruthy();
  });
});
