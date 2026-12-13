import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/lib/api", () => ({ api: { signin: vi.fn(), invite: vi.fn(), register: vi.fn() } }));
vi.mock("@/components/landing/LandingSections", () => ({ LandingSections: () => <span /> }));
const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: push }) }));
import { api } from "@/lib/api";
import Register from "../app/register/page";
const m = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
afterEach(cleanup);
beforeEach(() => vi.clearAllMocks());
describe("register states", () => {
  it("register_no_code", async () => {
    window.history.pushState({}, "", "/register");
    render(wrap(<Register />));
    expect(await screen.findByText("You need an invite to join")).toBeTruthy();
    expect(screen.getByText(/ask your workspace admin/i)).toBeTruthy();
    expect(m.invite).not.toHaveBeenCalled();
    expect(screen.queryByLabelText(/password/i)).toBeNull();
  });
  it("register_short_inline", async () => {
    window.history.pushState({}, "", "/register?code=good");
    m.invite.mockResolvedValue({ handle: "dana", email: "dana@example.com" });
    render(wrap(<Register />)); await screen.findByText("dana");
    const password = screen.getByLabelText(/password/i);
    fireEvent.change(password, { target: { value: "short" } });
    fireEvent.keyDown(password, { key: "Enter", code: "Enter" });
    const message = await screen.findByText("Password must be at least 12 characters");
    expect(password.getAttribute("aria-invalid")).toBe("true");
    expect(password.getAttribute("aria-describedby")?.split(" ")).toContain(message.parentElement?.id);
    expect(message.parentElement?.getAttribute("aria-live")).toBe("polite");
    expect(screen.queryByRole("alert")).toBeNull();
  });
  it("register_server_error_clean", async () => {
    window.history.pushState({}, "", "/register?code=good");
    m.invite.mockResolvedValue({ handle: "dana", email: "dana@example.com" });
    m.register.mockResolvedValue({ error: "not found" });
    render(wrap(<Register />)); await screen.findByText("dana");
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "password1234" } });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByText("This invite was already used or has expired. Ask your admin for a new link.")).toBeTruthy();
    expect(screen.queryByText("not found")).toBeNull();
  });
  it("register_success_state", async () => {
    window.history.pushState({}, "", "/register?code=good");
    m.invite.mockResolvedValue({ handle: "dana", email: "dana@example.com" });
    m.register.mockResolvedValue({});
    render(wrap(<Register />)); await screen.findByText("dana");
    fireEvent.change(screen.getByLabelText(/password/i), { target: { value: "password1234" } });
    fireEvent.click(screen.getByRole("button", { name: /create account/i }));
    expect(await screen.findByText("You're all set, dana")).toBeTruthy();
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs"));
  });
});
