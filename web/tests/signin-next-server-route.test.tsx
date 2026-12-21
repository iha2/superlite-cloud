import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/lib/api", () => ({ api: { signin: vi.fn() } }));
const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: push }) }));
import { api } from "@/lib/api";
import SignIn from "../app/signin/page";

const signin = api.signin as unknown as ReturnType<typeof vi.fn>;
const assign = vi.fn();
const realLocation = window.location;

beforeEach(() => {
  vi.clearAllMocks();
  signin.mockResolvedValue({});
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { search: "", assign },
  });
});
afterEach(() => {
  cleanup();
  Object.defineProperty(window, "location", { configurable: true, value: realLocation });
});

async function submitWith(search: string) {
  (window.location as unknown as { search: string }).search = search;
  render(<Theme theme={themes.neutral}><SignIn /></Theme>);
  fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "ada" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: "pw" } });
  fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  await waitFor(() => expect(signin).toHaveBeenCalled());
}

describe("signin next target", () => {
  it("full page load for a /web/api/ target", async () => {
    const t = "/web/api/preview-auth?host=a-3000.p.test&to=/";
    await submitWith(`?next=${encodeURIComponent(t)}`);
    await waitFor(() => expect(assign).toHaveBeenCalledWith(t));
    expect(push).not.toHaveBeenCalled();
  });
  it("router.push for an ordinary target", async () => {
    await submitWith("?next=/runs/a/b");
    await waitFor(() => expect(push).toHaveBeenCalledWith("/runs/a/b"));
    expect(assign).not.toHaveBeenCalled();
  });
});
