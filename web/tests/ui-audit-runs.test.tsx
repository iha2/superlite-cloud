import { describe, expect, it, vi, afterEach } from "vitest";
import { render, screen, cleanup, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { RunSummary } from "@/lib/types";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

let narrow = false;
vi.mock("@astryxdesign/core/hooks", async (orig) => ({
  ...(await orig<typeof import("@astryxdesign/core/hooks")>()),
  useMediaQuery: () => narrow,
}));

import { RunsTable, relTime, statusVariant } from "@/components/RunsTable";

const mk = (o: Partial<RunSummary>): RunSummary => ({
  id: "r1", name: "docs_site", ref: "pat/docs_site", owner_handle: "pat", started_by: "pat", repo: "acme/web",
  agent: "codex", status: "running", step: "T2", doing: "editing files",
  created: new Date(Date.now() - 3 * 3600_000).toISOString(), updated: new Date().toISOString(),
  access: "owner", shared_with_me: false, ...o,
});
const wrap = (runs: RunSummary[]) =>
  render(
    <Theme theme={themes.neutral}>
      <RunsTable runs={runs} />
    </Theme>,
  );

afterEach(() => {
  cleanup();
  narrow = false;
});

describe("runs table audit", () => {
  it("agent and started columns", () => {
    const run = mk({});
    wrap([run]);
    expect(screen.getByRole("columnheader", { name: "Agent" })).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Started" })).toBeTruthy();
    expect(screen.getByText("codex")).toBeTruthy();
    expect(relTime(run.created)).toBe("3h ago");
    expect(screen.getByText("3h ago")).toBeTruthy();
  });

  it("Updated is wide enough for its header", () => {
    wrap([mk({})]);
    // 96px wrapped the header: the last column has a larger end padding.
    expect(screen.getByRole("columnheader", { name: "Updated" }).style.width).toBe("120px");
  });

  // F-T4-2: the table bled 32px into the page padding, and long names were cut mid-letter.
  it("the runs table does not bleed, and names end in an ellipsis", () => {
    const css = readFileSync(join(process.cwd(), "components/Cells.module.css"), "utf8");
    const scroll = css.match(/^\.scrollX \{[^}]*\}/m)![0];
    expect(scroll).toContain("--container-padding-inline-start: 0rem");
    expect(scroll).toContain("--container-padding-inline-end: 0rem");
    expect(css).toMatch(/^\.name a \{[^}]*display: inline;/m);
    expect(css).toMatch(/\.scrollX table \{[^}]*table-layout: auto !important;/);
  });

  it("agent and started are hidden below 640px", () => {
    narrow = true;
    wrap([mk({})]);
    for (const h of ["Agent", "Started", "Doing", "Updated"]) {
      expect(screen.queryByRole("columnheader", { name: h })).toBeNull();
    }
    expect(screen.getByRole("columnheader", { name: "Run" })).toBeTruthy();
  });

  it("doing falls back", () => {
    wrap([mk({ status: "waiting", doing: "" })]);
    // once in the status badge, once in Doing
    expect(screen.getAllByText("waiting").length).toBe(2);
  });

  it("long doing is one line with its full text as title", () => {
    const long = "Which database should I use? ".repeat(20).trim();
    wrap([mk({ status: "waiting", doing: long })]);
    const el = screen.getByTitle(long);
    expect(el.textContent).toBe(long);
    expect(el.className).toContain("name");
  });

  it("doing is shown as text, never as markup", () => {
    const evil = '<img src=x onerror=alert(1)> "q" & é 漢';
    wrap([mk({ doing: evil })]);
    expect(screen.getByTitle(evil).textContent).toBe(evil);
    expect(document.querySelector("img")).toBeNull();
  });

  it("statusVariant", () => {
    expect(statusVariant("done")).toBe("success");
    expect(statusVariant("waiting")).toBe("warning");
  });
});
