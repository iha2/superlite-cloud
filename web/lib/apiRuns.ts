import { errOf, send } from "./http";
import type { NewRun, RunCheck, RunFile } from "./types";

const enc = encodeURIComponent;
const BASE = "/web/api/runs";

const post = (path: string, body: unknown) => send(BASE + path, "POST", body);

export const runsApi = {
  create: async (input: NewRun): Promise<{ ref?: string; error?: string }> => {
    const r = await post("", input);
    return r.ok ? { ref: (r.json as { ref?: string } | null)?.ref } : errOf(r);
  },
  // What stands between this run and its pull request. Throws when the check itself could not be done.
  check: async (input: { repo: string; agent: string; base: string }): Promise<RunCheck> => {
    const r = await post("/check", input);
    const found = r.ok ? (r.json as RunCheck | null) : null;
    if (!found || !Array.isArray(found.problems)) {
      throw new Error((r.ok ? null : errOf(r).error) ?? "could not check this run");
    }
    return found;
  },
  // The new owner-qualified ref: the old one no longer resolves.
  give: async (ref: string, to: string): Promise<{ ref?: string; error?: string }> => {
    const r = await post(`/${enc(ref)}/give`, { to });
    return r.ok ? { ref: (r.json as { ref?: string } | null)?.ref } : errOf(r);
  },
  // Handles to suggest when sharing or giving. Empty when they cannot be loaded: the field still takes text.
  teammates: async (): Promise<string[]> => {
    const r = await send("/web/api/teammates", "GET");
    return r.ok && Array.isArray(r.json) ? (r.json as string[]) : [];
  },
  remove: async (ref: string): Promise<{ error?: string }> => errOf(await send(`${BASE}/${enc(ref)}`, "DELETE")),
  // A failed load gives [] and calls `onError`, for a caller that must not read it as "no files".
  files: async (ref: string, onError?: () => void): Promise<RunFile[]> => {
    try {
      const res = await fetch(`${BASE}/${enc(ref)}/files`, { credentials: "same-origin" });
      if (res.ok) return (await res.json()) as RunFile[];
    } catch {
      // reported below
    }
    onError?.();
    return [];
  },
  diff: async (ref: string, path: string, onError?: () => void): Promise<string> => {
    try {
      const res = await fetch(`${BASE}/${enc(ref)}/diff?path=${enc(path)}`, {
        credentials: "same-origin",
      });
      if (res.ok) return await res.text();
    } catch {
      // reported below
    }
    onError?.();
    return "";
  },
  bundleUrl: (ref: string): string => `${BASE}/${enc(ref)}/bundle`,
};
