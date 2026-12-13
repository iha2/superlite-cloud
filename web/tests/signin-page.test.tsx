import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/lib/api", () => ({ api: { signin: vi.fn(), invite: vi.fn(), register: vi.fn() } }));
const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: push }) }));
vi.mock("@/components/AuthLayout", () => ({
  AuthLayout: ({ title, subtitle, footer, children }: { title: string; subtitle?: string; footer?: React.ReactNode; children: React.ReactNode }) => (
    <main><h1>{title}</h1>{subtitle ? <p>{subtitle}</p> : null}{children}{footer}</main>
  ),
}));
import { api } from "@/lib/api";
import SignIn from "../app/signin/page";
const m = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const wrap = (n: React.ReactNode) => <Theme theme={themes.neutral}>{n}</Theme>;
afterEach(cleanup);
beforeEach(() => vi.clearAllMocks());
function fill(pw: string) {
  fireEvent.change(screen.getByLabelText(/handle/i), { target: { value: "chris" } });
  fireEvent.change(screen.getByLabelText(/password/i), { target: { value: pw } });
  fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
}
describe("signin", () => {
  it("signin_error", async () => {
    m.signin.mockResolvedValue({ error: "wrong handle or password" });
    render(wrap(<SignIn />)); fill("bad");
    expect(await screen.findByText("wrong handle or password")).toBeTruthy();
    expect(push).not.toHaveBeenCalled();
  });
  it.each([["https://evil.com", "/runs"], ["//evil.com", "/runs"], ["/runs/a%2Fb", "/runs/a%2Fb"]])("signin_next_%s", async (next, want) => {
    window.history.pushState({}, "", "/signin?next=" + encodeURIComponent(next));
    m.signin.mockResolvedValue({});
    render(wrap(<SignIn />)); fill("password1234");
    await waitFor(() => expect(push).toHaveBeenCalledWith(want));
    window.history.pushState({}, "", "/");
  });
  it("signin_double_submit", async () => {
    m.signin.mockReturnValue(new Promise(() => {}));
    render(wrap(<SignIn />)); fill("password1234");
    fireEvent.click(screen.getByRole("button", { name: /sign in/i }));
    expect(m.signin).toHaveBeenCalledTimes(1);
  });
  it("signin_copy", () => {
    render(wrap(<SignIn />));
    expect(screen.getByText("Welcome back to Superlite Cloud")).toBeTruthy();
    expect(screen.getByText(/ask your workspace admin for an invite/i)).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByLabelText(/handle/i));
  });
});
