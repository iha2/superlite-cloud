import { describe, expect, it } from "vitest";
import type {
  AuditEntry, Lesson, Me, NewRun, ProviderKey, Repo, RepoCheck,
  RunFile, Stats, Webhook, Workspace,
} from "@/lib/types";

describe("types2", () => {
  it("types2_compile", () => {
    const me: Me = { handle: "a", email: "a@x", role: "admin", workspace: "w", operator: true };
    const nr: NewRun = { repo: "r", base: "main", agent: "claude", orchestrator: "ai", prompt: "p" };
    const f: RunFile = { path: "a", added: 1, removed: 0 };
    const repo: Repo = {
      url: "u", name: "iha2/superlite", default_branch: "main", live_runs: 0,
      last_run: null, read: true, push: true, error: null,
    };
    const chk: RepoCheck = { read: true, push: false, default_branch: null, error: null };
    const pk: ProviderKey = { provider: "p", label: "P", used_by: [], masked: null, tested_at: null };
    const wh: Webhook = { id: "1", url: "u", events: ["done"], last_status: null, last_at: null };
    const approved: Lesson["state"] = "approved";
    expect(approved).toBe("approved");
    const l: Lesson = { id: "1", text: "t", state: "pending", from_run: null, by: null, at: "" };
    const st: Stats = {
      runs: 1, done: 1, failed: 0, cancelled: 0, median_min: 1, cost_usd: 0,
      by_agent: [], by_tier: [],
    };
    const ws: Workspace = { name: "w", members: 1, admins: [], live_runs: 0, runs_30d: 0, created: "" };
    const au: AuditEntry = { at: "", actor: "a", action: "x", target: "t" };
    expect([me, nr, f, chk, pk, wh, l, st, ws, au]).toHaveLength(10);
    expect(repo.name).toBe("iha2/superlite");
  });
});
