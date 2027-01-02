import { describe, expect, it, vi, afterEach } from "vitest";
import { render, screen, cleanup, configure } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { resolveTitle } from "next/dist/lib/metadata/resolvers/resolve-title";
import { themes } from "../astryx-themes";

configure({ asyncUtilTimeout: 4000 }); // the first render of a file is slow on a busy machine

vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), signout: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/runs",
}));
vi.mock("@/components/ThemeMode", () => ({ ThemeModeProvider: () => null }));

import { AppShell } from "@/components/AppShell";
import { metadata as root } from "@/app/layout";
import * as runs from "@/app/runs/layout";
import * as newRun from "@/app/runs/new/layout";
import * as repos from "@/app/repos/layout";
import * as insights from "@/app/insights/layout";
import * as tokens from "@/app/tokens/layout";
import * as members from "@/app/members/layout";
import * as operator from "@/app/operator/layout";
import * as settings from "@/app/settings/layout";
import * as setup from "@/app/setup/layout";
import * as signin from "@/app/signin/layout";
import * as register from "@/app/register/layout";
import NotFound from "@/app/not-found";

afterEach(cleanup);
type Title = Parameters<typeof resolveTitle>[0];

describe("G34 logo", () => {
  it("logo", () => {
    render(
      <Theme theme={themes.neutral}>
        <AppShell me={{ handle: "pat", email: "p@x.io", role: "member", workspace: "demo" }}>x</AppShell>
      </Theme>,
    );
    const img = document.querySelector('img[src="/brand/superlite-cloud-logo.svg"]')!;
    expect(img).toBeTruthy();
    expect(img.getAttribute("alt")).toBe("");
    expect(img.className).toMatch(/logo/);
    expect(img.getAttribute("width") ?? img.getAttribute("style")).toBeNull();
  });
});

describe("G35 titles", () => {
  it("titles", () => {
    expect(root.title).toEqual({ template: "%s · Superlite Cloud", default: "Superlite Cloud" });
    const rootTemplate = resolveTitle(root.title as Title, null).template;
    const sections = [
      [runs, "Runs"], [repos, "Repos"], [insights, "Insights"], [tokens, "Tokens"], [members, "Members"],
      [operator, "Operator"], [settings, "Settings"], [setup, "Setup"], [signin, "Sign in"], [register, "Join"],
    ] as const;
    for (const [layout, name] of sections) {
      expect(resolveTitle(layout.metadata.title as Title, rootTemplate).absolute).toBe(`${name} · Superlite Cloud`);
      expect(layout.default({ children: "kid" })).toBe("kid");
    }
    // Next drops the template below a layout whose title is a plain string, so /runs must pass it on.
    const runsTemplate = resolveTitle(runs.metadata.title as Title, rootTemplate).template;
    expect(resolveTitle(newRun.metadata.title as Title, runsTemplate).absolute).toBe("New run · Superlite Cloud");
    expect(newRun.default({ children: "kid" })).toBe("kid");
  });
});

describe("G38 wide class", () => {
  it("wide class", () => {
    const css = readFileSync(join(process.cwd(), "components/Cells.module.css"), "utf8");
    expect(css).toMatch(/\.wide\s*\{[^}]*overflow-x:\s*auto/);
    const phone = css.slice(css.indexOf("@media (max-width: 639px)"));
    expect(phone).toMatch(/\.wide table\s*\{[^}]*min-width:\s*44rem/);
    expect(phone).toMatch(/\.wide :is\(th, td\)[^{]*\{[^}]*word-break:\s*keep-all[^}]*overflow-wrap:\s*normal/);
    // On a desktop the columns are fixed, so a long url or email must still wrap instead of being cut off.
    expect(css.slice(0, css.indexOf("@media"))).not.toMatch(/\.wide :is\(th, td\)/);
    expect(css).toMatch(/\.wide button[^{]*\{[^}]*overflow:\s*visible[^}]*text-overflow:\s*clip[^}]*max-width:\s*none/);
  });
});

describe("F-T14-1 phone tables", () => {
  it("beats the table's inline min-width and lets columns fit their content", () => {
    const css = readFileSync(join(process.cwd(), "components/Cells.module.css"), "utf8");
    const phone = css.slice(css.indexOf("@media (max-width: 639px)"));
    expect(phone).toMatch(/\.wide table\s*\{[^}]*min-width:\s*44rem\s*!important/);
    expect(phone).toMatch(/\.wide table\s*\{[^}]*table-layout:\s*auto\s*!important/);
  });
});

describe("F-T3-1 not found", () => {
  it("is centered in the viewport", () => {
    render(
      <Theme theme={themes.neutral}>
        <NotFound />
      </Theme>,
    );
    const center = screen.getByRole("heading", { name: "Page not found" }).closest(".astryx-center");
    expect(center?.getAttribute("style")).toContain("100dvh");
  });
});

describe("F-T14-2 desktop tables", () => {
  it("removes the bleed at every width, so the wrapper has nothing to scroll", () => {
    const css = readFileSync(join(process.cwd(), "components/Cells.module.css"), "utf8");
    const everyWidth = css.slice(0, css.indexOf("@media"));
    expect(everyWidth).toMatch(/\.wide\s*\{[^}]*--container-padding-inline-start:\s*0rem[^}]*--container-padding-inline-end:\s*0rem/);
  });
});
