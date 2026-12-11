/** `owner/name` from an https or git@ URL (no scheme, host, user or .git); other text is returned as is.
 *  Mirrors repo_name in src/slcloud/webapi/product.py. */
export function repoName(url: string): string {
  const path = url
    .replace(/\/+$/, "")
    .replace(/^(https?:\/\/[^/]+\/|[^@/]+@[^:]+:)/, "")
    .replace(/\.git$/, "");
  return path || url;
}

/** Canonical form of a repo reference for comparing: no scheme, user, trailing slash or .git, host lower-cased.
 *  `https://github.com/acme/web.git`, `git@github.com:acme/web` and `github.com/acme/web/` all match. */
export function canonicalRepo(url: string): string {
  let u = url.trim().replace(/\/+$/, "").replace(/\.git$/, "").replace(/\/+$/, "");
  const scp = /^[^@/]+@([^:/]+):(.+)$/.exec(u);
  if (scp) return `${scp[1].toLowerCase()}/${scp[2]}`;
  u = u.replace(/^https?:\/\//, "").replace(/^[^@/]+@/, "");
  const i = u.indexOf("/");
  return i < 0 ? u : `${u.slice(0, i).toLowerCase()}${u.slice(i)}`;
}

/** Does a run's `repo` field (a Git URL for terminal runs, a display name for older ones) belong to this repo? */
export function sameRepo(runRepo: string, repo: { url: string; name: string } | null, name: string): boolean {
  const ref = runRepo.trim();
  const expected = repo?.name ?? name;
  const isUrl = /^(?:https?:\/\/|[^@/]+@[^:/]+:)/i.test(ref);
  const isHostPath = /^(?:localhost|[^/]*[.:][^/]*)\/[^/]+\/.+/i.test(ref);
  if (!isUrl && repoName(ref) === expected) return true;
  if (repo) return canonicalRepo(ref) === canonicalRepo(repo.url);
  if (isUrl) return repoName(ref) === expected;
  if (isHostPath) return repoName(ref.slice(ref.indexOf("/") + 1)) === expected;
  return false;
}
