import { describe, expect, it } from "vitest";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "../../public/brand");
const walk = (d: string): string[] =>
  readdirSync(d).flatMap((f) => (statSync(join(d, f)).isDirectory() ? walk(join(d, f)) : [join(d, f)]));

describe("brand svg safety (CSP img-src 'self' data:)", () => {
  const files = walk(root).filter((f) => f.endsWith(".svg"));
  it("finds svgs", () => expect(files.length).toBeGreaterThan(8));
  for (const f of files) {
    it(`svg_safe ${f.slice(root.length)}`, () => {
      const s = readFileSync(f, "utf8");
      expect(s).not.toMatch(/<script|<foreignObject|<iframe|<image|@import/i);
      expect(s).not.toMatch(/\son[a-z]+\s*=/i);
      expect(s).not.toMatch(/javascript:/i);
      for (const m of s.matchAll(/(?:xlink:)?href\s*=\s*"([^"]*)"/g)) expect(m[1]).toMatch(/^#/);
      for (const m of s.matchAll(/url\(\s*['"]?([^)'"]*)/g)) expect(m[1]).toMatch(/^#/);
    });
  }
});
