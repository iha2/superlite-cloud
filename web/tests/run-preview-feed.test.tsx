import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { RunFeed } from "../components/RunFeed";
import { KINDS } from "../lib/sse";

const ev = (data: Record<string, unknown>) => ({ id: 1, kind: "preview", data, at: "" });

afterEach(cleanup);

describe("preview feed line", () => {
  it("listens for preview events", () => {
    expect(KINDS).toContain("preview");
  });
  it("renders label and a safe link", () => {
    render(<RunFeed open events={[ev({ port: 3000, label: "web", url: "https://a-3000.p.test/" })]} />);
    const a = screen.getByRole("link", { name: "https://a-3000.p.test/" });
    expect(a.getAttribute("href")).toBe("https://a-3000.p.test/");
    expect(a.getAttribute("target")).toBe("_blank");
    expect(a.getAttribute("rel")).toBe("noopener");
    expect(screen.getByText(/Preview: web/)).toBeTruthy();
  });
  it("falls back to the port and refuses non-http urls", () => {
    render(<RunFeed open events={[ev({ port: 8080, label: "", url: "http://x/" }), { ...ev({ port: 1, label: "", url: "javascript:alert(1)" }), id: 2 }]} />);
    expect(screen.getByText(/Preview: 8080/)).toBeTruthy();
    expect(screen.getAllByRole("link")).toHaveLength(1);
  });
});
