import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import { BrandPanel } from "@/components/BrandPanel";
vi.mock("@/components/LiveRunCard", () => ({
  LiveRunCard: () => <span>login_fix<span>branch pushed</span></span>,
}));
afterEach(cleanup);
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
describe("BrandPanel", () => {
  it("brand_signin", () => {
    render(wrap(<BrandPanel variant="signin" />));
    expect(screen.getByRole("heading", { level: 2, name: "Send a task. Watch it live. Get a branch back." })).toBeTruthy();
    for (const t of ["Every task runs in its own sandbox", "Bring your agent: Claude, Codex, Gemini or Cursor", "Steer from your own session. Your local Claude spends no tokens", "Self-hosted on your server with Docker Compose"]) expect(screen.getByText(t)).toBeTruthy();
    expect(screen.getByText("login_fix")).toBeTruthy();
    expect(screen.getByText(/branch pushed/i)).toBeTruthy();
    for (const a of ["Claude", "Codex", "Gemini", "Cursor"]) expect(screen.getByText(a)).toBeTruthy();
  });
  it("brand_register", () => {
    render(wrap(<BrandPanel variant="register" />));
    expect(screen.getByRole("heading", { level: 2, name: "Join your team on Superlite Cloud" })).toBeTruthy();
    for (const t of ["Send a task", "Approve the plan", "Get the branch back"]) expect(screen.getByText(t)).toBeTruthy();
  });
  it("brand_no_fake_proof", () => {
    render(wrap(<><BrandPanel variant="signin" /><BrandPanel variant="register" /></>));
    expect(screen.queryByText(/trusted by|customers|★|\d+k\+/i)).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
