import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";

vi.mock("@/lib/api", () => ({ api: { me: vi.fn(), setEmail: vi.fn() } }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings",
}));
vi.mock("@/lib/apiWorkspace", () => ({
  wsApi: { gitHosts: vi.fn(), putGitHost: vi.fn(), deleteGitHost: vi.fn(), providerKeys: vi.fn() },
}));

import { api } from "@/lib/api";
import { wsApi } from "@/lib/apiWorkspace";
import { GitHosts } from "@/components/GitHosts";
import { ThemeModeProvider } from "@/components/ThemeMode";
import Settings from "@/app/settings/page";

const w = wsApi as unknown as Record<string, ReturnType<typeof vi.fn>>;
const me = (api as unknown as { me: ReturnType<typeof vi.fn> }).me;
const wrap = (n: React.ReactNode) =>
  render(
    <Theme theme={themes.neutral}>
      <ThemeModeProvider>{n}</ThemeModeProvider>
    </Theme>,
  );
const off = (oauth: boolean) => [{ host: "github", connected: false, oauth }];
const bb = (connected: boolean) =>
  connected
    ? { host: "bitbucket", connected: true, login: "bob", last4: "9876", source: "pat", oauth: false }
    : { host: "bitbucket", connected: false, oauth: false };
const on = { host: "github", connected: true, login: "octo", last4: "1234", source: "pat", oauth: true };

beforeEach(() => vi.clearAllMocks());
afterEach(() => {
  cleanup();
  window.history.replaceState(null, "", "/");
});

