import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { Theme } from "@astryxdesign/core/theme";
import { themes } from "../astryx-themes";
import type { Status } from "@/lib/types";

describe("smoke", () => {
  it("smoke_types_compile", () => {
    const s: Status = "waiting";
    expect(s).toBe("waiting");
  });

  it("smoke_layout_children", () => {
    render(
      <Theme theme={themes.neutral}>
        <p>hi</p>
      </Theme>,
    );
    expect(screen.getByText("hi")).toBeTruthy();
  });
});
