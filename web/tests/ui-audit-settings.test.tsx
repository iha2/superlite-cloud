import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

vi.mock("@/lib/apiWorkspace", () => ({
  wsApi: { providerKeys: vi.fn(), webhooks: vi.fn(), addWebhook: vi.fn(), testWebhook: vi.fn(), removeWebhook: vi.fn(), saveProviderKey: vi.fn(), removeProviderKey: vi.fn() },
}));

import { wsApi } from "@/lib/apiWorkspace";
import { ModelKeys } from "@/components/ModelKeys";
import { Webhooks } from "@/components/Webhooks";

const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
const hook = { id: "wh_1", url: "https://example.com/h", events: ["done"], last_status: null, last_at: null };
const off = (name: string) => {
  const b = screen.getByRole("button", { name }) as HTMLButtonElement;
  return b.disabled || b.getAttribute("aria-disabled") === "true";
};

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.setAttribute("open", "");
  };
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.removeAttribute("open");
  };
  w.webhooks.mockResolvedValue([hook]);
});

// First: a hung action in a later test holds back every later transition.
describe("one key change at a time", () => {
  it("a removal waits for a replacement being tested", async () => {
    let saved: (v: unknown) => void = () => {};
    w.saveProviderKey.mockImplementationOnce(() => new Promise((r) => (saved = r)));
    w.removeProviderKey.mockResolvedValue({});
    w.providerKeys.mockResolvedValue([{ provider: "anthropic", label: "Anthropic", used_by: ["claude"], masked: "****a1b2", tested_at: null }]);
    wrap(<ModelKeys isAdmin />);
    fireEvent.change(await screen.findByLabelText("Anthropic key"), { target: { value: "sk-new" } });
    fireEvent.click(screen.getByRole("button", { name: "Replace Anthropic" }));
    await waitFor(() => expect(w.saveProviderKey).toHaveBeenCalledWith("anthropic", "sk-new"));
    fireEvent.click(screen.getByRole("button", { name: "Remove Anthropic" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm remove" }));
    await new Promise((r) => setTimeout(r, 20));
    expect(w.removeProviderKey).not.toHaveBeenCalled();
    saved({});
    await waitFor(() => expect(w.removeProviderKey).toHaveBeenCalledWith("anthropic"));
  });
});

describe("webhooks", () => {
  it("webhook remove confirms", async () => {
    w.removeWebhook.mockResolvedValue({});
    wrap(<Webhooks />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(w.removeWebhook).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(w.removeWebhook).toHaveBeenCalledWith("wh_1"));
    expect(w.removeWebhook).toHaveBeenCalledTimes(1);
  });

  it('test 0 reads "test failed: no answer"', async () => {
    w.testWebhook.mockResolvedValue({ status: 0 });
    wrap(<Webhooks />);
    fireEvent.click(await screen.findByRole("button", { name: "Test" }));
    expect(await screen.findByText("test failed: no answer")).toBeTruthy();
    expect(screen.queryByText("test 0")).toBeNull();
  });

  it("Add is disabled without a secret, and the field says it is required", () => {
    wrap(<Webhooks />);
    fireEvent.change(screen.getByLabelText(/webhook url/i), { target: { value: "https://example.com/h" } });
    expect(off("Add webhook")).toBe(true);
    const secret = screen.getByLabelText(/secret/i);
    expect(secret.getAttribute("aria-required")).toBe("true");
    expect(screen.getByText("Required")).toBeTruthy();
    fireEvent.change(secret, { target: { value: "s" } });
    expect(off("Add webhook")).toBe(false);
  });

  it("wraps the table for narrow screens", async () => {
    wrap(<Webhooks />);
    expect((await screen.findByRole("table")).closest("div[data-wide]")).toBeTruthy();
  });
});

describe("confirms while another action runs", () => {
  const hung = () => new Promise<never>(() => {});

  it("webhook remove opens during a test", async () => {
    w.testWebhook.mockReturnValue(hung());
    wrap(<Webhooks />);
    fireEvent.click(await screen.findByRole("button", { name: "Test" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(screen.queryByRole("button", { name: "Confirm remove" })).not.toBeNull();
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("model key remove opens during a save", async () => {
    w.providerKeys.mockResolvedValue([
      { provider: "anthropic", label: "Anthropic", used_by: ["claude"], masked: "****a1b2", tested_at: null },
    ]);
    w.saveProviderKey.mockReturnValue(hung());
    wrap(<ModelKeys isAdmin />);
    fireEvent.change(await screen.findByLabelText("Anthropic key"), { target: { value: "k" } });
    fireEvent.click(screen.getByRole("button", { name: "Replace Anthropic" }));
    fireEvent.click(screen.getByRole("button", { name: "Remove Anthropic" }));
    expect(screen.getByRole("dialog")).toBeTruthy();
  });
});

describe("model keys", () => {
  it("key tested time", async () => {
    w.providerKeys.mockResolvedValue([
      { provider: "anthropic", label: "Anthropic", used_by: ["claude"], masked: "****a1b2", tested_at: "2026-12-09T10:00:00Z" },
      { provider: "openai", label: "OpenAI", used_by: ["codex"], masked: null, tested_at: null },
    ]);
    wrap(<ModelKeys isAdmin />);
    await screen.findByText("****a1b2");
    expect(screen.getAllByText(/^tested/)).toHaveLength(1);
    expect(document.querySelector("time")).toBeTruthy();
  });
});

describe("webhook results", () => {
  it("says why a test was refused", async () => {
    w.testWebhook.mockResolvedValue({ status: 0, error: "host does not resolve" });
    wrap(<Webhooks />);
    fireEvent.click(await screen.findByRole("button", { name: "Test" }));
    expect(await screen.findByText("test failed: host does not resolve")).toBeTruthy();
  });

  it("the client passes the reason on", async () => {
    const real = await vi.importActual<typeof import("@/lib/apiWorkspace")>("@/lib/apiWorkspace");
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ error: "host does not resolve" }, { status: 400 })));
    expect(await real.wsApi.testWebhook("wh_1")).toEqual({ status: 0, error: "host does not resolve" });
    vi.unstubAllGlobals();
  });

  it("a delivery without an answer is not never", async () => {
    w.webhooks.mockResolvedValue([{ ...hook, last_at: new Date(Date.now() - 120_000).toISOString() }]);
    wrap(<Webhooks />);
    expect(await screen.findByText(/^no answer · /)).toBeTruthy();
    expect(screen.queryByText("never")).toBeNull();
  });
});
