import { describe, expect, it, afterEach } from "vitest";
import { render, screen, cleanup } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import NotFound from "@/app/not-found";

afterEach(cleanup);

describe("not found page", () => {
  it("says so and links to runs", () => {
    render(
      <Theme theme={themes.neutral}>
        <NotFound />
      </Theme>,
    );
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Go to runs" }).getAttribute("href")).toBe("/runs");
  });
});
