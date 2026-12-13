import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
const read = (p: string) => readFileSync(new URL("../public/brand/" + p, import.meta.url), "utf8");
describe("brand assets", () => {
  it("orchestration_svg", () => {
    const s = read("orchestration.svg");
    expect(s).toMatch(/<svg[^>]*viewBox="0 0 640 480"/);
    expect(s).toContain('id="conductor"');
    expect((s.match(/class="agent"/g) || []).length).toBe(4);
    expect(s).toContain('id="branch"');
    expect(s).not.toMatch(/<script|<text/i);
  });
  it("hero_svg_light", () => {
    const s = read("auth-hero.svg");
    expect(s).toMatch(/<svg/);
    expect(s).not.toMatch(/<script/i);
  });
  it("orchestration_isometric", () => {
    const s = read("orchestration.svg");
    expect(s).toContain('id="platform"');
    expect((s.match(/class="ui-card"/g) || []).length).toBeGreaterThanOrEqual(2);
    const agents = s.match(/<g class="agent"[\s\S]*?<\/g>/g) || [];
    expect(agents.length).toBe(4);
    for (const a of agents) expect(a).toContain("<path");
  });
});

describe("spots", () => {
  it("spots_files", () => {
    const NAMES = ["sandbox", "agents", "live", "handoff", "branch", "server"];
    for (const n of NAMES) {
      const s = read(`spots/${n}.svg`);
      expect(s).toContain('viewBox="0 0 120 120"');
      expect(s).not.toContain("<script");
      expect(s).not.toContain("<text");
    }
  });
});
