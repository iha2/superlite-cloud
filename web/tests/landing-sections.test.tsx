import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/components/LiveRunCard", () => ({ LiveRunCard: () => <span>live-run</span> }));
import { LandingSections } from "@/components/landing/LandingSections";
afterEach(cleanup);
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
describe("LandingSections", () => {
  it("landing_sections", () => {
    render(wrap(<LandingSections />));
    expect(screen.getByRole("heading", { level: 2, name: "How it works" })).toBeTruthy();
    for (const t of ["Send a task", "Approve the plan", "Get the branch back"]) expect(screen.getByText(t)).toBeTruthy();
    expect(screen.getByRole("heading", { level: 2, name: "Built for teams that ship with agents" })).toBeTruthy();
    for (const t of ["A sandbox for every task", "Bring your agent", "Watch and steer live", "Hand a run to a teammate", "Branches back in git", "Self-hosted"]) expect(screen.getByRole("heading", { level: 3, name: t })).toBeTruthy();
    expect(screen.getByText("live-run")).toBeTruthy();
    expect(screen.getByText("Works with")).toBeTruthy();
    for (const a of ["Claude", "Codex", "Gemini", "Cursor"]) expect(screen.getByText(a)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Create your account" }).getAttribute("href")).toBe("#create-account");
  });
  it("landing_no_fake_proof", () => {
    render(wrap(<LandingSections />));
    expect(screen.queryByText(/trusted by|customers|★|\d+k\+/i)).toBeNull();
  });
});
