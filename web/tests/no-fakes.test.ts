import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const root = join(__dirname, "..");

function walk(dir: string, out: string[] = []): string[] {
  for (const n of readdirSync(dir)) {
    if (["node_modules", ".next", "tests"].includes(n)) continue;
    const p = join(dir, n);
    if (statSync(p).isDirectory()) walk(p, out);
    else if (/\.(ts|tsx)$/.test(n)) out.push(p);
  }
  return out;
}

describe("no_fakes_left", () => {
  it("has no fake dirs and no lib/fake imports", () => {
    expect(existsSync(join(root, "app/web"))).toBe(false);
    expect(existsSync(join(root, "lib/fake"))).toBe(false);
    const bad = [...walk(join(root, "app")), ...walk(join(root, "lib")), ...walk(join(root, "components"))].filter(
      (f) => readFileSync(f, "utf8").includes("lib/fake"),
    );
    expect(bad).toEqual([]);
  });
});
