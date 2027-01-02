import { errOf, send, type Err } from "./http";
import type { GitHost, GitHostSaved, Lesson, ProviderKey, Repo, RepoCheck, Stats, Webhook, WebhookEvent } from "./types";

/** A branch a run pushed to one repo, newest first; `at` is null when the push left no time. */
export type RepoBranch = { branch: string; run_id: string; run: string; at: string | null };

const BASE = "/web/api";
const call = (method: string, path: string, body?: unknown) => send(BASE + path, method, body);
const list = async <T>(path: string): Promise<T[]> => {
  const r = await call("GET", path);
  return r.ok && Array.isArray(r.json) ? (r.json as T[]) : [];
};
const enc = encodeURIComponent;

export const wsApi = {
  repos: () => list<Repo>("/repos"),
  /** Rejects when the list cannot be read, so a failure never looks like "no branches". */
  async repoBranches(url: string): Promise<RepoBranch[]> {
    const r = await call("GET", `/repo-branches?url=${enc(url)}`);
    if (!r.ok || !Array.isArray(r.json)) throw new Error("could not read the pushed branches");
    return r.json as RepoBranch[];
  },
  async checkRepo(url: string): Promise<RepoCheck> {
    const r = await call("POST", "/repos/check", { url });
    if (r.ok) return r.json as RepoCheck;
    return { read: false, push: false, default_branch: null, error: errOf(r).error ?? null };
  },
  async addRepo(url: string): Promise<{ repo?: Repo; error?: string }> {
    const r = await call("POST", "/repos", { url });
    return r.ok ? (r.json as { repo: Repo }) : errOf(r);
  },
  /** `push`: whether your own runs could push there; null when that cannot be told. */
  async recheckRepo(name: string): Promise<Err & { push?: boolean | null }> {
    const r = await call("POST", `/repos/${enc(name)}/recheck`);
    return r.ok ? { push: (r.json as RepoCheck | null)?.push ?? null } : errOf(r);
  },
  async repoPush(url: string): Promise<boolean | null> {
    const r = await call("GET", `/repo-push?url=${enc(url)}`);
    return r.ok ? ((r.json as { push?: boolean | null } | null)?.push ?? null) : null;
  },
  async setStartBranch(name: string, branch: string | null): Promise<Err> {
    return errOf(await call("PUT", `/repos/${enc(name)}/start-branch`, { branch }));
  },
  async removeRepo(name: string): Promise<Err> {
    return errOf(await call("DELETE", `/repos/${enc(name)}`));
  },
  providerKeys: () => list<ProviderKey>("/provider-keys"),
  async saveProviderKey(provider: string, key: string): Promise<Err> {
    return errOf(await call("PUT", `/provider-keys/${enc(provider)}`, { key }));
  },
  async removeProviderKey(provider: string): Promise<Err> {
    return errOf(await call("DELETE", `/provider-keys/${enc(provider)}`));
  },
  gitHosts: () => list<GitHost>("/git-hosts"),
  async putGitHost(host: string, token: string, email?: string): Promise<GitHostSaved | { error: string }> {
    const r = await call("PUT", `/git-hosts/${enc(host)}`, email ? { token, email } : { token });
    return r.ok ? (r.json as GitHostSaved) : { error: errOf(r).error ?? "request failed" };
  },
  async deleteGitHost(host: string): Promise<Err> {
    return errOf(await call("DELETE", `/git-hosts/${enc(host)}`));
  },
  webhooks: () => list<Webhook>("/webhooks"),
  async addWebhook(url: string, secret: string, events: WebhookEvent[]): Promise<Err> {
    return errOf(await call("POST", "/webhooks", { url, secret, events }));
  },
  async testWebhook(id: string): Promise<{ status: number; error?: string }> {
    const r = await call("POST", `/webhooks/${enc(id)}/test`);
    return r.ok ? (r.json as { status: number }) : { status: 0, error: errOf(r).error ?? "request failed" };
  },
  async removeWebhook(id: string): Promise<Err> {
    return errOf(await call("DELETE", `/webhooks/${enc(id)}`));
  },
  lessons: () => list<Lesson>("/lessons"),
  async approveLesson(id: string): Promise<Err> {
    return errOf(await call("POST", `/lessons/${enc(id)}/approve`));
  },
  async withdrawLesson(id: string): Promise<Err> {
    return errOf(await call("POST", `/lessons/${enc(id)}/withdraw`));
  },
  async stats(range: "7d" | "30d" | "90d"): Promise<Stats | null> {
    const r = await call("GET", `/stats?range=${range}`);
    return r.ok ? (r.json as Stats) : null;
  },
};
