// PR #10 round 1, group D, c4893986303: operators open and manage runs of any workspace.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail, RunSummary } from "@/lib/types";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useParams: () => ({ name: "acme", ref: ["pat", "csv_export"] }),
  useRouter: () => ({ push: (...a: unknown[]) => push(...a), replace: (...a: unknown[]) => push(...a) }),
  usePathname: () => "/operator",
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
  CopyBlock: ({ text }: { text: string }) => <code>{text}</code>,
}));
vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), run: vi.fn(), plans: vi.fn() } }));
const feed = vi.fn((..._a: unknown[]) => ({ events: [], open: true }));
vi.mock("@/lib/sse", () => ({ useRunFeed: (...a: unknown[]) => feed(...a) }));

import { api } from "@/lib/api";
import { opRunClient } from "@/lib/runClient";
import { RunsTable } from "@/components/RunsTable";
import OperatorRunPage from "@/app/operator/[name]/runs/[...ref]/page";

const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
const run: RunDetail = {
  id: "1", name: "csv_export", ref: "pat/csv_export", owner_handle: "pat", started_by: "pat",
  repo: "app", agent: "claude", status: "running", step: "T1", doing: "writing", created: "", updated: "",
  access: "owner", shared_with_me: false, shares: [],
};
let calls: { url: string; method: string; body?: string }[] = [];

beforeEach(() => {
  vi.clearAllMocks();
  calls = [];
  (api.me as unknown as ReturnType<typeof vi.fn>).mockResolvedValue({
    handle: "chris", email: "c@example.com", role: "admin", workspace: "demo", operator: true,
  });
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
    if (url.endsWith("/plan")) return new Response(JSON.stringify({ plans: [] }));
    return new Response(JSON.stringify(init?.method === "GET" || !init?.method ? run : {}));
  }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// jsdom has no dialog methods.
const dialog = HTMLDialogElement.prototype as Partial<HTMLDialogElement>;
dialog.showModal ??= function (this: HTMLDialogElement) {
  this.setAttribute("open", "");
};
dialog.close ??= function (this: HTMLDialogElement) {
  this.removeAttribute("open");
};

describe("operator run view", () => {
  it("client_uses_the_workspace_qualified_paths", async () => {
    const c = opRunClient("acme");
    const base = "/web/api/operator/workspaces/acme/runs/pat%2Fcsv_export";
    expect(await c.run("pat/csv_export")).toMatchObject({ name: "csv_export" });
    await c.plans("pat/csv_export");
    await c.respond("pat/csv_export", "yes");
    await c.approve("pat/csv_export");
    await c.cancel("pat/csv_export");
    await c.nudge("pat/csv_export", "hurry");
    await c.remove("pat/csv_export");
    expect(calls.map((x) => `${x.method} ${x.url.replace(base, "")}`)).toEqual([
      "GET ", "GET /plan", "POST /respond", "POST /respond", "POST /cancel", "POST /nudge", "DELETE ",
    ]);
    expect(JSON.parse(calls[2].body!)).toEqual({ answer: "yes" });
    expect(JSON.parse(calls[3].body!)).toEqual({ answer: "approve" });
    expect(JSON.parse(calls[5].body!)).toEqual({ text: "hurry" });
  });

  it("page_loads_the_run_from_the_operator_path_without_files_sharing_or_give", async () => {
    wrap(<OperatorRunPage />);
    expect(await screen.findByRole("heading", { name: "csv_export" })).toBeTruthy();
    expect(calls[0].url).toBe("/web/api/operator/workspaces/acme/runs/pat%2Fcsv_export");
    expect(api.run).not.toHaveBeenCalled(); // never the member's own /web/api/runs path
    expect(screen.queryByRole("tab", { name: /files/i })).toBeNull();
    expect(screen.queryByRole("tab", { name: /sharing/i })).toBeNull();
    expect(screen.queryByRole("button", { name: "Give…" })).toBeNull();
    expect(feed).toHaveBeenCalledWith("pat/csv_export", true, "acme", expect.anything());
    fireEvent.click(await screen.findByRole("button", { name: "Cancel run" }));
    fireEvent.click(screen.getByRole("button", { name: "Stop run" }));
    await waitFor(() => expect(calls.some((x) => x.method === "POST" && x.url.endsWith("/cancel"))).toBe(true));
  });

  it("a_non_operator_sees_not_found", async () => {
    (api.me as unknown as ReturnType<typeof vi.fn>).mockResolvedValue({
      handle: "sam", email: "s@example.com", role: "admin", workspace: "demo",
    });
    wrap(<OperatorRunPage />);
    expect(await screen.findByRole("heading", { name: "Not found" })).toBeTruthy();
    expect(calls).toHaveLength(0);
  });

  it("drill_down_links_open_the_operator_page", () => {
    const r = { ...run, access: "none" } as unknown as RunSummary;
    wrap(<RunsTable runs={[r]} hrefFor={(x) => `/operator/acme/runs/${encodeURIComponent(x.ref)}`} />);
    expect(screen.getByRole("link", { name: "csv_export" }).getAttribute("href")).toBe("/operator/acme/runs/pat%2Fcsv_export");
  });
});
