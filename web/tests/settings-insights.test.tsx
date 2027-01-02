import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), setEmail: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings",
}));
vi.mock("@/lib/apiWorkspace", () => ({
  wsApi: {
    providerKeys: vi.fn(),
    saveProviderKey: vi.fn(),
    removeProviderKey: vi.fn(),
    webhooks: vi.fn(),
    addWebhook: vi.fn(),
    testWebhook: vi.fn(),
    removeWebhook: vi.fn(),
    lessons: vi.fn(),
    approveLesson: vi.fn(),
    withdrawLesson: vi.fn(),
    stats: vi.fn(),
  },
}));

vi.mock("@/lib/apiAnalytics", () => ({
  analyticsApi: {
    query: vi.fn(),
    csvUrl: vi.fn(),
    curl: vi.fn(),
  },
}));

import { api } from "@/lib/api";
import { analyticsApi } from "@/lib/apiAnalytics";
import { wsApi } from "@/lib/apiWorkspace";
import { ThemeModeProvider } from "@/components/ThemeMode";
import Settings from "@/app/settings/page";
import Insights from "@/app/insights/page";

const me = (api as unknown as { me: ReturnType<typeof vi.fn> }).me;
const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const an = analyticsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) =>
  render(
    <Theme theme={themes.neutral}>
      <ThemeModeProvider>{n}</ThemeModeProvider>
    </Theme>,
  );
const chris = { handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo", workspace_id: "w_demo" };
const pat = { handle: "pat", email: "pat@example.com", role: "member", workspace: "demo", workspace_id: "w_demo" };
const keys = [
  { provider: "anthropic", label: "Anthropic", used_by: ["claude"], masked: "****a1b2", tested_at: "2026-12-09T10:00:00Z" },
  { provider: "openai", label: "OpenAI", used_by: ["codex"], masked: null, tested_at: null },
];
const hook = {
  id: "wh_1", url: "https://hooks.slack.com/services/T01", events: ["waiting", "done", "failed"],
  last_status: 200, last_at: "2026-12-11T09:00:00Z",
};
const stats = {
  runs: 0, done: 0, failed: 0, cancelled: 0, median_min: 0, cost_usd: 0,
  by_agent: [],
  by_tier: [{ tier: "haiku", tasks: 88, first_pass: 0.91, avg_min: 1.9 }],
};
const grp = (key: string, o: Record<string, unknown> = {}) => ({
  key, runs: 0, done: 0, failed: 0, cancelled: 0, done_rate: 0, total_min: 0, human_wait_min: 0,
  cost_usd: null, tokens_in: 0, tokens_out: 0, pushed: 0, ...o,
});
const byAgent = [
  grp("claude", { runs: 30, done: 26, failed: 3, cancelled: 1, total_min: 310, cost_usd: 31 }),
  grp("codex", { runs: 12, done: 9, failed: 1, cancelled: 2, total_min: 150, cost_usd: null }),
];
const byPerson = [grp("pat", { runs: 5, done: 4, done_rate: 0.8, total_min: 52, pushed: 3, removed: true })];
const byRepo = [grp("acme/web", { runs: 7, done: 6 })];
const lessons = [
  { id: "l_1", text: "Run the Podman override when testing compose", state: "pending", from_run: "chris/login_fix", by: null, at: "2026-12-09T10:00:00Z" },
];

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  me.mockResolvedValue(chris);
  w.providerKeys.mockResolvedValue(keys);
  w.webhooks.mockResolvedValue([hook]);
  w.stats.mockResolvedValue(stats);
  w.lessons.mockResolvedValue(lessons);
  an.query.mockImplementation(async (p: { group_by: string }) => ({
    groups: p.group_by === "agent" ? byAgent : p.group_by === "person" ? byPerson : byRepo,
  }));
  an.csvUrl.mockImplementation((p: { group_by?: string }) => `/web/api/analytics?group_by=${p.group_by}&format=csv`);
  an.curl.mockImplementation((p: { group_by?: string }) => `curl -H "Authorization: Bearer $SUPERLITE_CLOUD_TOKEN" "http://x/api/analytics?group_by=${p.group_by}"`);
});

