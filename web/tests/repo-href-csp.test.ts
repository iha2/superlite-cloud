import { afterEach, describe, expect, it, vi } from "vitest";
import { repoHref } from "@/lib/repoHref";

describe("repository links", () => {
  it.each([
    ["ssh://git@host/acme/web", "ssh://git@host/acme/web"],
    ["git@host:acme/web", "git@host:acme/web"],
    ["acme/web", "https://host/acme/web"],
    ["ssh://git@host/acme/100%25", "ssh://git@host/acme/100%25"],
  ])("round-trips %s", (name, url) => {
    const href = repoHref(name, url);
    const parsed = new URL(href, "https://example.test");
    expect(parsed.pathname).not.toContain("//");
    expect(parsed.pathname.slice("/repos/".length).split("/").map(decodeURIComponent).join("/")).toBe(name);
    expect(parsed.searchParams.get("url")).toBe(url);
  });
});

describe("content security policy", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it.each([
    ["development", true],
    ["production", false],
    ["test", false],
  ])("allows eval in %s only when developing", async (env, allowed) => {
    vi.stubEnv("NODE_ENV", env);
    vi.resetModules();
    const config = (await import("../next.config")).default;
    const headers = await config.headers!();
    const csp = headers[0].headers.find((h) => h.key === "Content-Security-Policy")!.value;
    expect(csp.includes("'unsafe-eval'")).toBe(allowed);
  });
});
