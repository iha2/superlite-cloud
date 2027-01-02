// UI audit gaps G3-G8, G10-G12, G15, G35 on the run page.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup, act, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { Badge } from "@astryxdesign/core/Badge";
import { themes } from "../astryx-themes";
import type { RunDetail, RunEvent } from "@/lib/types";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

let params: { ref: string[] } = { ref: ["chris", "login_fix"] };
vi.mock("next/navigation", () => ({
  useParams: () => params,
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
  CopyBlock: ({ text }: { text: string }) => (
    <div>
      <code>{text}</code>
      <button>Copy</button>
    </div>
  ),
}));
vi.mock("@/lib/api", () => ({
  api: { me: vi.fn(), run: vi.fn(), plans: vi.fn(), approve: vi.fn(), respond: vi.fn(), cancel: vi.fn(), nudge: vi.fn(), share: vi.fn(), unshare: vi.fn() },
}));
vi.mock("@/lib/sse", () => ({ useRunFeed: vi.fn() }));
vi.mock("@/lib/apiRuns", () => ({
  runsApi: { teammates: vi.fn(async () => []), files: vi.fn(), diff: vi.fn(async () => ""), bundleUrl: () => "/b" },
}));

import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";
import { useRunFeed } from "@/lib/sse";
import { RunView } from "@/components/RunView";

