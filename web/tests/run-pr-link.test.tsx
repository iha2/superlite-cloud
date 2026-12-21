import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { RunEvent, RunSummary } from "@/lib/types";

import { RunFeed } from "@/components/RunFeed";
import { RunsTable } from "@/components/RunsTable";

const wrap = (ui: React.ReactElement) => render(<Theme theme={themes.neutral}>{ui}</Theme>);
afterEach(cleanup);

const pr = (data: Record<string, unknown>): RunEvent =>
  ({ id: 1, kind: "pr", data, at: "2026-12-21T10:00:00Z" }) as unknown as RunEvent;
const run = (result?: unknown) =>
  ({
    id: "r1", name: "docs_site", ref: "pat/docs_site", owner_handle: "pat", started_by: "pat", repo: "acme/web",
    agent: "claude", status: "done", step: "", doing: "", created: "2026-12-11T10:00:00Z",
    updated: new Date().toISOString(), access: "owner", shared_with_me: false, result,
  }) as unknown as RunSummary;

describe("pr link", () => {
  it("pr_event_link", () => {
    wrap(<RunFeed open events={[pr({ host: "github", url: "https://github.com/o/r/pull/7", number: 7 })]} />);
    const a = screen.getByRole("link", { name: "Pull request #7" });
    expect(a.getAttribute("href")).toBe("https://github.com/o/r/pull/7");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("pr_url_only_https_github", () => {
    for (const bad of ["javascript:alert(1)", "http://github.com/o/r/pull/1", "https://github.com.evil.com/x",
      "https://evil.com/https://github.com/", "https://github.com@evil.com/x"]) {
      wrap(<RunFeed open events={[pr({ url: bad, number: 1 })]} />);
      expect(screen.queryByRole("link")).toBeNull();
      cleanup();
      wrap(<RunsTable runs={[run({ pr_url: bad })]} />);
      expect(document.querySelector(`a[href="${bad}"]`)).toBeNull();
      cleanup();
    }
    wrap(<RunsTable runs={[run({ pr_url: "https://github.com/o/r/pull/7" })]} />);
    const a = screen.getByRole("link", { name: "PR" });
    expect(a.getAttribute("href")).toBe("https://github.com/o/r/pull/7");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("safePrUrl allows https://bitbucket.org/", () => {
    wrap(<RunFeed open events={[pr({ host: "bitbucket", url: "https://bitbucket.org/ws/r/pull-requests/3", number: 3 })]} />);
    expect(screen.getByRole("link", { name: "Pull request #3" }).getAttribute("href")).toBe(
      "https://bitbucket.org/ws/r/pull-requests/3",
    );
  });

  it("RunsTable shows bitbucket PR link", () => {
    wrap(<RunsTable runs={[run({ pr_url: "https://bitbucket.org/ws/r/pull-requests/3" })]} />);
    const a = screen.getByRole("link", { name: "PR" });
    expect(a.getAttribute("href")).toBe("https://bitbucket.org/ws/r/pull-requests/3");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("rejects other hosts", () => {
    for (const bad of ["https://gitlab.com/o/r/-/merge_requests/1", "https://bitbucket.org.evil.com/x",
      "https://bitbucket.org@evil.com/x", "http://bitbucket.org/a/b"]) {
      wrap(<RunFeed open events={[pr({ url: bad, number: 1 })]} />);
      expect(screen.queryByRole("link")).toBeNull();
      cleanup();
      wrap(<RunsTable runs={[run({ pr_url: bad })]} />);
      expect(document.querySelector(`a[href="${bad}"]`)).toBeNull();
      cleanup();
    }
  });

  it("no_pr_url_no_link", () => {
    wrap(<RunsTable runs={[run({}), run(null), run()]} />);
    expect(screen.queryByRole("link", { name: "PR" })).toBeNull();
  });
});
