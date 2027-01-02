import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail } from "@/lib/types";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useParams: () => ({ ref: ["chris", "csv_export"] }),
  useRouter: () => ({ push: (...a: unknown[]) => push(...a) }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
  CopyBlock: ({ text }: { text: string }) => <code>{text}</code>,
}));
vi.mock("@/lib/api", () => ({
  api: { me: vi.fn(), run: vi.fn(), plans: vi.fn(), approve: vi.fn(), respond: vi.fn(), cancel: vi.fn(), nudge: vi.fn(), share: vi.fn(), unshare: vi.fn() },
}));
vi.mock("@/lib/sse", () => ({ useRunFeed: vi.fn() }));
vi.mock("@/lib/apiRuns", () => ({
  runsApi: {
    give: vi.fn(),
    remove: vi.fn(),
    files: vi.fn(),
    diff: vi.fn(),
    bundleUrl: (ref: string) => `/web/api/runs/${encodeURIComponent(ref)}/bundle`,
  },
}));

import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";
import { useRunFeed } from "@/lib/sse";
import RunPage from "@/app/runs/[...ref]/page";

const base: RunDetail = {
  id: "1", name: "csv_export", ref: "chris/csv_export", owner_handle: "chris", started_by: "chris",
  repo: "app", agent: "claude", status: "running", step: "T1", doing: "",
  created: "", updated: "", access: "owner", shared_with_me: false, shares: [],
};
// Astryx Tab renders its label twice (a hidden sizer), so halve a doubled text.
const label = (t: HTMLElement) => {
  const x = t.textContent ?? "";
  const h = x.length / 2;
  return x.slice(0, h) === x.slice(h) ? x.slice(0, h) : x;
};
const m = <T,>(f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => T>>;

function setup(run: Partial<RunDetail>, role: "admin" | "member" = "member") {
  m(api.plans).mockResolvedValue([]);
  m(api.me).mockResolvedValue({ handle: "pat", email: "", role, workspace: "demo" });
  m(api.run).mockResolvedValue({ ...base, ...run });
  m(useRunFeed).mockReturnValue({ events: [], open: true });
  m(runsApi.give).mockResolvedValue({});
  m(runsApi.remove).mockResolvedValue({});
  m(runsApi.files).mockResolvedValue([
    { path: "src/slcloud/export.py", added: 84, removed: 3 },
    { path: "tests/test_export.py", added: 61, removed: 0 },
  ]);
  m(runsApi.diff).mockImplementation(async (_r, p) =>
    p === "src/slcloud/export.py" ? "@@ -1,1 +1,2 @@\n+<img src=x onerror=alert(1)>" : "@@ -0,0 +1 @@\n+other",
  );
  return render(
    <Theme theme={themes.neutral}>
      <RunPage />
    </Theme>,
  );
}
// The Files tab carries a count once the list is in.
const tab = async (name: string) =>
  fireEvent.click(await screen.findByRole("tab", { name: new RegExp(`^${name}`) }));

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("run files and give", () => {
  it("tabs_by_access", async () => {
    const names = () => screen.getAllByRole("tab").map((t) => label(t).replace(/ \(\d+\)$/, ""));
    setup({ access: "owner" });
    await screen.findByRole("tab", { name: "Sharing" });
    expect(names()).toEqual(["Overview", "Plan", "Files", "Feed", "Sharing"]);
    cleanup();
    setup({ access: "edit" });
    await screen.findByRole("tab", { name: /^Files/ });
    expect(names()).toEqual(["Overview", "Plan", "Files", "Feed"]);
    cleanup();
    setup({ access: "view" });
    await screen.findByRole("tab", { name: /^Files/ });
    expect(names()).toEqual(["Overview", "Plan", "Files", "Feed"]);
    cleanup();
    setup({ access: "none" });
    await screen.findByText(/Only chris/);
    expect(names()).toEqual(["Overview"]);
  });

  it("files_list_and_diff", async () => {
    const { container } = setup({});
    await tab("Files");
    fireEvent.click(await screen.findByRole("button", { name: "src/slcloud/export.py" }));
    await screen.findByText(/<img src=x onerror=alert\(1\)>/);
    expect(container.querySelector("img")).toBeNull();
    expect(runsApi.diff).toHaveBeenCalledWith("chris/csv_export", "src/slcloud/export.py");
    expect(screen.getByText("+84 -3")).toBeTruthy();
  });

  it("files_refresh_when_run_status_changes", async () => {
    const view = setup({});
    await tab("Files");
    await screen.findByText("2 changed files");
    expect(runsApi.files).toHaveBeenCalledTimes(1); // the panel's list; this run has no files to count yet

    m(api.run).mockResolvedValue({ ...base, status: "done", has_files: true });
    m(useRunFeed).mockReturnValue({
      events: [{ id: 2, kind: "status", data: { to: "done" }, at: "" }],
      open: true,
    });
    view.rerender(
      <Theme theme={themes.neutral}>
        <RunPage />
      </Theme>,
    );

    await waitFor(() => expect(runsApi.files).toHaveBeenCalledTimes(3)); // the list again, and now the count
  });

  it("diff_stale_response_ignored", async () => {
    setup({});
    let release: (v: string) => void = () => {};
    m(runsApi.diff).mockImplementation((_r, p) =>
      p === "src/slcloud/export.py" ? new Promise<string>((res) => (release = res)) : Promise.resolve("+fresh"),
    );
    await tab("Files");
    fireEvent.click(await screen.findByRole("button", { name: "src/slcloud/export.py" }));
    fireEvent.click(await screen.findByRole("button", { name: "tests/test_export.py" }));
    await screen.findByText(/fresh/);
    release("+stale");
    await new Promise((r) => setTimeout(r, 10));
    expect(screen.queryByText(/stale/)).toBeNull();
  });

  it("bundle_link", async () => {
    setup({});
    await tab("Files");
    const a = await screen.findByRole("link", { name: "Bundle" });
    expect(a.getAttribute("href")).toBe(runsApi.bundleUrl("chris/csv_export"));
    expect(a.getAttribute("href")).toBe("/web/api/runs/chris%2Fcsv_export/bundle");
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

  it("give_owner_admin", async () => {
    polyfill();
    setup({ access: "owner" });
    fireEvent.click(await screen.findByRole("button", { name: "Give…" }));
    fireEvent.change(await screen.findByLabelText("Give to"), { target: { value: "pat" } });
    fireEvent.click(screen.getByRole("button", { name: "Give run" }));
    await waitFor(() => expect(runsApi.give).toHaveBeenCalledWith("chris/csv_export", "pat"));
    // The run remains visible, so navigate by its stable ID instead of the old ref.
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs/1"));
    expect(api.run).toHaveBeenCalledWith("1");
  });

  it("header_buttons_compact_right", async () => {
    setup({ status: "done", access: "owner" });
    const actions = await screen.findByTestId("run-header-actions");
    const header = screen.getByTestId("run-header");
    expect(header.contains(actions)).toBe(true);
    const give = screen.getByRole("button", { name: "Give…" });
    const del = screen.getByRole("button", { name: "Delete run" });
    expect(actions.contains(give)).toBe(true);
    expect(actions.contains(del)).toBe(true);
    expect(header.querySelector("h1")?.textContent).toBe("csv_export");
    // not in the overview body any more
    const panel = screen.getByRole("tabpanel");
    expect(panel.contains(give)).toBe(false);
    expect(panel.contains(del)).toBe(false);
  });

  it("give_hidden_for_others", async () => {
    setup({ access: "edit" }, "member");
    await screen.findByRole("tab", { name: /^Files/ });
    expect(screen.queryByRole("button", { name: "Give…" })).toBeNull();
    cleanup();
    setup({ access: "edit" }, "admin");
    await screen.findByRole("button", { name: "Give…" });
  });

  it("give_error_keeps_dialog", async () => {
    polyfill();
    setup({ access: "owner" });
    m(runsApi.give).mockResolvedValue({ error: "no such member" });
    fireEvent.click(await screen.findByRole("button", { name: "Give…" }));
    fireEvent.change(await screen.findByLabelText("Give to"), { target: { value: "zed" } });
    fireEvent.click(screen.getByRole("button", { name: "Give run" }));
    await screen.findByText("no such member");
  });

  it("started_by_and_credit", async () => {
    setup({
      status: "done",
      started_by: "pat",
      result: {
        fetch: "git fetch origin x",
        author: "pat <pat@example.com>",
        committer: "superlite-cloud <factory@superlite.local>",
        pr_note: "Started by @pat via superlite-cloud",
      },
    });
    await screen.findByText(/Started by pat · owned by chris/);
    expect(screen.getByText(/Author pat <pat@example.com>/)).toBeTruthy();
    expect(screen.getByText("Started by @pat via superlite-cloud")).toBeTruthy();
  });

  it("delete_run_after_end", async () => {
    polyfill();
    setup({ status: "done" });
    fireEvent.click(await screen.findByRole("button", { name: "Delete run" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await waitFor(() => expect(runsApi.remove).toHaveBeenCalledWith("chris/csv_export"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs"));
  });

  it("delete_hidden_while_live_or_for_others", async () => {
    setup({ status: "running" });
    await screen.findByRole("tab", { name: /^Files/ });
    expect(screen.queryByRole("button", { name: "Delete run" })).toBeNull();
    cleanup();
    setup({ status: "done", access: "edit" }, "member");
    await screen.findByRole("tab", { name: /^Files/ });
    expect(screen.queryByRole("button", { name: "Delete run" })).toBeNull();
  });
});
