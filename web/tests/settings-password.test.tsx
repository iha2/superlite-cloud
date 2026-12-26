import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), setEmail: vi.fn(), changePassword: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings",
}));
vi.mock("@/lib/apiWorkspace", () => ({
  wsApi: { providerKeys: vi.fn(async () => []), gitHosts: vi.fn(async () => []), webhooks: vi.fn(async () => []) },
}));

import { api } from "@/lib/api";
import { ThemeModeProvider } from "@/components/ThemeMode";
import Settings from "@/app/settings/page";

const mocked = api as unknown as Record<string, ReturnType<typeof vi.fn>>;
const pat = { handle: "pat", email: "pat@example.com", role: "member", workspace: "demo", workspace_id: "w_demo" };
const chris = { ...pat, handle: "chris", role: "admin" };
const OLD = "old password 123";
const NEW = "new password 456";

const wrap = () =>
  render(
    <Theme theme={themes.neutral}>
      <ThemeModeProvider>
        <Settings />
      </ThemeModeProvider>
    </Theme>,
  );

async function openAccount() {
  fireEvent.click(await screen.findByRole("tab", { name: "Account" }));
  await screen.findByRole("heading", { name: "Change password" });
}

const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;

function fill(current: string, password: string, confirm: string) {
  fireEvent.change(field("Current password"), { target: { value: current } });
  fireEvent.change(field("New password"), { target: { value: password } });
  fireEvent.change(field("Confirm new password"), { target: { value: confirm } });
}

const submit = () => fireEvent.click(screen.getByRole("button", { name: "Change password" }));

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  mocked.me.mockResolvedValue(pat);
});

describe("settings change password", () => {
  it("shows the form to a member and to an admin, with password fields", async () => {
    wrap();
    await openAccount();
    for (const l of ["Current password", "New password", "Confirm new password"]) {
      expect(field(l).type).toBe("password");
    }
    expect(field("Current password").autocomplete).toBe("current-password");
    expect(field("New password").autocomplete).toBe("new-password");
    cleanup();
    mocked.me.mockResolvedValue(chris);
    wrap();
    await openAccount();
    expect(field("Current password")).toBeTruthy();
  });

  it("changes the password and clears every field", async () => {
    mocked.changePassword.mockResolvedValueOnce({});
    wrap();
    await openAccount();
    fill(OLD, NEW, NEW);
    submit();
    await waitFor(() => expect(mocked.changePassword).toHaveBeenCalledWith(OLD, NEW, NEW));
    expect(await screen.findByText("Password changed. Your other sessions were signed out.")).toBeTruthy();
    expect(screen.getByText(/API tokens keep working/)).toBeTruthy();
    for (const l of ["Current password", "New password", "Confirm new password"]) {
      expect(field(l).value).toBe("");
    }
  });

  it("checks length, confirmation and the current password before calling the server", async () => {
    wrap();
    await openAccount();
    fill("", NEW, NEW);
    submit();
    expect(await screen.findByText("Enter your current password.")).toBeTruthy();
    fill(OLD, "short", "short");
    submit();
    expect(await screen.findByText("The new password needs at least 12 characters.")).toBeTruthy();
    fill(OLD, NEW, NEW + "x");
    submit();
    expect(await screen.findByText("The new passwords don't match.")).toBeTruthy();
    expect(mocked.changePassword).not.toHaveBeenCalled();
  });

  it("shows the server error, clears the current password and keeps the new ones", async () => {
    mocked.changePassword.mockResolvedValueOnce({ error: "current password is wrong" });
    wrap();
    await openAccount();
    fill("wrong password!", NEW, NEW);
    submit();
    expect(await screen.findByText("current password is wrong")).toBeTruthy();
    expect(field("Current password").value).toBe("");
    expect(field("New password").value).toBe(NEW);
    expect(screen.queryByText(/Password changed/)).toBeNull();
    mocked.changePassword.mockResolvedValueOnce({ error: "too many wrong passwords: try again in 15 minutes" });
    fill(OLD, NEW, NEW);
    submit();
    expect(await screen.findByText("too many wrong passwords: try again in 15 minutes")).toBeTruthy();
  });

  it("never puts a password in the page text", async () => {
    mocked.changePassword.mockResolvedValueOnce({});
    wrap();
    await openAccount();
    fill(OLD, NEW, NEW);
    submit();
    await screen.findByText(/Password changed/);
    expect(document.body.textContent).not.toContain(OLD);
    expect(document.body.textContent).not.toContain(NEW);
  });

  it("counts characters like the server, so six emoji are too short", async () => {
    wrap();
    await openAccount();
    const six = "\u{1F600}".repeat(6); // 12 UTF-16 units, 6 characters
    fill(OLD, six, six);
    submit();
    expect(await screen.findByText("The new password needs at least 12 characters.")).toBeTruthy();
    expect(mocked.changePassword).not.toHaveBeenCalled();
  });

  it("sends one request for a double click and shows a 409", async () => {
    let finish: (v: { error?: string }) => void = () => {};
    mocked.changePassword.mockReturnValueOnce(new Promise((res) => (finish = res)));
    wrap();
    await openAccount();
    fill(OLD, NEW, NEW);
    submit();
    submit();
    expect(mocked.changePassword).toHaveBeenCalledTimes(1);
    finish({ error: "your session or account changed meanwhile: reload and try again" });
    expect(await screen.findByText("your session or account changed meanwhile: reload and try again")).toBeTruthy();
    expect(screen.queryByText(/Password changed/)).toBeNull();
  });
});
