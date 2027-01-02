// UI audit G13, G14: change a share's level in place, say that giving clears shares, pick a teammate.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, fireEvent, cleanup, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace: vi.fn() }) }));
vi.mock("@/lib/api", () => ({ api: { share: vi.fn(), unshare: vi.fn() } }));
vi.mock("@/lib/apiRuns", () => ({ runsApi: { give: vi.fn(), teammates: vi.fn() } }));

import { GiveDialog } from "@/components/GiveDialog";
import { SharingPanel } from "@/components/SharingPanel";
import { api } from "@/lib/api";
import { runsApi } from "@/lib/apiRuns";

const m = (f: unknown) => f as ReturnType<typeof vi.fn<(...a: unknown[]) => unknown>>;
const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
const onChange = vi.fn();
const panel = (ref = "me/run") =>
  wrap(<SharingPanel runRef={ref} shares={[{ handle: "pat", level: "view" }]} onChange={onChange} />);
const chooseEdit = async () => {
  fireEvent.click(screen.getByRole("combobox", { name: "Level for pat" }));
  fireEvent.click(await screen.findByRole("option", { name: "edit" }));
};
const openGive = async () => {
  wrap(<GiveDialog runRef="me/run" onDone={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "Give…" }));
  return (await screen.findByLabelText("Give to")) as HTMLInputElement;
};

beforeEach(() => {
  vi.clearAllMocks();
  m(api.share).mockResolvedValue({});
  m(runsApi.give).mockResolvedValue({});
  m(runsApi.teammates).mockResolvedValue(["chris", "me", "pat"]);
  const d = HTMLDialogElement.prototype as Partial<HTMLDialogElement>;
  d.showModal ??= function (this: HTMLDialogElement) { this.setAttribute("open", ""); };
  d.close ??= function (this: HTMLDialogElement) { this.removeAttribute("open"); };
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("change level (G13)", () => {
  it("saves the new level and reloads", async () => {
    panel();
    await chooseEdit();
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(api.share).toHaveBeenCalledWith("me/run", "pat", "edit");
  });

  it("shows the refusal and keeps the old level", async () => {
    m(api.share).mockResolvedValue({ error: "not allowed" });
    panel();
    await chooseEdit();
    expect(await screen.findByText("not allowed")).toBeTruthy();
    expect(screen.getByRole("combobox", { name: "Level for pat" }).textContent).toContain("view");
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe("give says shares go (G14)", () => {
  it("warns that everyone shared with loses access", async () => {
    await openGive();
    expect(screen.getByText(/Everyone it is shared with loses access\./)).toBeTruthy();
  });
});

describe("pick a teammate", () => {
  it("fills Handle from a suggestion, without the owner", async () => {
    panel();
    fireEvent.click(await screen.findByRole("button", { name: "chris" }));
    expect((screen.getByLabelText("Handle") as HTMLInputElement).value).toBe("chris");
    expect(screen.queryByRole("button", { name: "me" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add as viewer" }));
    await waitFor(() => expect(api.share).toHaveBeenCalledWith("me/run", "chris", "view"));
  });

  it("fills Give to from a suggestion, without the owner", async () => {
    const input = await openGive();
    fireEvent.click(await screen.findByRole("button", { name: "pat" }));
    expect(input.value).toBe("pat");
    expect(screen.queryByRole("button", { name: "me" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Give run" }));
    await waitFor(() => expect(runsApi.give).toHaveBeenCalledWith("me/run", "pat"));
  });

  it("narrows suggestions to what is typed", async () => {
    panel();
    await screen.findByRole("button", { name: "chris" });
    fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "ch" } });
    expect(screen.getByRole("button", { name: "chris" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "zz" } });
    expect(screen.queryByRole("button", { name: "chris" })).toBeNull();
  });

  it("leaves the list unfiltered for a bare run id", async () => {
    panel("t_1");
    expect(await screen.findByRole("button", { name: "me" })).toBeTruthy();
  });

  it("leaves out the given owner and the people already shared with, for a bare run id", async () => {
    wrap(<SharingPanel runRef="t_1" owner="me" shares={[{ handle: "pat", level: "view" }]} onChange={onChange} />);
    await screen.findByRole("button", { name: "chris" });
    expect(screen.queryByRole("button", { name: "me" })).toBeNull();
    expect(screen.queryByRole("button", { name: "pat" })).toBeNull();
  });

  it("Give leaves out the given owner for a bare run id", async () => {
    wrap(<GiveDialog runRef="t_1" owner="me" onDone={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Give…" }));
    await screen.findByRole("button", { name: "chris" });
    expect(screen.queryByRole("button", { name: "me" })).toBeNull();
  });

  it.each([
    ["a failed load", () => m(runsApi.teammates).mockRejectedValue(new Error("down"))],
    ["an empty load", () => m(runsApi.teammates).mockResolvedValue([])],
    ["no teammates call", () => { (runsApi as { teammates?: unknown }).teammates = undefined; }],
  ])("keeps a working text field after %s", async (_name, arrange) => {
    const saved = runsApi.teammates;
    arrange();
    panel();
    fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "a@b.co" } });
    fireEvent.click(screen.getByRole("button", { name: "Add as viewer" }));
    await waitFor(() => expect(api.share).toHaveBeenCalledWith("me/run", "a@b.co", "view"));
    expect(screen.queryByRole("button", { name: "chris" })).toBeNull();
    (runsApi as { teammates: unknown }).teammates = saved;
  });
});

describe("runsApi.teammates", () => {
  it("reads the list and turns any failure into an empty one", async () => {
    const real = (await vi.importActual<typeof import("@/lib/apiRuns")>("@/lib/apiRuns")).runsApi;
    const fetch = vi.fn(async (_url: string) => new Response('["chris","pat"]'));
    vi.stubGlobal("fetch", fetch);
    expect(await real.teammates()).toEqual(["chris", "pat"]);
    expect(fetch.mock.calls[0][0]).toBe("/web/api/teammates");
    for (const bad of [async () => new Response("{}"), async () => new Response("[]", { status: 500 }), async () => { throw new TypeError("x"); }]) {
      vi.stubGlobal("fetch", vi.fn(bad));
      expect(await real.teammates()).toEqual([]);
    }
  });
});

describe("one change at a time", () => {
  it("a removal waits for a level change under way, which would bring the share back", async () => {
    let saved: (v: unknown) => void = () => {};
    m(api.share).mockImplementationOnce(() => new Promise((r) => (saved = r)));
    m(api.unshare).mockResolvedValue({});
    panel();
    await chooseEdit();
    await waitFor(() => expect(api.share).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "Remove pat" }));
    await new Promise((r) => setTimeout(r, 20));
    expect(api.unshare).not.toHaveBeenCalled();
    saved({});
    await waitFor(() => expect(api.unshare).toHaveBeenCalledWith("me/run", "pat"));
  });

  it("a later success does not wipe why an earlier change was refused", async () => {
    let refuse: (v: unknown) => void = () => {};
    m(api.share).mockImplementationOnce(() => new Promise((r) => (refuse = r)));
    m(api.unshare).mockResolvedValue({});
    panel();
    await chooseEdit();
    await waitFor(() => expect(api.share).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "Remove pat" }));
    refuse({ error: "not allowed" });
    await waitFor(() => expect(onChange).toHaveBeenCalled());
    expect(screen.getByText("not allowed")).toBeTruthy();
  });
});
