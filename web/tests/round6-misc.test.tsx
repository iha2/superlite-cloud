// PR #10 round 6: shared-with-me by summary field, webhook last delivery after reload, README, repo identity.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup, within } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { themes } from "../astryx-themes";
import type { Repo, RunSummary } from "@/lib/types";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/runs",
  useParams: () => ({}),
}));
// jsdom has no dialog methods.
HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) { this.setAttribute("open", ""); };
HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) { this.removeAttribute("open"); };

const me = vi.fn();
vi.mock("@/lib/api", () => ({ api: { me: () => me() } }));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
let data: RunSummary[] = [];
vi.mock("@/lib/sse", () => ({ useRuns: () => ({ runs: data, live: true, refresh: () => {} }) }));
vi.mock("@/lib/apiWorkspace", () => ({
  wsApi: {
    repos: vi.fn(), checkRepo: vi.fn(), addRepo: vi.fn(), recheckRepo: vi.fn(), removeRepo: vi.fn(),
    webhooks: vi.fn(), addWebhook: vi.fn(), testWebhook: vi.fn(), removeWebhook: vi.fn(),
  },
}));

import { wsApi } from "@/lib/apiWorkspace";
import { Webhooks } from "@/components/Webhooks";
import RunsPage from "@/app/runs/page";
import Repos from "@/app/repos/page";

const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
const row = (o: Partial<RunSummary>): RunSummary => ({
  id: "r1", name: "a", ref: "sam/a", owner_handle: "sam", started_by: "sam", repo: "acme/web", agent: "claude",
  status: "done", step: "", doing: "", created: "", updated: "", access: "owner", shared_with_me: false, ...o,
});

beforeEach(() => {
  vi.clearAllMocks();
  data = [];
});
afterEach(cleanup);

describe("c4896747743 Shared with me follows the summary field", () => {
  it("an admin (access owner everywhere) sees only runs with shared_with_me", async () => {
    me.mockResolvedValue({ handle: "chris", email: "c@x.io", role: "admin", workspace: "demo" });
    data = [
      row({ id: "1", ref: "sam/a", access: "owner", shared_with_me: true }),
      row({ id: "2", ref: "sam/b", name: "b", access: "owner", shared_with_me: false }),
      row({ id: "3", ref: "sam/c", name: "c", access: "edit", shared_with_me: false }),
      row({ id: "4", ref: "sam/d", name: "d", access: "owner", shared_with_me: true }),
    ];
    wrap(<RunsPage />);
    await screen.findAllByRole("button", { name: /Shared with me/ });
    const labels = screen.getAllByRole("button").map((t) => t.textContent ?? "");
    expect(labels.some((t) => t.includes("Shared with me (2)"))).toBe(true);
  });
});

describe("c4896747879 webhooks show the last delivery after a reload", () => {
  it("renders last_status and last_at from the list, and never when null", async () => {
    const at = new Date(Date.now() - 5 * 60_000).toISOString();
    w.webhooks.mockResolvedValue([
      { id: "wh_1", url: "https://a.example/hook", events: ["done"], last_status: 200, last_at: at },
      { id: "wh_2", url: "https://b.example/hook", events: ["done"], last_status: null, last_at: null },
    ]);
    wrap(<Webhooks />);
    expect(await screen.findByText(/200.*5m ago/)).toBeTruthy();
    expect(screen.getByText("never")).toBeTruthy();
  });
});

describe("c4896747906 web/README.md", () => {
  it("points at the two-server setup and the Python front door on 8787", () => {
    const md = readFileSync(join(process.cwd(), "README.md"), "utf8");
    expect(md).toMatch(/localhost:8787/);
    expect(md).toMatch(/two[- ]server|both halves|root README|\.\.\/README\.md/i);
    expect(md).not.toMatch(/Open \[http:\/\/localhost:3000\]/);
  });
});

describe("c4896747700 repos with one owner/name on two hosts", () => {
  const repo = (o: Partial<Repo>): Repo => ({
    url: "https://github.com/acme/app", name: "acme/app", default_branch: "main", live_runs: 0, last_run: null,
    read: true, push: true, error: null, ...o,
  });
  it("Recheck and Remove act on the clicked row's url, links carry it", async () => {
    me.mockResolvedValue({ handle: "chris", email: "c@x.io", role: "admin", workspace: "demo" });
    w.repos.mockResolvedValue([
      repo({ url: "https://github.com/acme/app" }),
      repo({ url: "https://gitlab.example.com/acme/app" }),
    ]);
    w.recheckRepo.mockResolvedValue({});
    w.removeRepo.mockResolvedValue({});
    wrap(<Repos />);
    const links = await screen.findAllByRole("link", { name: "acme/app" });
    expect(links.map((l) => l.getAttribute("href"))).toEqual([
      "/repos/acme/app?url=https%3A%2F%2Fgithub.com%2Facme%2Fapp",
      "/repos/acme/app?url=https%3A%2F%2Fgitlab.example.com%2Facme%2Fapp",
    ]);
    fireEvent.click(screen.getAllByRole("button", { name: "Recheck" })[1]);
    await waitFor(() => expect(w.recheckRepo).toHaveBeenCalledWith("https://gitlab.example.com/acme/app"));
    fireEvent.click(screen.getAllByRole("button", { name: "Remove" })[1]);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(w.removeRepo).toHaveBeenCalledWith("https://gitlab.example.com/acme/app"));
  });
});
