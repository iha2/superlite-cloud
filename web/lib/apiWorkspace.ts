import type { Lesson, ProviderKey, Repo, RepoCheck, Stats, Webhook, WebhookEvent } from "./types";

const BASE = "/web/api";
type Err = { error?: string };

async function call(method: string, path: string, body?: unknown) {
  const res = await fetch(BASE + path, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let json: unknown = null;
  try {
    json = await res.json();
  } catch {
    json = null;
  }
  return { ok: res.ok, status: res.status, json };
}
type R = Awaited<ReturnType<typeof call>>;
const errOf = (r: R): Err =>
  r.ok ? {} : { error: (r.json as Err | null)?.error ?? `request failed (${r.status})` };
const list = async <T>(path: string): Promise<T[]> => {
  const r = await call("GET", path);
  return r.ok && Array.isArray(r.json) ? (r.json as T[]) : [];
};
const enc = encodeURIComponent;

export const wsApi = {
  repos: () => list<Repo>("/repos"),
  async checkRepo(url: string): Promise<RepoCheck> {
    const r = await call("POST", "/repos/check", { url });
    if (r.ok) return r.json as RepoCheck;
    return { read: false, push: false, default_branch: null, error: errOf(r).error ?? null };
  },
  async addRepo(url: string): Promise<{ repo?: Repo; error?: string }> {
    const r = await call("POST", "/repos", { url });
    return r.ok ? (r.json as { repo: Repo }) : errOf(r);
  },
  async recheckRepo(name: string): Promise<Err> {
    return errOf(await call("POST", `/repos/${enc(name)}/recheck`));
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
  webhooks: () => list<Webhook>("/webhooks"),
  async addWebhook(url: string, secret: string, events: WebhookEvent[]): Promise<Err> {
    return errOf(await call("POST", "/webhooks", { url, secret, events }));
  },
  async testWebhook(id: string): Promise<{ status: number }> {
    const r = await call("POST", `/webhooks/${enc(id)}/test`);
    return r.ok ? (r.json as { status: number }) : { status: 0 };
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
  async stats(range: "7d" | "30d" | "90d"): Promise<Stats> {
    const r = await call("GET", `/stats?range=${range}`);
    return r.json as Stats;
  },
};
