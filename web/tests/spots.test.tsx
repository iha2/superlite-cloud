import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
vi.mock("@/components/LiveRunCard", () => ({ LiveRunCard: () => <span>live-run-card</span> }));
import { LandingSections } from "@/components/landing/LandingSections";
afterEach(cleanup);
describe("spots", () => {
  it("spots_rendered", () => {
    const { container } = render(<Theme theme={themes.neutral}><LandingSections /></Theme>);
    const imgs = Array.from(container.querySelectorAll("img")).filter((i) => (i.getAttribute("src") ?? "").startsWith("/brand/spots/"));
    expect(imgs.length).toBe(6);
    imgs.forEach((i) => expect(i.getAttribute("alt")).toBe(""));
  });
});
