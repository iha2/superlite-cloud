export type Status =
  | "queued"
  | "running"
  | "waiting"
  | "done"
  | "failed"
  | "cancelled";

export type Access = "none" | "view" | "edit" | "owner";

export type Me = {
  handle: string;
  email: string;
  role: "admin" | "member";
  workspace: string;
  workspace_id?: string;
  operator?: boolean;
};

export type Share = { handle: string; level: "view" | "edit" };

export type RunSummary = {
  id: string;
  name: string;
  ref: string;
  owner_handle: string;
  started_by: string;
  repo: string;
  agent: string;
  status: Status;
  step: string;
  doing: string;
  /** What a running or done run is in: "building", "complete", "done". Absent on an older server. */
  phase?: string | null;
  /** Questions adversary left for a person on the PR. */
  needs_you?: number;
  created: string;
  updated: string;
  access: Access;
  /** True when the run was shared with the signed-in member (by share membership, not by access level). */
  shared_with_me: boolean;
  previews?: RunPreview[];
};

export type PreviewEvent = { port: number; label: string; url: string };

export type RunPreview = { port: number; label: string; url: string; live: boolean };

export type RunDetail = RunSummary & {
  prompt?: string;
  plan?: string | null;
  result?: { fetch?: string; author?: string; committer?: string; pr_note?: string; pr_url?: string } | null;
  error?: string | null;
  orchestrator?: "ai" | "human";
  waiting_on?: "plan" | "question" | null;
  question?: string | null;
  /** The newest event's id: it grows when something is added to a finished run. Absent on an older server. */
  last_event?: number;
  /** The run has a file list to ask for. Absent on an operator's view and on an older server. */
  has_files?: boolean;
  shares?: Share[];
};

export type RunEvent = {
  id: number;
  kind: string;
  data: Record<string, unknown>;
  at: string;
};

export type StatusEvent = {
  run: string;
  ref: string;
  owner_handle: string;
  to: Status;
  phase?: string | null;
  needs_you?: number;
};

export type Token = {
  id: string;
  name: string;
  created: string;
  last_used: string | null;
};

export type Member = {
  id: string;
  handle: string;
  email: string;
  role: "admin" | "member";
  locked: boolean;
  removed?: boolean;
};

export type Invite = { code: string; handle: string; created: string };

export type AgentInfo = { name: string; version: string | null; ok: boolean };

export type KeyInfo = { provider: string; masked: string | null };

export type PlanKind = "review" | "feature" | "machine" | "other";

export type PlanDoc = { path: string; markdown: string; kind: PlanKind };

export type NewRun = {
  repo: string;
  base?: string;
  agent: string;
  name?: string;
  orchestrator: "human" | "ai";
  prompt: string;
};

export type RunFile = { path: string; added: number; removed: number };

export type Repo = {
  url: string;
  name: string;
  default_branch: string | null;
  live_runs: number;
  last_run: string | null;
  read: boolean | null;
  push: boolean | null;
  error: string | null;
  /** "history" repos are only known from past runs; they were never added by hand. */
  source?: "added" | "history";
  /** Where a run starts when it names no branch; null or absent means default_branch. */
  start_branch?: string | null;
};

/** One thing that stands between a run and its pull request. */
export type Problem = { code: string; what: string; fix: string; blocks: boolean };

export type RunCheck = { base: string; problems: Problem[] };

export type RepoCheck = {
  read: boolean;
  push: boolean | null;
  default_branch: string | null;
  error: string | null;
};

export type ProviderKey = {
  provider: string;
  label: string;
  used_by: string[];
  masked: string | null;
  tested_at: string | null;
};

export type GitHost = {
  host: string;
  connected: boolean;
  login?: string;
  last4?: string;
  source?: string;
  oauth: boolean;
  error?: string;
};

export type GitHostSaved = { host: string; login: string | null; last4: string | null; works: boolean; message: string };

export type WebhookEvent = "started" | "waiting" | "complete" | "done" | "failed";

export type Webhook = {
  id: string;
  url: string;
  events: WebhookEvent[];
  last_status: number | null;
  last_at: string | null;
};

export type Lesson = {
  id: string;
  text: string;
  state: "pending" | "approved" | "withdrawn"; // as the lessons API sends it
  from_run: string | null;
  by: string | null;
  at: string;
};

export type PersonStat = {
  handle: string;
  removed: boolean;
  started: number;
  done: number;
  done_rate: number;
  minutes_saved: number;
  pushed: number;
};

export type Stats = {
  runs: number;
  done: number;
  failed: number;
  cancelled: number;
  median_min: number;
  cost_usd: number;
  by_agent: {
    agent: string;
    runs: number;
    done: number;
    median_min: number;
    cost_usd: number;
  }[];
  by_tier: {
    tier: string;
    tasks: number;
    first_pass: number;
    avg_min: number;
  }[];
  people?: PersonStat[];
};

export type Workspace = {
  name: string;
  members: number;
  admins: string[];
  live_runs: number;
  runs_30d: number;
  created: string;
};

export type AuditEntry = {
  at: string;
  actor: string;
  action: string;
  target: string;
};

export type AgentToken = {
  agent: string;
  version: string | null;
  installed: boolean;
  masked: string | null;
  set_by: string | null;
  tested_at: string | null;
  ready: boolean;
  hint: string;
};

// Analytics shapes served by /web/api/analytics.
export type RunMetric = {
  run_id: string;
  workspace: string;
  started_by: string;
  owner: string;
  agent: string;
  repo: string;
  outcome: "done" | "failed" | "cancelled";
  created: string;
  ended: string;
  queued_min: number;
  running_min: number;
  waiting_min: number;
  total_min: number;
  human_wait_min: number;
  nudges: number;
  questions: number;
  pushed: boolean;
  files_changed: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number | null;
};

export type GroupBy = "person" | "agent" | "repo" | "day" | "week";
export const GROUP_BYS: GroupBy[] = ["person", "agent", "repo", "day", "week"];

export type Group = {
  key: string;
  runs: number;
  done: number;
  failed: number;
  cancelled: number;
  done_rate: number;
  total_min: number;
  human_wait_min: number;
  cost_usd: number | null;
  tokens_in: number;
  tokens_out: number;
  pushed: number;
  removed?: boolean;
};

/** `failed`: nothing was loaded, so the empty list says nothing about the range. */
export type Grouped = { groups: Group[]; error?: string; failed?: boolean };
export type Raw = { rows: RunMetric[]; next: string | null; error?: string };