describe("git hosts tab", () => {
  it("renders_not_connected_and_connect_when_oauth", async () => {
    w.gitHosts.mockResolvedValue(off(true));
    wrap(<GitHosts />);
    expect(await screen.findByText("Not connected")).toBeTruthy();
    const a = screen.getByRole("link", { name: "Connect GitHub" });
    expect(a.getAttribute("href")).toBe("/web/api/git-hosts/github/connect");
    expect(screen.getByText(/Contents read and write/)).toBeTruthy();
    expect(screen.getByText(/Pull requests read and write/)).toBeTruthy();
    expect(screen.getByText(/Metadata read/)).toBeTruthy();
  });

  it("connect_absent_without_oauth", async () => {
    w.gitHosts.mockResolvedValue(off(false));
    wrap(<GitHosts />);
    await screen.findByText("Not connected");
    expect(screen.queryByRole("link", { name: "Connect GitHub" })).toBeNull();
  });

  it("paste_token_shows_last4_never_token", async () => {
    w.gitHosts.mockResolvedValueOnce(off(true)).mockResolvedValue([on]);
    w.putGitHost.mockResolvedValue({ host: "github", login: "octo", last4: "1234", works: true, message: "connected as octo" });
    wrap(<GitHosts />);
    await screen.findByText("Not connected");
    fireEvent.change(screen.getByLabelText("GitHub token"), { target: { value: "ghp_good1234" } });
    fireEvent.click(screen.getByRole("button", { name: "Save GitHub token" }));
    expect(await screen.findByText(/Connected as octo/)).toBeTruthy();
    expect(w.putGitHost).toHaveBeenCalledWith("github", "ghp_good1234");
    expect(screen.getByText(/\u20261234/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("ghp_good1234");
    expect((screen.getByLabelText("GitHub token") as HTMLInputElement).value).toBe("");
  });

  it("disconnect_clears", async () => {
    HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    };
    w.gitHosts.mockResolvedValueOnce([on]).mockResolvedValue(off(true));
    w.deleteGitHost.mockResolvedValue({});
    wrap(<GitHosts />);
    await screen.findByText(/Connected as octo/);
    fireEvent.click(screen.getByRole("button", { name: "Disconnect GitHub" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm disconnect" }));
    await waitFor(() => expect(w.deleteGitHost).toHaveBeenCalledWith("github"));
    expect(await screen.findByText("Not connected")).toBeTruthy();
  });

  it("rejected_shows_message", async () => {
    w.gitHosts.mockResolvedValue(off(false));
    w.putGitHost.mockResolvedValue({ host: "github", login: null, last4: null, works: false, message: "github rejected the token (HTTP 401)" });
    wrap(<GitHosts />);
    await screen.findByText("Not connected");
    fireEvent.change(screen.getByLabelText("GitHub token"), { target: { value: "bad" } });
    fireEvent.click(screen.getByRole("button", { name: "Save GitHub token" }));
    expect(await screen.findByText("github rejected the token (HTTP 401)")).toBeTruthy();
    expect(screen.getByText("Not connected")).toBeTruthy();
  });

  it("tab_selected_from_query", async () => {
    window.history.replaceState(null, "", "/settings?tab=git-hosts");
    w.gitHosts.mockResolvedValue(off(true));
    me.mockResolvedValue({ handle: "pat", email: "p@x.io", role: "member", workspace: "demo", workspace_id: "w" });
    wrap(<Settings />);
    expect(await screen.findByText("Not connected")).toBeTruthy();
  });

  it("connected_banner", async () => {
    window.history.replaceState(null, "", "/settings?tab=git-hosts&connected=github");
    w.gitHosts.mockResolvedValue([on]);
    me.mockResolvedValue({ handle: "pat", email: "p@x.io", role: "member", workspace: "demo", workspace_id: "w" });
    wrap(<Settings />);
    expect(await screen.findByText("Connected to GitHub")).toBeTruthy();
  });

  it("error_banner_is_fixed_text", async () => {
    w.gitHosts.mockResolvedValue(off(true));
    wrap(<GitHosts error="<script>x" />);
    expect(await screen.findByText("GitHub sign-in failed")).toBeTruthy();
    cleanup();
    wrap(<GitHosts error="access_denied" />);
    expect(await screen.findByText("GitHub access was denied")).toBeTruthy();
  });

  it("bitbucket paste asks for email and token", async () => {
    w.gitHosts.mockResolvedValueOnce([bb(false)]).mockResolvedValue([bb(true)]);
    w.putGitHost.mockResolvedValue({ host: "bitbucket", login: "bob", last4: "9876", works: true, message: "connected as bob" });
    wrap(<GitHosts />);
    await screen.findByText("Not connected");
    fireEvent.change(screen.getByLabelText("Bitbucket Atlassian email"), { target: { value: "bob@x.io" } });
    fireEvent.change(screen.getByLabelText("Bitbucket token"), { target: { value: "ATATTsecret9876" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Bitbucket token" }));
    expect(await screen.findByText(/Connected as bob/)).toBeTruthy();
    expect(w.putGitHost).toHaveBeenCalledWith("bitbucket", "ATATTsecret9876", "bob@x.io");
    expect(document.body.textContent).not.toContain("ATATTsecret9876");
    expect((screen.getByLabelText("Bitbucket token") as HTMLInputElement).value).toBe("");
  });

  it("bitbucket row has no Connect button", async () => {
    w.gitHosts.mockResolvedValue([bb(false)]);
    wrap(<GitHosts />);
    await screen.findByText("Not connected");
    expect(screen.queryByRole("link", { name: /Connect/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Connect Bitbucket/ })).toBeNull();
  });

  it("bitbucket connected shows login and last4", async () => {
    w.gitHosts.mockResolvedValue([bb(true)]);
    wrap(<GitHosts />);
    expect(await screen.findByText(/Connected as bob/)).toBeTruthy();
    expect(screen.getByText(/\u20269876/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Disconnect Bitbucket" })).toBeTruthy();
  });

  it("github row unchanged", async () => {
    w.gitHosts.mockResolvedValue([...off(true), bb(false)]);
    wrap(<GitHosts />);
    await screen.findByText("GitHub");
    expect(screen.getByRole("link", { name: "Connect GitHub" })).toBeTruthy();
    expect(screen.queryByLabelText("GitHub Atlassian email")).toBeNull();
    expect(screen.getByLabelText("GitHub token")).toBeTruthy();
  });
});

describe("refused GitHub connect", () => {
  it("shows the server's reason", async () => {
    w.gitHosts.mockResolvedValue([{ ...off(true)[0], error: "cannot reach api.github.com" }]);
    wrap(<GitHosts error="rejected" />);
    expect(await screen.findByText("cannot reach api.github.com")).toBeTruthy();
  });
});