const base: RunDetail = {
  id: "1", name: "login_fix", ref: "chris/login_fix", owner_handle: "chris", started_by: "sam",
  repo: "app", agent: "claude", status: "running", step: "T1", doing: "editing",
  created: "2026-12-01T10:00:00Z", updated: "2026-12-01T11:00:00Z", access: "owner", shared_with_me: false, shares: [],
};
const m = (f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => unknown>>;
let events: RunEvent[] = [];
let current: RunDetail = base;
const nudged = (id: number, text: string): RunEvent => ({ id, kind: "nudge", data: { by: "pat", text }, at: "" });

const ui = (ws?: string) => (
  <Theme theme={themes.neutral}>
    <RunView ws={ws} />
  </Theme>
);
function setup(run: Partial<RunDetail> = {}, ws?: string) {
  current = { ...base, ...run };
  m(api.run).mockImplementation(async () => current);
  return render(ui(ws));
}
// A badge's color is only in its atomic classes, so compare with a badge of the wanted variant.
function expectColor(text: string, variant: "info" | "warning") {
  const shown = screen.getByText(text).closest(".astryx-badge")!;
  const ref = render(<Badge label="ref" variant={variant} />).container.firstElementChild!;
  for (const c of ref.classList) expect(shown.classList).toContain(c);
}
const tab = async (name: string | RegExp) => fireEvent.click(await screen.findByRole("tab", { name }));
const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
const off = (b: HTMLButtonElement) => b.disabled || b.getAttribute("aria-disabled") === "true";
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
async function send(text: string) {
  type("Nudge text", text);
  fireEvent.click(button("Send nudge"));
  await waitFor(() => expect((screen.getByLabelText("Nudge text") as HTMLTextAreaElement).value).toBe(""));
}
const waiting = () => screen.queryAllByText(/Sent, waiting for the agent/).map((e) => e.textContent);

beforeEach(() => {
  vi.clearAllMocks();
  params = { ref: ["chris", "login_fix"] };
  events = [];
  m(useRunFeed).mockImplementation(() => ({ events, open: true }));
  m(api.me).mockResolvedValue({ handle: "pat", email: "", role: "member", workspace: "demo", operator: true });
  m(api.plans).mockResolvedValue([]);
  for (const f of [api.approve, api.respond, api.cancel, api.nudge]) m(f).mockResolvedValue({});
  m(runsApi.files).mockResolvedValue([{ path: "a", added: 1, removed: 0 }, { path: "b", added: 1, removed: 0 }, { path: "c", added: 1, removed: 0 }]);
  const d = HTMLDialogElement.prototype as Partial<HTMLDialogElement>;
  d.showModal ??= function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  d.close ??= function (this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("sent nudge", () => {
  it("stays until a new nudge event with that text arrives; equal ones clear one at a time", async () => {
    events = [nudged(3, "go")]; // an older one, not an answer to what is sent now
    const view = setup();
    await tab("Feed");
    await send("go");
    await send("go ");
    expect(waiting()).toEqual(["Sent, waiting for the agent: go", "Sent, waiting for the agent: go"]);
    events = [...events, nudged(4, "go")];
    view.rerender(ui());
    expect(waiting()).toHaveLength(1);
    events = [...events, nudged(5, "go")];
    view.rerender(ui());
    expect(waiting()).toHaveLength(0);
  });

  it("clears the oldest when your own nudge arrives with its text changed", async () => {
    events = [nudged(3, "[redacted]")];
    const view = setup({ last_event: 3 });
    await tab("Feed");
    await send("key abc");
    await send("second");
    view.rerender(ui());
    expect(waiting()).toHaveLength(2);
    events = [...events, nudged(4, "key [redacted]")];
    view.rerender(ui());
    expect(waiting()).toEqual(["Sent, waiting for the agent: second"]);
    events = [...events, { id: 5, kind: "nudge", data: { text: "sec…" }, at: "" }];
    view.rerender(ui());
    expect(waiting()).toHaveLength(0);
  });

  it("an exact text is matched before the oldest", async () => {
    const view = setup();
    await tab("Feed");
    await send("first");
    await send("second");
    events = [nudged(4, "second")];
    view.rerender(ui());
    expect(waiting()).toEqual(["Sent, waiting for the agent: first"]);
  });

  it("a teammate's nudge with other text clears nothing", async () => {
    const view = setup();
    await tab("Feed");
    await send("go");
    events = [{ id: 4, kind: "nudge", data: { by: "sam", text: "stop" }, at: "" }];
    view.rerender(ui());
    expect(waiting()).toHaveLength(1);
  });

  it("a teammate's nudge with the same text clears nothing", async () => {
    const view = setup();
    await tab("Feed");
    await send("go");
    events = [{ id: 4, kind: "nudge", data: { by: "sam", text: "go" }, at: "" }];
    view.rerender(ui());
    expect(waiting()).toHaveLength(1);
  });

  it("a nudge of your own with other words, sent from another tab, clears nothing", async () => {
    const view = setup();
    await tab("Feed");
    await send("go");
    events = [nudged(4, "sent elsewhere")];
    view.rerender(ui());
    expect(waiting()).toHaveLength(1);
  });

  it("what is typed while a nudge is under way stays", async () => {
    let answer: (v: unknown) => void = () => {};
    setup();
    await tab("Feed");
    m(api.nudge).mockImplementationOnce(() => new Promise((r) => (answer = r)));
    const box = () => screen.getByLabelText("Nudge text") as HTMLTextAreaElement;
    fireEvent.change(box(), { target: { value: "go" } });
    fireEvent.click(button("Send nudge"));
    fireEvent.change(box(), { target: { value: "and then test" } });
    await act(async () => answer({}));
    expect(box().value).toBe("and then test");
  });

  it("a run opened while the nudge reloads the old one keeps its own draft", async () => {
    let reload: (v: unknown) => void = () => {};
    const view = setup();
    await tab("Feed");
    const box = () => screen.getByLabelText("Nudge text") as HTMLTextAreaElement;
    fireEvent.change(box(), { target: { value: "go" } });
    const runs = m(api.run).mock.calls.length;
    m(api.run).mockImplementationOnce(() => new Promise((r) => (reload = r)));
    fireEvent.click(button("Send nudge"));
    await waitFor(() => expect(api.run).toHaveBeenCalledTimes(runs + 1));
    params = { ref: ["chris", "other"] };
    view.rerender(ui());
    await screen.findByLabelText("Nudge text");
    fireEvent.change(box(), { target: { value: "go" } }); // even the same words
    await act(async () => reload(base));
    expect(box().value).toBe("go");
  });

  it("ignores history that replays after the send", async () => {
    const view = setup({ last_event: 9 });
    await tab("Feed");
    await send("go");
    events = [nudged(3, "go")];
    view.rerender(ui());
    expect(waiting()).toHaveLength(1);
  });

  it("is cleared when the run ends, and stays cleared if it is reopened", async () => {
    const view = setup();
    await tab("Feed");
    await send("go");
    current = { ...base, status: "done" };
    events = [{ id: 7, kind: "status", data: { to: "done" }, at: "" }];
    view.rerender(ui());
    await waitFor(() => expect(waiting()).toHaveLength(0));
    current = base;
    events = [...events, { id: 8, kind: "status", data: { to: "running" }, at: "" }];
    view.rerender(ui());
    await screen.findByRole("button", { name: "Send nudge" });
    expect(waiting()).toHaveLength(0);
  });

  it("is cleared by a ref change, also for a send that answers late", async () => {
    const view = setup();
    await tab("Feed");
    await send("go");
    let release: (v: unknown) => void = () => {};
    m(api.nudge).mockImplementationOnce(() => new Promise((r) => (release = r)));
    type("Nudge text", "late");
    fireEvent.click(button("Send nudge"));
    params = { ref: ["chris", "other"] };
    view.rerender(ui());
    await waitFor(() => expect(waiting()).toHaveLength(0));
    await act(async () => release({}));
    params = { ref: ["chris", "login_fix"] };
    view.rerender(ui());
    await act(async () => {});
    expect(waiting()).toHaveLength(0);
  });

  it("a refused nudge keeps the text and leaves no trace", async () => {
    m(api.nudge).mockResolvedValue({ error: "no" });
    setup();
    await tab("Feed");
    type("Nudge text", "go");
    fireEvent.click(button("Send nudge"));
    await screen.findByText("no");
    expect((screen.getByLabelText("Nudge text") as HTMLTextAreaElement).value).toBe("go");
    expect(waiting()).toHaveLength(0);
  });
});

describe("run page", () => {
  it("summary for unshared", async () => {
    setup({ access: "none" });
    await screen.findByText(/Only chris/);
    expect(screen.getByRole("heading", { name: "login_fix" })).toBeTruthy();
    expectColor("running", "info");
    for (const t of [/T1/, /editing/, /Started by sam · owned by chris · app · claude/, /^Started$/, /^Updated$/]) {
      expect(screen.getByText(t)).toBeTruthy();
    }
    expect(api.plans).not.toHaveBeenCalled();
    expect(runsApi.files).not.toHaveBeenCalled();
    expect(useRunFeed).toHaveBeenLastCalledWith("chris/login_fix", false, undefined, undefined);
  });

  it("back link, times, badge color and title", async () => {
    setup({ status: "waiting" });
    await screen.findByRole("heading", { name: "login_fix" });
    expect(screen.getByRole("link", { name: "‹ Runs" }).getAttribute("href")).toBe("/runs");
    expect(screen.getByText("Started")).toBeTruthy();
    expect(screen.getByText("Updated")).toBeTruthy();
    expect(document.querySelectorAll("time")).toHaveLength(2);
    expectColor("waiting", "warning");
    expect(document.title).toBe("login_fix · Superlite Cloud");
  });

  it("fetch command on Overview and Files", async () => {
    setup({ status: "done", result: { fetch: "git fetch x" } });
    await screen.findByText("git fetch x");
    expect(button("Copy")).toBeTruthy();
    await tab(/^Files/);
    expect(await screen.findByText("git fetch x")).toBeTruthy();
    expect(button("Copy")).toBeTruthy();
  });

  it("file count, refreshed on a status change", async () => {
    let release: (v: unknown) => void = () => {};
    m(runsApi.files).mockImplementationOnce(() => new Promise((r) => (release = r)));
    const view = setup({ status: "waiting", waiting_on: "plan", has_files: true });
    await screen.findByRole("tab", { name: "Files" });
    await waitFor(() => expect(runsApi.files).toHaveBeenCalled());
    await act(async () => release([{ path: "a", added: 1, removed: 0 }]));
    await screen.findByRole("tab", { name: /Files \(1\)/ });
    current = { ...base, status: "done", has_files: true };
    events = [{ id: 7, kind: "status", data: { to: "done" }, at: "" }];
    view.rerender(ui());
    await screen.findByRole("tab", { name: /Files \(3\)/ });
  });

  it.each([
    ["running run without files", { has_files: false }, 0],
    ["failed run without files", { status: "failed", has_files: false }, 0],
    ["run of an older server", { status: "done" }, 0],
    ["failed run with files", { status: "failed", has_files: true }, 1],
    ["running run with files", { has_files: true }, 1],
  ] as const)("asks for the file count only when there are files: %s", async (_name, run, calls) => {
    setup(run);
    await screen.findByRole("tab", { name: calls ? /Files \(3\)/ : /^Files/ });
    await act(async () => {});
    expect(runsApi.files).toHaveBeenCalledTimes(calls);
  });

  it("a list that fails to load says so and can be asked again", async () => {
    m(runsApi.files).mockImplementationOnce(async (...a: unknown[]) => { (a[1] as () => void)(); return []; });
    m(runsApi.files).mockImplementationOnce(async (...a: unknown[]) => { (a[1] as () => void)(); return []; });
    setup({ status: "done", has_files: true });
    await waitFor(() => expect(runsApi.files).toHaveBeenCalledTimes(1));
    await act(async () => {});
    await tab(/^Files/); // opening the tab asks again
    expect(await screen.findByText("Files could not be loaded")).toBeTruthy();
    expect(screen.queryByText("No changed files yet")).toBeNull();
    await waitFor(() => expect(runsApi.files).toHaveBeenCalledTimes(2));
    await act(async () => {});
    fireEvent.click(button("Try again"));
    expect(await screen.findByText("3 changed files")).toBeTruthy();
  });

  it("a waiting run's list is asked again when the tab opens: edits leave no event", async () => {
    setup({ status: "waiting", waiting_on: "plan", has_files: true });
    await tab(/Files \(3\)/);
    await waitFor(() => expect(runsApi.files).toHaveBeenCalledTimes(2));
  });

  it("the plan's list does not stand in for the finished build's while that loads", async () => {
    const view = setup({ status: "waiting", waiting_on: "plan", has_files: true });
    await tab(/Files \(3\)/);
    await screen.findByText("3 changed files");
    await waitFor(() => expect(runsApi.files).toHaveBeenCalledTimes(2));
    await act(async () => {});
    let release: (v: unknown) => void = () => {};
    m(runsApi.files).mockImplementation(() => new Promise((r) => (release = r)));
    current = { ...base, status: "done", has_files: true };
    events = [{ id: 7, kind: "status", data: { to: "done" }, at: "" }];
    view.rerender(ui());
    await screen.findByRole("tab", { name: "Files" });
    expect(screen.queryByText("3 changed files")).toBeNull();
    await act(async () => release([{ path: "a", added: 1, removed: 0 }]));
    expect(await screen.findByText("1 changed file")).toBeTruthy();
  });

  it("opening the tab asks for no second list", async () => {
    setup({ status: "done", has_files: true });
    await tab(/Files \(3\)/);
    await screen.findByText("3 changed files");
    expect(runsApi.files).toHaveBeenCalledTimes(1);
  });

  it("the count goes when the run has no files any more", async () => {
    const view = setup({ status: "waiting", waiting_on: "plan", has_files: true });
    await screen.findByRole("tab", { name: /Files \(3\)/ });
    current = { ...base, has_files: false };
    events = [{ id: 7, kind: "status", data: { to: "running" }, at: "" }];
    view.rerender(ui());
    expect(await screen.findByRole("tab", { name: "Files" })).toBeTruthy();
    expect(screen.queryByRole("tab", { name: /Files \(/ })).toBeNull();
    expect(runsApi.files).toHaveBeenCalledTimes(1);
  });

  it("a late file list of another run is not counted", async () => {
    let release: (v: unknown) => void = () => {};
    m(runsApi.files).mockImplementationOnce(() => new Promise((r) => (release = r)));
    m(runsApi.files).mockImplementation(() => new Promise(() => {}));
    const view = setup({ status: "done", has_files: true });
    await screen.findByRole("tab", { name: "Files" });
    await waitFor(() => expect(runsApi.files).toHaveBeenCalled());
    params = { ref: ["chris", "other"] };
    view.rerender(ui());
    await act(async () => release([{ path: "a", added: 1, removed: 0 }]));
    expect(screen.queryByRole("tab", { name: /Files \(/ })).toBeNull();
  });

  it("a failed file list leaves the count unknown", async () => {
    m(runsApi.files).mockImplementation(async (_ref, onError) => {
      (onError as () => void)();
      return [];
    });
    setup({ status: "done", has_files: true });
    await screen.findByRole("tab", { name: "Files" });
    await act(async () => {});
    expect(screen.queryByRole("tab", { name: /Files \(/ })).toBeNull();
  });

  it("another run shows nothing of the last one and asks for no files before its access is known", async () => {
    const view = setup();
    await tab("Feed");
    type("Nudge text", "for login_fix only");
    m(runsApi.files).mockClear();
    let release: (v: unknown) => void = () => {};
    m(api.run).mockImplementation(() => new Promise((r) => (release = r)));
    params = { ref: ["chris", "secret"] };
    view.rerender(ui());
    expect(screen.queryByRole("heading", { name: "login_fix" })).toBeNull();
    expect(useRunFeed).toHaveBeenLastCalledWith("chris/secret", false, undefined, undefined);
    await act(async () => release({ ...base, name: "secret", access: "none" }));
    await screen.findByText(/Only chris/);
    expect(runsApi.files).not.toHaveBeenCalled();
    m(api.run).mockResolvedValue({ ...base, name: "third" });
    params = { ref: ["chris", "third"] };
    view.rerender(ui());
    await tab("Feed");
    expect((screen.getByLabelText("Nudge text") as HTMLTextAreaElement).value).toBe("");
  });

  it("a cancel refused after the page moved on shows no error there", async () => {
    let release: (v: unknown) => void = () => {};
    m(api.cancel).mockImplementation(() => new Promise((r) => (release = r)));
    const view = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel run" }));
    fireEvent.click(button("Stop run"));
    params = { ref: ["chris", "other"] };
    view.rerender(ui());
    await act(async () => {});
    m(api.run).mockClear();
    await act(async () => release({ error: "too late" }));
    expect(screen.queryByText("too late")).toBeNull();
    expect(api.run).not.toHaveBeenCalled();
  });

  it("an open cancel question does not come back after the run ends and is reopened", async () => {
    const view = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel run" }));
    current = { ...base, status: "failed" };
    events = [{ id: 7, kind: "status", data: { to: "failed" }, at: "" }];
    view.rerender(ui());
    await waitFor(() => expect(screen.queryByRole("button", { name: "Cancel run" })).toBeNull());
    current = base;
    events = [...events, { id: 8, kind: "status", data: { to: "running" }, at: "" }];
    view.rerender(ui());
    await screen.findByRole("button", { name: "Cancel run" });
    expect(screen.queryByRole("button", { name: "Stop run" })).toBeNull();
  });

  it("a nudge that reopened the run is answered by the reopened event", async () => {
    const view = setup();
    await tab("Feed");
    await send("go on");
    events = [{ id: 4, kind: "reopened", data: { from: "done", by: "pat", text: "go on" }, at: "" }];
    view.rerender(ui());
    expect(waiting()).toHaveLength(0);
  });

  it("an operator view asks for no files and keeps the workspace link", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => new Response(JSON.stringify(url.endsWith("/plan") ? { plans: [] } : base))));
    setup({}, "acme");
    await screen.findByRole("heading", { name: "login_fix" });
    expect(screen.getByRole("link", { name: "← Workspace" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "‹ Runs" })).toBeNull();
    expect(runsApi.files).not.toHaveBeenCalled();
  });

  it("empty sends are disabled", async () => {
    setup({ status: "waiting", waiting_on: "question", question: "Which?" });
    await screen.findByText("Which?");
    type("Answer", "  ");
    expect(off(button("Send answer"))).toBe(true);
    type("Answer", "x");
    expect(off(button("Send answer"))).toBe(false);
    await tab("Feed");
    expect(off(button("Send nudge"))).toBe(true);
    type("Nudge text", " \n");
    expect(off(button("Send nudge"))).toBe(true);
  });

  it("cancel confirm names the run; Cancel calls nothing", async () => {
    setup();
    fireEvent.click(await screen.findByRole("button", { name: "Cancel run" }));
    expect(screen.getByRole("heading", { name: "Cancel run login_fix?" })).toBeTruthy();
    fireEvent.click(button("Cancel"));
    expect(api.cancel).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Stop run" })).toBeNull();
    fireEvent.click(button("Cancel run"));
    fireEvent.click(button("Stop run"));
    await waitFor(() => expect(api.cancel).toHaveBeenCalledWith("chris/login_fix"));
  });

  it("approve width", async () => {
    setup({ status: "waiting", waiting_on: "plan" });
    await tab("Plan");
    const parent = (await screen.findByRole("button", { name: "Approve" })).parentElement!;
    expect(parent.className).not.toContain("xdt5ytf"); // the class of a column stack
  });
});

describe("sharing across tabs", () => {
  it("a removal waits for a level change even after another tab was opened", async () => {
    let saved: (v: unknown) => void = () => {};
    m(api.share).mockImplementationOnce(() => new Promise((r) => (saved = r)));
    m(api.unshare).mockResolvedValue({});
    setup({ shares: [{ handle: "sam", level: "view" }] });
    await tab("Sharing");
    fireEvent.click(await screen.findByRole("combobox", { name: "Level for sam" }));
    fireEvent.click(await screen.findByRole("option", { name: "edit" }));
    await waitFor(() => expect(api.share).toHaveBeenCalled());
    await tab("Feed");
    await tab("Sharing");
    fireEvent.click(await screen.findByRole("button", { name: "Remove sam" }));
    await new Promise((r) => setTimeout(r, 20));
    expect(api.unshare).not.toHaveBeenCalled();
    await act(async () => saved({}));
    await waitFor(() => expect(api.unshare).toHaveBeenCalled());
  });

  it("a change that ends after another run was opened leaves that run alone", async () => {
    let saved: (v: unknown) => void = () => {};
    m(api.share).mockImplementationOnce(() => new Promise((r) => (saved = r)));
    const view = setup({ shares: [{ handle: "sam", level: "view" }] });
    await tab("Sharing");
    fireEvent.click(await screen.findByRole("combobox", { name: "Level for sam" }));
    fireEvent.click(await screen.findByRole("option", { name: "edit" }));
    await waitFor(() => expect(api.share).toHaveBeenCalled());
    params = { ref: ["chris", "other"] };
    view.rerender(ui());
    await waitFor(() => expect(api.run).toHaveBeenLastCalledWith("chris/other"));
    await act(async () => saved({}));
    expect(api.run).toHaveBeenLastCalledWith("chris/other");
  });
});
