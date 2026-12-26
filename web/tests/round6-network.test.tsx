// PR #10 round 6: a rejected fetch must come back as an {error} result so no busy flag sticks.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunDetail } from "@/lib/types";

// Under a full-suite run (one jsdom worker per file) the default 1 s waitFor/findBy window is too tight.
// Every wait here is on a concrete element or call, so a generous ceiling costs nothing when it passes.
configure({ asyncUtilTimeout: 20000 });
vi.setConfig({ testTimeout: 30000 });

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: (...a: unknown[]) => push(...a), replace: (...a: unknown[]) => push(...a) }),
  useParams: () => ({ ref: ["chris", "csv_export"] }),
  usePathname: () => "/runs",
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
  WithMe: ({ children }: { children: (me: unknown) => React.ReactNode }) =>
    children({ handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo" }),
}));
vi.mock("@/lib/sse", () => ({ useRunFeed: () => ({ events: [], open: true }) }));

import NewRun from "@/app/runs/new/page";
import Settings from "@/app/settings/page";
import { DeleteWorkspaceDialog, RemoveMemberDialog } from "@/components/ConfirmDialogs";
import { GiveDialog } from "@/components/GiveDialog";
import { RunView } from "@/components/RunView";
import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";
import { wsApi } from "@/lib/apiWorkspace";
import { opApi } from "@/lib/apiOperator";
import { factoryApi } from "@/lib/apiFactory";
import { opRunClient } from "@/lib/runClient";

const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
const NET = "request failed (network error)";
const me = { handle: "chris", email: "chris@example.com", role: "admin", workspace: "demo" };
const run: RunDetail = {
  id: "1", name: "csv_export", ref: "chris/csv_export", owner_handle: "chris", started_by: "chris",
  repo: "app", agent: "claude", status: "done", step: "", doing: "", created: "", updated: "",
  access: "owner", shared_with_me: false, shares: [],
};

// Reject the first `n` requests whose "METHOD url" matches `pattern`; everything else answers from `ok`.
let failures: { pattern: RegExp; left: number }[] = [];
let calls: string[] = [];
const ok = (key: string): unknown => {
  if (key === "GET /web/api/me") return me;
  if (key === "GET /web/api/repos") return [{ url: "https://github.com/a/b", name: "a/b", default_branch: "main", live_runs: 0, last_run: null, read: true, push: true, error: null }];
  if (key === "PUT /web/api/me/email") return me;
  if (key === "POST /web/api/runs") return { ref: "chris/new" };
  if (key === "POST /web/api/runs/check") return { base: "main", problems: [] };
  if (key.startsWith("POST /web/api/runs/") && key.endsWith("/give")) return { ref: "pat/csv_export" };
  if (key === "GET /web/api/runs/chris%2Fcsv_export") return run;
  if (key === "GET /web/api/runs/chris%2Fcsv_export/plan") return { plans: [] };
  return {};
};
beforeEach(() => {
  vi.clearAllMocks();
  failures = [];
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const key = `${init?.method ?? "GET"} ${url}`;
    calls.push(key);
    const f = failures.find((x) => x.pattern.test(key) && x.left > 0);
    if (f) {
      f.left -= 1;
      throw new TypeError("Failed to fetch");
    }
    return new Response(JSON.stringify(ok(key)));
  }));
  const d = HTMLDialogElement.prototype as Partial<HTMLDialogElement>;
  d.showModal ??= function (this: HTMLDialogElement) { this.setAttribute("open", ""); };
  d.close ??= function (this: HTMLDialogElement) { this.removeAttribute("open"); };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
// Astryx Button swallows clicks until its clickAction transition has settled (aria-busy), which is a tick
// after the error text is already on screen. Wait for the button to be idle instead of racing it.
const clickWhenIdle = async (name: string) => {
  const b = await waitFor(() => {
    const el = screen.getByRole("button", { name });
    expect(el.getAttribute("aria-busy")).toBeNull();
    expect(el.getAttribute("aria-disabled")).toBeNull();
    return el;
  });
  fireEvent.click(b);
};
const failOnce = (pattern: RegExp) => failures.push({ pattern, left: 1 });
const count = (re: RegExp) => calls.filter((c) => re.test(c)).length;

