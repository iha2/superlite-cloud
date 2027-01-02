import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { PlanDoc, RunDetail, RunEvent } from "@/lib/types";

vi.mock("next/navigation", () => ({
  useParams: () => ({ ref: ["chris", "login_fix"] }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
  CopyBlock: ({ text }: { text: string }) => <code>{text}</code>,
}));
vi.mock("@/lib/api", () => ({
  api: {
    me: vi.fn(),
    run: vi.fn(),
    plans: vi.fn(),
    approve: vi.fn(),
    respond: vi.fn(),
    cancel: vi.fn(),
    nudge: vi.fn(),
    share: vi.fn(),
    unshare: vi.fn(),
  },
}));
vi.mock("@/lib/sse", () => ({ useRunFeed: vi.fn() }));
vi.mock("@/lib/apiRuns", () => ({
  runsApi: {
    give: vi.fn(async () => ({})),
    files: vi.fn(async () => []),
    diff: vi.fn(async () => ""),
    bundleUrl: (ref: string) => `/web/api/runs/${encodeURIComponent(ref)}/bundle`,
  },
}));

import { api } from "@/lib/api";
import { useRunFeed } from "@/lib/sse";
import RunPage from "@/app/runs/[...ref]/page";

const base: RunDetail = {
  id: "1", name: "login_fix", ref: "chris/login_fix", owner_handle: "chris", started_by: "chris",
  repo: "app", agent: "claude", status: "running", step: "T1", doing: "editing",
  created: "", updated: "", access: "owner", shared_with_me: false, shares: [],
};
const ev = (id: number, kind: string, data: Record<string, unknown>): RunEvent => ({
  id, kind, data, at: "",
});

// Astryx Tab renders its label twice (a hidden sizer), so halve a doubled text.
const label = (t: HTMLElement) => {
  const x = t.textContent ?? "";
  const h = x.length / 2;
  return x.slice(0, h) === x.slice(h) ? x.slice(0, h) : x;
};
const OUTER = ["Overview", "Plan", "Files", "Files (0)", "Feed", "Sharing"];
const tab = async (name: string) => fireEvent.click(await screen.findByRole("tab", { name }));
const planTabs = () => screen.getAllByRole("tab").filter((t) => !OUTER.includes(label(t)));

const m = <T,>(f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => T>>;

function setup(
  run: Partial<RunDetail> | null,
  events: RunEvent[] = [ev(1, "text", { text: "hello feed" })],
  plans: PlanDoc[] = [],
) {
  m(api.plans).mockResolvedValue(plans);
  m(api.me).mockResolvedValue({ handle: "pat", email: "", role: "member", workspace: "demo" });
  m(api.run).mockResolvedValue(run ? { ...base, ...run } : null);
  for (const k of ["approve", "respond", "cancel", "nudge", "share", "unshare"] as const) {
    m(api[k]).mockResolvedValue({});
  }
  m(useRunFeed).mockReturnValue({ events, open: true });
  return render(
    <Theme theme={themes.neutral}>
      <RunPage />
    </Theme>,
  );
}

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

function planKind(path: string): PlanDoc["kind"] {
  const name = path.split("/").pop() ?? path;
  if (name.endsWith(".review.md")) return "review";
  if (name.endsWith(".feature.md")) return "feature";
  if (/\.(proto|notes|report)\.md$/.test(name)) return "other";
  return "machine";
}

describe("run detail", () => {
  it("summary_for_none", async () => {
    setup({ access: "none" });
    await screen.findByText(/Only chris/);
    expect(screen.getAllByRole("tab").map(label)).toEqual(["Overview"]);
    expect(screen.queryByText(/hello feed/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Cancel run|Approve|Send nudge/ })).toBeNull();
    expect(m(useRunFeed)).toHaveBeenLastCalledWith("chris/login_fix", false, undefined, undefined);
  });

  it("view_no_controls", async () => {
    setup({ access: "view", waiting_on: "plan" });
    await tab("Feed");
    await screen.findByText(/hello feed/);
    expect(screen.queryByRole("button", { name: /Send nudge|Approve|Cancel run/ })).toBeNull();
    await tab("Plan");
    expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Sharing" })).toBeNull();
  });

  it("edit_controls", async () => {
    setup({ access: "edit" });
    await tab("Feed");
    await screen.findByRole("button", { name: "Send nudge" });
    await tab("Overview");
    expect(screen.getByRole("button", { name: "Cancel run" })).toBeTruthy();
    expect(screen.queryByRole("tab", { name: "Sharing" })).toBeNull();
  });

  it("owner_sharing", async () => {
    setup({ access: "owner" });
    await tab("Sharing");
    fireEvent.change(await screen.findByLabelText("Handle"), { target: { value: "pat" } });
    fireEvent.click(screen.getByRole("button", { name: "Add as editor" }));
    await waitFor(() =>
      expect(api.share).toHaveBeenCalledWith("chris/login_fix", "pat", "edit"),
    );
  });

  it("status_badge_square", async () => {
    setup({ status: "waiting", waiting_on: "plan", plan: "docs/plans/x.review.md" });
    await tab("Plan");
    await screen.findByRole("button", { name: "Approve" });
    const el = screen.getAllByText("waiting")[0];
    expect(el.closest('[class*="square"]')).toBeTruthy();
  });

  it("approve_on_plan", async () => {
    setup({ waiting_on: "plan", status: "waiting", plan: "docs/plans/x.review.md" });
    await tab("Plan");
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await waitFor(() => expect(api.approve).toHaveBeenCalledWith("chris/login_fix"));
  });

  it("action_errors_are_visible_on_plan_and_feed_tabs", async () => {
    setup({ waiting_on: "plan", status: "waiting" });
    m(api.approve).mockResolvedValue({ error: "approval failed" });
    await tab("Plan");
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByText("approval failed")).toBeTruthy();

    await tab("Feed");
    expect(screen.getByText("approval failed")).toBeTruthy();
    m(api.nudge).mockResolvedValue({ error: "nudge failed" });
    fireEvent.change(await screen.findByLabelText("Nudge text"), { target: { value: "go" } });
    fireEvent.click(screen.getByRole("button", { name: "Send nudge" }));
    expect(await screen.findByText("nudge failed")).toBeTruthy();
  });

  it("answer_on_question", async () => {
    setup({ waiting_on: "question", status: "waiting", question: "Which db?" });
    await screen.findByText("Which db?");
    fireEvent.change(screen.getByLabelText("Answer"), { target: { value: "sqlite" } });
    fireEvent.click(screen.getByRole("button", { name: "Send answer" }));
    await waitFor(() =>
      expect(api.respond).toHaveBeenCalledWith("chris/login_fix", "sqlite"),
    );
  });

  it("nudge_send", async () => {
    setup({});
    await tab("Feed");
    const box = (await screen.findByLabelText("Nudge text")) as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "run tests" } });
    fireEvent.click(screen.getByRole("button", { name: "Send nudge" }));
    await waitFor(() => expect(api.nudge).toHaveBeenCalledWith("chris/login_fix", "run tests"));
    await waitFor(() => expect(box.value).toBe(""));
  });

  it("feed_escapes", async () => {
    const { container } = setup({}, [ev(1, "text", { text: "<img src=x onerror=alert(1)>" })]);
    await tab("Feed");
    await screen.findByText(/<img src=x onerror=alert\(1\)>/);
    expect(container.querySelector("img")).toBeNull();
  });

  it("result_fetch", async () => {
    setup({ status: "done", result: { fetch: "superlite-cli cloud fetch chris/login_fix" } });
    await screen.findByText("superlite-cli cloud fetch chris/login_fix");
    expect(screen.queryByRole("button", { name: "Cancel run" })).toBeNull();
  });

  const doc = (path: string, markdown: string): PlanDoc => ({ path, markdown, kind: planKind(path) });

  it("plan_reader_renders", async () => {
    setup({ status: "waiting", waiting_on: "plan", plan: "a.review.md" }, undefined, [
      doc("docs/plans/a.review.md", "# Alpha plan heading\n\n1. one\n2. two"),
      doc("docs/plans/b.feature.md", "# Beta plan heading"),
    ]);
    await tab("Plan");
    await screen.findByText("Alpha plan heading");
    expect(planTabs().length).toBe(2);
    fireEvent.click(screen.getByRole("tab", { name: "Feature plan" }));
    await screen.findByText("Beta plan heading");
    expect(screen.getByText("Review the plan above, then Approve")).toBeTruthy();
    const d = HTMLDialogElement.prototype as Partial<HTMLDialogElement>;
    d.showModal ??= function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    };
    d.close ??= function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    };
    fireEvent.click(screen.getByRole("button", { name: "Open full plan" }));
    await screen.findByTestId("plan-reader-full");
  });

  it("machine_plan_tab", async () => {
    setup({ status: "running" }, undefined, [
      doc("docs/plans/2026-12-11-login-fix.md", "# Machine heading"),
      doc("docs/plans/2026-12-11-login-fix.review.md", "# Review heading"),
    ]);
    await tab("Plan");
    await screen.findByText("Review heading");
    expect(planTabs().length).toBe(2);
    expect(screen.getByRole("tab", { name: "Review plan" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Machine plan" })).toBeTruthy();
    expect(screen.getByText("docs/plans/2026-12-11-login-fix.review.md")).toBeTruthy();
    expect(screen.queryByText("Machine plan appears after approval")).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "Machine plan" }));
    await screen.findByText("Machine heading");
  });

  it("notes_and_report_are_not_the_machine_plan", async () => {
    setup({ status: "done" }, undefined, [
      doc("docs/plans/a.notes.md", "# N"),
      doc("docs/plans/a.report.md", "# Rep"),
      doc("docs/plans/a.md", "# Machine heading"),
    ]);
    await tab("Plan");
    await screen.findByText("Machine heading"); // first, so shown
    expect(screen.getAllByRole("tab", { name: "Machine plan" }).length).toBe(1);
    expect(screen.getByRole("tab", { name: "a.notes.md" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: "a.report.md" })).toBeTruthy();
  });

  it("machine_plan_hint_before_approval", async () => {
    setup({ status: "waiting", waiting_on: "plan", plan: "a.review.md" }, undefined, [
      doc("docs/plans/a.review.md", "# Review heading"),
    ]);
    await tab("Plan");
    await screen.findByText("Review heading");
    expect(screen.getByText("Machine plan appears after approval")).toBeTruthy();
    expect(screen.queryByRole("tab", { name: "Machine plan" })).toBeNull();
  });

  it("machine_plan_refetch_on_status", async () => {
    const e1 = [ev(1, "status", { to: "queued" })];
    const view = setup({ status: "queued" }, e1, [doc("docs/plans/a.review.md", "# R")]);
    await tab("Plan");
    await screen.findByText("R");
    expect(screen.queryByRole("tab", { name: "Machine plan" })).toBeNull();
    m(api.plans).mockResolvedValue([doc("docs/plans/a.review.md", "# R"), doc("docs/plans/a.md", "# M")]);
    m(useRunFeed).mockReturnValue({ events: [...e1, ev(2, "status", { to: "queued" })], open: true });
    view.rerender(
      <Theme theme={themes.neutral}>
        <RunPage />
      </Theme>,
    );
    await screen.findByRole("tab", { name: "Machine plan" });
  });

  it("plan_reader_no_html", async () => {
    const { container } = setup({ access: "view" }, undefined, [
      doc("docs/plans/a.review.md", "# Safe\n\n<img src=x onerror=alert(1)>"),
    ]);
    await tab("Plan");
    await screen.findByText("Safe");
    expect(container.querySelector("img")).toBeNull();
  });

  it("plan_hidden_for_none", async () => {
    setup({ access: "none" }, undefined, [doc("docs/plans/a.review.md", "# Secret plan")]);
    await screen.findByText(/Only chris/);
    expect(screen.queryByText("Plan")).toBeNull();
    expect(screen.queryByText("Secret plan")).toBeNull();
    expect(m(api.plans)).not.toHaveBeenCalled();
  });
});
