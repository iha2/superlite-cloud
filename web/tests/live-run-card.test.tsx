import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { LiveRunCard } from "@/components/LiveRunCard";
import { BrandPanel } from "@/components/BrandPanel";
afterEach(cleanup);
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
describe("LiveRunCard", () => {
  it("renders run details", () => {
    render(wrap(<LiveRunCard />));
    expect(screen.getByText("login_fix")).toBeTruthy();
    expect(screen.getByText(/branch pushed/i)).toBeTruthy();
  });
  it("signin panel shows art", () => {
    render(wrap(<BrandPanel variant="signin" />));
    const img = screen.getByAltText("Agents orchestrated by Superlite Cloud");
    expect(img.getAttribute("src")).toBe("/brand/orchestration.svg");
  });
});
