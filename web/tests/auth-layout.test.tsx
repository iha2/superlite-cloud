import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/components/BrandPanel", () => ({ BrandPanel: ({ variant }: { variant: string }) => <span>panel:{variant}</span> }));
import { AuthLayout } from "@/components/AuthLayout";
afterEach(cleanup);
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
describe("AuthLayout split", () => {
  it("auth_layout_brand", () => {
    render(wrap(<AuthLayout title="Sign in" subtitle="Welcome back" footer={<span>foot</span>}><span>kid</span></AuthLayout>));
    expect(screen.getByAltText("Superlite Cloud").getAttribute("src")).toContain("superlite-cloud-logo.svg");
    expect(screen.getByText("Superlite Cloud")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1, name: "Sign in" })).toBeTruthy();
    expect(screen.getByText("Welcome back")).toBeTruthy();
    expect(screen.getByText("foot")).toBeTruthy();
    expect(screen.getByText("kid")).toBeTruthy();
    expect(screen.getByRole("main")).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "About Superlite Cloud" }).textContent).toBe("panel:signin");
  });
  it("auth_layout_variant", () => {
    render(wrap(<AuthLayout title="Create your account" variant="register"><span /></AuthLayout>));
    expect(screen.getByText("panel:register")).toBeTruthy();
  });
  it("auth_layout_title_is_text", () => {
    render(wrap(<AuthLayout title="<b>x</b>"><span /></AuthLayout>));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("<b>x</b>");
  });
  it("auth_layout_logo_size", () => {
    render(wrap(<AuthLayout title="Sign in"><span /></AuthLayout>));
    const logo = screen.getByAltText("Superlite Cloud");
    expect(logo.getAttribute("width")).toBe("36");
    expect(logo.getAttribute("height")).toBe("36");
  });
});