const openTab = async (name: string) => fireEvent.click(await screen.findByRole("tab", { name }));

describe("settings", () => {
  it("settings_tabs", async () => {
    wrap(<Settings />);
    for (const t of ["Appearance", "Account", "Model keys", "Webhooks"]) {
      expect(await screen.findByRole("tab", { name: t })).toBeTruthy();
    }
    cleanup();
    me.mockResolvedValue(pat);
    wrap(<Settings />);
    await screen.findByRole("tab", { name: "Model keys" });
    expect(screen.queryByRole("tab", { name: "Webhooks" })).toBeNull();
  });

  it("account_email_saves", async () => {
    const setEmail = (api as unknown as { setEmail: ReturnType<typeof vi.fn> }).setEmail;
    setEmail.mockResolvedValueOnce({ error: "enter a valid email address" });
    wrap(<Settings />);
    await openTab("Account");
    const box = (await screen.findByLabelText("Email")) as HTMLInputElement;
    expect(box.value).toBe("chris@example.com");
    fireEvent.change(box, { target: { value: "nope" } });
    fireEvent.click(screen.getByRole("button", { name: "Save email" }));
    expect(await screen.findByText("enter a valid email address")).toBeTruthy();
    setEmail.mockResolvedValueOnce({ me: { ...chris, email: "chris@new.example.com" } });
    fireEvent.change(box, { target: { value: " chris@new.example.com " } });
    fireEvent.click(screen.getByRole("button", { name: "Save email" }));
    await waitFor(() => expect(setEmail).toHaveBeenLastCalledWith("chris@new.example.com"));
    expect(await screen.findByText("Email saved")).toBeTruthy();
    expect((screen.getByLabelText("Email") as HTMLInputElement).value).toBe("chris@new.example.com");
    expect(screen.queryByText("enter a valid email address")).toBeNull();
  });

  it("keys_admin_edit", async () => {
    w.saveProviderKey.mockResolvedValue({ error: "key rejected: 401" });
    wrap(<Settings />);
    await openTab("Model keys");
    expect(await screen.findByText("****a1b2")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Replace Anthropic/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Add OpenAI/ })).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/openai key/i), { target: { value: "bad-key" } });
    fireEvent.click(screen.getByRole("button", { name: /Add OpenAI/ }));
    await waitFor(() => expect(w.saveProviderKey).toHaveBeenCalledWith("openai", "bad-key"));
    expect(await screen.findByText("key rejected: 401")).toBeTruthy();
  });

  it("keys_admin_remove", async () => {
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    };
    w.removeProviderKey.mockResolvedValue({});
    wrap(<Settings />);
    await openTab("Model keys");
    await screen.findByText("****a1b2");
    expect(screen.getAllByRole("button", { name: /^Remove / })).toHaveLength(1);
    expect(screen.getByText("not set \u00b7 runs use the factory token")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove Anthropic" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(w.removeProviderKey).toHaveBeenCalledWith("anthropic"));
  });

  it("keys_member_no_remove", async () => {
    me.mockResolvedValue(pat);
    wrap(<Settings />);
    await openTab("Model keys");
    await screen.findByText("set");
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
  });

  it("key_input_cleared", async () => {
    wrap(<Settings />);
    await openTab("Model keys");
    const input = await screen.findByLabelText(/openai key/i);
    for (const res of [{ error: "key rejected: 401" }, {}]) {
      w.saveProviderKey.mockResolvedValueOnce(res);
      fireEvent.change(input, { target: { value: "sk-secret" } });
      expect((input as HTMLInputElement).value).toBe("sk-secret");
      fireEvent.click(screen.getByRole("button", { name: /Add OpenAI/ }));
      await waitFor(() => expect((input as HTMLInputElement).value).toBe(""));
    }
    expect(document.body.textContent).not.toContain("sk-secret");
  });

  it("keys_member_readonly", async () => {
    me.mockResolvedValue(pat);
    wrap(<Settings />);
    await openTab("Model keys");
    expect(await screen.findByText("set")).toBeTruthy();
    expect(screen.getByText("not set")).toBeTruthy();
    expect(screen.queryByLabelText(/key/i)).toBeNull();
    expect(screen.queryByText("****a1b2")).toBeNull();
    expect(screen.queryByRole("button", { name: /Replace|Add/ })).toBeNull();
  });

  it("webhook_add_test_remove", async () => {
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    };
    w.addWebhook.mockResolvedValue({});
    w.testWebhook.mockResolvedValue({ status: 200 });
    w.removeWebhook.mockResolvedValue({});
    wrap(<Settings />);
    await openTab("Webhooks");
    await screen.findByText("https://hooks.slack.com/services/T01");
    fireEvent.change(screen.getByLabelText(/webhook url/i), { target: { value: "https://example.com/h" } });
    fireEvent.change(screen.getByLabelText(/secret/i), { target: { value: "s3cret" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "failed" }));
    fireEvent.click(screen.getByRole("button", { name: "Add webhook" }));
    await waitFor(() => expect(w.addWebhook).toHaveBeenCalledWith("https://example.com/h", "s3cret", ["done"]));
    fireEvent.click(screen.getByRole("button", { name: "Test" }));
    await waitFor(() => expect(w.testWebhook).toHaveBeenCalledWith("wh_1"));
    expect(await screen.findByText("test 200")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(w.removeWebhook).toHaveBeenCalledWith("wh_1"));
  });

  it("theme_and_account_kept", async () => {
    wrap(<Settings />);
    expect((await screen.findAllByText("Appearance")).length).toBeGreaterThan(0);
    expect(screen.getByRole("radio", { name: "Dark" })).toBeTruthy();
    await openTab("Account");
    expect(((await screen.findByLabelText("Email")) as HTMLInputElement).value).toBe("chris@example.com");
  });

  it("member_email_read_only", async () => {
    me.mockResolvedValue(pat);
    wrap(<Settings />);
    await openTab("Account");
    await screen.findByText("pat@example.com");
    expect(screen.queryByLabelText("Email")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save email" })).toBeNull();
  });

  it("tab_panels_exclusive", async () => {
    wrap(<Settings />);
    await screen.findByRole("radio", { name: "Dark" });
    expect(screen.queryByRole("heading", { name: "Account" })).toBeNull();
    expect(screen.queryByLabelText("Email")).toBeNull();
    await openTab("Account");
    await screen.findByLabelText("Email");
    expect(screen.getByRole("heading", { name: "Account" })).toBeTruthy();
    expect(screen.queryByRole("radio", { name: "Dark" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Appearance" })).toBeNull();
    expect(screen.getAllByRole("tabpanel")).toHaveLength(1);
    await openTab("Model keys");
    await screen.findByText("****a1b2");
    expect(screen.queryByLabelText("Email")).toBeNull();
    expect(screen.getAllByRole("tabpanel")).toHaveLength(1);
  });
});

describe("insights", () => {
  it("scopes every analytics request and export to an operator's workspace", async () => {
    me.mockResolvedValue({ ...chris, operator: true });
    wrap(<Insights />);
    await screen.findByRole("link", { name: "Download CSV" });
    expect(an.query).toHaveBeenCalledTimes(3);
    for (const [params] of an.query.mock.calls) expect(params.workspace).toBe("w_demo");
    expect(an.csvUrl).toHaveBeenLastCalledWith(expect.objectContaining({ workspace: "w_demo" }));
    expect(an.curl).toHaveBeenLastCalledWith(expect.objectContaining({ workspace: "w_demo" }), expect.any(String));
  });

  it("insights_stats", async () => {
    wrap(<Insights />);
    expect(await screen.findByText("42")).toBeTruthy();
    expect(screen.getAllByText("$31.00")).toHaveLength(2); // total and the claude row
    expect(screen.getAllByText("claude").length).toBeGreaterThan(0);
    expect(screen.getAllByText("\u2014").length).toBeGreaterThan(0);
    expect(screen.getByText("haiku")).toBeTruthy();
    expect(an.query).toHaveBeenCalledWith(expect.objectContaining({ group_by: "agent", from: expect.any(String), to: expect.any(String) }));
    expect(w.stats).toHaveBeenCalledWith("30d");
    fireEvent.click(screen.getByRole("combobox", { name: /range/i }));
    fireEvent.click(await screen.findByRole("option", { name: "Last 7 days" }));
    await waitFor(() => expect(w.stats).toHaveBeenCalledWith("7d"));
  });

  it("insights_people", async () => {
    wrap(<Insights />);
    expect(await screen.findByRole("heading", { name: "People" })).toBeTruthy();
    expect(await screen.findByText("pat (removed)")).toBeTruthy();
    expect(screen.getByText("80%")).toBeTruthy();
    expect(screen.getByText("52")).toBeTruthy();
  });

  it("insights_csv_and_curl", async () => {
    wrap(<Insights />);
    const link = await screen.findByRole("link", { name: "Download CSV" });
    expect(link.getAttribute("href")).toBe("/web/api/analytics?group_by=repo&format=csv");
    expect(screen.getByRole("heading", { name: "Pull this from a script" })).toBeTruthy();
    expect(screen.getByText(/Authorization: Bearer \$SUPERLITE_CLOUD_TOKEN/)).toBeTruthy();
    expect(screen.getByText(/\/api\/analytics\?group_by=repo/)).toBeTruthy();
    fireEvent.click(screen.getByRole("combobox", { name: /group by/i }));
    fireEvent.click(await screen.findByRole("option", { name: "Week" }));
    await waitFor(() => expect(an.query).toHaveBeenCalledWith(expect.objectContaining({ group_by: "week" })));
    await waitFor(() =>
      expect(screen.getByRole("link", { name: "Download CSV" }).getAttribute("href")).toContain("group_by=week"),
    );
  });

  it("approved_lesson_shows_approved_and_cannot_be_approved_again", async () => {
    w.lessons.mockResolvedValue([
      { ...lessons[0], id: "l_2", text: "Pin the base image", state: "approved" },
      { ...lessons[0], id: "l_3", text: "Old tip", state: "withdrawn" },
    ]);
    wrap(<Insights />);
    await screen.findByText(/Pin the base image/);
    expect(screen.getByText("approved")).toBeTruthy();
    expect(screen.getByText("withdrawn")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.getAllByRole("button", { name: "Withdraw" })).toHaveLength(1);
  });

  it("lessons_admin_actions", async () => {
    w.approveLesson.mockResolvedValue({});
    w.withdrawLesson.mockResolvedValue({});
    wrap(<Insights />);
    await screen.findByText(/Podman override/);
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(w.approveLesson).toHaveBeenCalledWith("l_1"));
    fireEvent.click(screen.getByRole("button", { name: "Withdraw" }));
    await waitFor(() => expect(w.withdrawLesson).toHaveBeenCalledWith("l_1"));
    cleanup();
    me.mockResolvedValue(pat);
    wrap(<Insights />);
    await screen.findByText(/Podman override/);
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Withdraw" })).toBeNull();
  });
});

describe("insights forbidden", () => {
  it("shows a clear message, not empty tables, when analytics returns 403", async () => {
    me.mockResolvedValue(pat);
    an.query.mockResolvedValue({ groups: [], error: "You do not have access to these analytics." });
    wrap(<Insights />);
    expect(await screen.findByText("You do not have access to these analytics.")).toBeTruthy();
    expect(screen.queryByText("No agent runs in this range")).toBeNull();
    expect(screen.queryByText("No runs in this range")).toBeNull();
  });
});
