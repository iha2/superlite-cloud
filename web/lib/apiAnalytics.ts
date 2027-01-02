import type { Grouped, Raw } from "@/lib/types";

export type { Group, GroupBy, RunMetric } from "@/lib/types";
export type AnalyticsParams = {
  from?: string;
  to?: string;
  group_by?: "person" | "agent" | "repo" | "day" | "week";
  workspace?: string;
  since?: string;
  limit?: number;
};

const BASE = "/web/api/analytics";
export const FORBIDDEN = "You do not have access to these analytics.";

function qs(p: AnalyticsParams, extra: Record<string, string> = {}): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries({ ...p, ...extra })) if (v !== undefined && v !== "") u.set(k, String(v));
  const s = u.toString();
  return s ? `?${s}` : "";
}

type GroupedParams = AnalyticsParams & { group_by: NonNullable<AnalyticsParams["group_by"]> };
async function query(p: GroupedParams): Promise<Grouped>;
async function query(p: Omit<AnalyticsParams, "group_by">): Promise<Raw>;
async function query(p: AnalyticsParams): Promise<Grouped | Raw> {
  try {
    const res = await fetch(BASE + qs(p), { credentials: "same-origin" });
    if (res.ok) return (await res.json()) as Grouped | Raw;
    if (res.status === 403) {
      const error = FORBIDDEN;
      return p.group_by ? { groups: [], error } : { rows: [], next: null, error };
    }
  } catch {
    // fall through to an empty result
  }
  return p.group_by ? { groups: [], failed: true } : { rows: [], next: null };
}

export const analyticsApi = {
  query,
  csvUrl: (p: AnalyticsParams): string => BASE + qs(p, { format: "csv" }),
  // The real server serves this at /api/analytics with a bearer token.
  curl(p: AnalyticsParams, baseUrl: string): string {
    return `curl -H "Authorization: Bearer $SUPERLITE_CLOUD_TOKEN" "${baseUrl.replace(/\/$/, "")}/api/analytics${qs(p, { format: "csv" })}"`;
  },
};
