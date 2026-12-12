import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const rows: [string, string][] = [
  ["app/operator/page.tsx", "Grant operator to"],
  ["app/members/page.tsx", "Invite handle"],
  ["app/operator/[name]/page.tsx", "Invite handle"],
  ["app/tokens/page.tsx", "Token name"],
  ["app/repos/page.tsx", "Repo URL"],
  ["app/operator/page.tsx", "Workspace name"],
  ["components/ModelKeys.tsx", "label"],
];

describe("layout rows", () => {
  it.each(rows)("%s row of %s is bottom-aligned", (file, label) => {
    const src = readFileSync(file, "utf8");
    const i = src.indexOf(label);
    expect(i).toBeGreaterThan(-1);
    const open = src.lastIndexOf("<HStack", i);
    expect(src.slice(open, src.indexOf(">", open))).toContain('align="end"');
  });
});
