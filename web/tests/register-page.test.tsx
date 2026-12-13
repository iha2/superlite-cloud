import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/lib/api", () => ({ api: { signin: vi.fn(), invite: vi.fn(), register: vi.fn() } }));
const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: push }) }));
import { api } from "@/lib/api";
vi.mock("@/components/landing/LandingSections", () => ({ LandingSections: () => <span>landing-sections</span> }));
import Register from "../app/register/page";
const m = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
afterEach(cleanup);
beforeEach(() => { vi.clearAllMocks(); window.history.pushState({}, "", "/register?code=c0de"); });
const dana = { handle: "dana", email: "dana@example.com" };
describe("register", () => {
  it("register_invite", async () => {
    m.invite.mockResolvedValue(dana);
    render(wrap(<Register />));
    expect(await screen.findByText("dana")).toBeTruthy();
    expect(screen.getByText("dana@example.com")).toBeTruthy();
    expect(screen.getByText(/you're invited as/i)).toBeTruthy();
    expect(screen.getByText("Use 12 or more characters")).toBeTruthy();
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "short" } });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByText(/at least 12 characters/)).toBeTruthy();
    expect(m.invite).toHaveBeenCalledWith("c0de");
    expect(m.register).not.toHaveBeenCalled();
  });
  it("register_ok", async () => {
    m.invite.mockResolvedValue(dana); m.register.mockResolvedValue({});
    render(wrap(<Register />)); await screen.findByText("dana");
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "password1234" } });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));
    await waitFor(() => expect(m.register).toHaveBeenCalledWith("c0de", "password1234"));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs"));
  });
  it("register_bad_code", async () => {
    m.invite.mockResolvedValue(null);
    render(wrap(<Register />));
    expect(await screen.findByText(/invalid or expired/i)).toBeTruthy();
    const links = screen.getAllByRole("link", { name: /sign in/i }); expect(links.length).toBeGreaterThan(0); links.forEach((l) => expect(l.getAttribute("href")).toBe("/signin"));
    expect(screen.queryByLabelText(/password/i)).toBeNull();
  });
  it("register_loading", () => {
    m.invite.mockReturnValue(new Promise(() => {}));
    render(wrap(<Register />));
    expect(screen.queryByLabelText(/password/i)).toBeNull();
    expect(screen.getByRole("heading", { level: 2, name: "Create your account" })).toBeTruthy();
  });
});
describe("register variant", () => {
  it("register_landing", async () => {
    m.invite.mockResolvedValue(dana);
    render(wrap(<Register />));
    await screen.findByText("dana");
    expect(screen.getByRole("heading", { level: 1, name: "Join your team on Superlite Cloud" })).toBeTruthy();
    expect(screen.getAllByRole("link", { name: /sign in/i })[0].getAttribute("href")).toBe("/signin");
    expect(screen.getByText("landing-sections")).toBeTruthy();
    const card = document.getElementById("create-account");
    expect(card).toBeTruthy();
    expect(card!.contains(screen.getByLabelText(/password/i))).toBe(true);
  });
});