describe("round 6: lib helpers turn a rejected fetch into an error result", () => {
  it("every shared client resolves with {error} when fetch rejects", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    expect(await api.setEmail("a@b.c")).toEqual({ error: NET });
    expect(await api.approve("x")).toEqual({ error: NET });
    expect(await api.me()).toBeNull();
    expect(await api.runs("team")).toEqual([]);
    expect(await runsApi.create({ repo: "r", base: "b", agent: "claude", orchestrator: "ai", prompt: "p" })).toEqual({ error: NET });
    expect(await runsApi.give("x", "pat")).toEqual({ error: NET });
    expect(await runsApi.remove("x")).toEqual({ error: NET });
    expect(await wsApi.removeRepo("x")).toEqual({ error: NET });
    expect(await opApi.deleteWorkspace("w", "n")).toEqual({ error: NET });
    expect(await opApi.removeMember("w", "m")).toEqual({ error: NET });
    expect(await factoryApi.removeToken("a")).toEqual({ error: NET });
    expect(await opRunClient("w").remove("x")).toEqual({ error: NET });
    expect(await opRunClient("w").approve("x")).toEqual({ error: NET });
  });
});

describe("round 6: stuck buttons recover after a network rejection", () => {
  it("c4896747717 Start run shows the error and can retry", async () => {
    failOnce(/^POST \/web\/api\/runs$/);
    wrap(<NewRun />);
    await waitFor(() => expect((screen.getByLabelText(/base branch/i) as HTMLInputElement).value).toBe("main"));
    fireEvent.change(screen.getByLabelText(/prompt/i), { target: { value: "Go" } });
    await clickWhenIdle("Start run");
    expect(await screen.findByText(NET)).toBeTruthy();
    await clickWhenIdle("Start run");
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs/chris%2Fnew"));
    expect(count(/^POST \/web\/api\/runs$/)).toBe(2);
  });

  it("c4896747754 Save email shows the error and can retry", async () => {
    failOnce(/^PUT \/web\/api\/me\/email$/);
    wrap(<Settings />);
    fireEvent.click(await screen.findByRole("tab", { name: "Account" }));
    fireEvent.click(await screen.findByRole("button", { name: "Save email" }));
    expect(await screen.findByText(NET)).toBeTruthy();
    await clickWhenIdle("Save email");
    expect(await screen.findByText("Email saved")).toBeTruthy();
    expect(count(/^PUT \/web\/api\/me\/email$/)).toBe(2);
  });

  it("c4896747771 Delete workspace reports the error and can retry", async () => {
    failOnce(/^DELETE \/web\/api\/operator\/workspaces\/w_1$/);
    const onError = vi.fn();
    const onDone = vi.fn();
    const Host = () => {
      const [open, setOpen] = React.useState(true);
      return <DeleteWorkspaceDialog wid="w_1" name="acme" open={open} onClose={() => setOpen(false)} onDone={onDone} onError={onError} />;
    };
    const { rerender } = wrap(<Host />);
    fireEvent.change(await screen.findByLabelText(/type acme/i), { target: { value: "acme" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(onError).toHaveBeenCalledWith(NET));
    // the same mounted dialog, reopened: Delete must work again
    rerender(<Theme theme={themes.neutral}><DeleteWorkspaceDialog wid="w_1" name="acme" open onClose={() => {}} onDone={onDone} onError={onError} /></Theme>);
    fireEvent.change(await screen.findByLabelText(/type acme/i), { target: { value: "acme" } });
    await clickWhenIdle("Delete");
    await waitFor(() => expect(onDone).toHaveBeenCalled());
  });

  it("c4896747784 Remove member reports the error and can retry", async () => {
    failOnce(/^DELETE \/web\/api\/operator\/workspaces\/w_1\/members\/m_1$/);
    const onDone = vi.fn();
    wrap(<RemoveMemberDialog wid="w_1" member={{ id: "m_1", handle: "lee" }} onClose={() => {}} onDone={onDone} />);
    fireEvent.click(await screen.findByRole("button", { name: "Confirm remove" }));
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(NET));
    await clickWhenIdle("Confirm remove");
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(2));
    expect(onDone).toHaveBeenLastCalledWith(undefined);
  });

  it("c4896747839 Give shows the error and can retry", async () => {
    failOnce(/\/give$/);
    const onDone = vi.fn();
    wrap(<GiveDialog runRef="chris/csv_export" onDone={onDone} />);
    fireEvent.click(screen.getByRole("button", { name: "Give…" }));
    fireEvent.change(await screen.findByLabelText("Give to"), { target: { value: "pat" } });
    fireEvent.click(screen.getByRole("button", { name: "Give run" }));
    expect(await screen.findByText(NET)).toBeTruthy();
    await clickWhenIdle("Give run");
    await waitFor(() => expect(onDone).toHaveBeenCalledWith("pat/csv_export"));
  });

  it("c4896747852 Delete run shows the error and can retry", async () => {
    failOnce(/^DELETE \/web\/api\/runs\/chris%2Fcsv_export$/);
    wrap(<RunView />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete run" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect(await screen.findByText(NET)).toBeTruthy();
    await clickWhenIdle("Delete");
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs"));
  });
});
import * as React from "react";
