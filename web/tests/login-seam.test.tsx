import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/lib/api", () => ({ api: { signin: vi.fn(), invite: vi.fn(), register: vi.fn() } }));
const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: push }) }));
import { api } from "@/lib/api";
import SignIn from "../app/signin/page";
import Register from "../app/register/page";
const m = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.history.pushState({}, "", "/");
});

describe("login seam", () => {
  it("seam_signin", () => {
    render(wrap(<SignIn />));
    expect(screen.getByRole("heading", { level: 1, name: "Sign in" })).toBeTruthy();
    expect(screen.getByRole("img", { name: "Superlite Cloud" })).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "About Superlite Cloud" })).toBeTruthy();
    expect(screen.getByRole("img", { name: /orchestrated by Superlite Cloud/i })).toBeTruthy();
  });
  it("seam_register", async () => {
    window.history.pushState({}, "", "/register?code=c0de");
    m.invite.mockResolvedValue({ handle: "dana", email: "dana@example.com" });
    const { container } = render(wrap(<Register />));
    expect(screen.getByRole("heading", { level: 2, name: "Create your account" })).toBeTruthy();
    expect(await screen.findByText("dana")).toBeTruthy();
    expect(screen.getByRole("heading", { level: 2, name: "How it works" })).toBeTruthy();
    expect(container.querySelectorAll('img[src^="/brand/spots/"]').length).toBe(6);
    const main = screen.getByRole("main");
    expect(within(main).getByRole("heading", { level: 2, name: "How it works" })).toBeTruthy();
    expect(within(main).getByRole("link", { name: "Create your account" }).getAttribute("href")).toBe("#create-account");
    const footer = screen.getByRole("contentinfo");
    expect(footer.textContent).toContain("Superlite Cloud · self-hosted · MIT licensed");
    expect(main.contains(footer)).toBe(false);
  });
});
