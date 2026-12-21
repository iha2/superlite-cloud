import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail } from "@/lib/types";

vi.mock("next/navigation", () => ({
  useParams: () => ({ ref: ["chris", "login_fix"] }),
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/lib/api", () => ({
  api: { me: vi.fn(), run: vi.fn(), plans: vi.fn() },
}));
vi.mock("@/lib/sse", () => ({ useRunFeed: vi.fn() }));
vi.mock("@/lib/apiRuns", () => ({
  runsApi: { give: vi.fn(), files: vi.fn(async () => []), diff: vi.fn(async () => ""), bundleUrl: () => "" },
}));

import { api } from "@/lib/api";
import { useRunFeed } from "@/lib/sse";
import RunPage from "@/app/runs/[...ref]/page";

const base: RunDetail = {
  id: "1", name: "login_fix", ref: "chris/login_fix", owner_handle: "chris", started_by: "chris",
  repo: "app", agent: "claude", status: "running", step: "T1", doing: "editing",
  created: "", updated: "", access: "owner", shared_with_me: false, shares: [],
};
const m = <T,>(f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => T>>;

function setup(run: Partial<RunDetail>) {
  m(api.plans).mockResolvedValue([]);
  m(api.me).mockResolvedValue({ handle: "pat", email: "", role: "member", workspace: "demo" });
  m(api.run).mockResolvedValue({ ...base, ...run });
  m(useRunFeed).mockReturnValue({ events: [], open: true });
  return render(
    <Theme theme={themes.neutral}>
      <RunPage />
    </Theme>,
  );
}

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("run previews list", () => {
  it("lists previews with live and stopped badges", async () => {
    setup({
      previews: [
        { port: 3000, label: "web", url: "https://a-3000.p.test/", live: true },
        { port: 8080, label: "", url: "https://a-8080.p.test/", live: false },
        { port: 1, label: "x", url: "javascript:alert(1)", live: true },
      ],
    });
    const a = await screen.findByRole("link", { name: "https://a-3000.p.test/" });
    expect(a.getAttribute("target")).toBe("_blank");
    expect(a.getAttribute("rel")).toContain("noopener");
    expect(screen.getByText("Preview: 8080")).toBeTruthy();
    expect(screen.getAllByText("live").length).toBeGreaterThan(0);
    expect(screen.getAllByText("stopped").length).toBeGreaterThan(0);
    expect(screen.queryByRole("link", { name: /javascript/ })).toBeNull();
  });
  it("refetches the run when a preview event arrives", async () => {
    const view = setup({ previews: [] });
    await screen.findByText(/Started by/);
    expect(screen.queryByTestId("run-previews")).toBeNull();
    m(api.run).mockResolvedValue({
      ...base,
      previews: [{ port: 3000, label: "web", url: "https://a-3000.p.test/", live: true }],
    });
    m(useRunFeed).mockReturnValue({
      events: [{ id: 7, kind: "preview", data: { port: 3000, label: "web" }, at: "" }],
      open: true,
    });
    view.rerender(
      <Theme theme={themes.neutral}>
        <RunPage />
      </Theme>,
    );
    expect(await screen.findByRole("link", { name: "https://a-3000.p.test/" })).toBeTruthy();
  });
  it("renders nothing when empty or absent", async () => {
    for (const previews of [undefined, []]) {
      setup({ previews });
      await screen.findByText(/Started by/);
      expect(screen.queryByTestId("run-previews")).toBeNull();
      cleanup();
    }
  });
});
