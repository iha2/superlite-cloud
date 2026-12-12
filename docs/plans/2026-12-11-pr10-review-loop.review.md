# Review plan: adversarial review loop on PR #10

**PR:** https://github.com/iha2/superlite-cloud/pull/10 (branch `superlite/sessions/runs-dashboard-react-int`)
**Goal:** keep reviewing until the PR has no open issues. Each round: pull the review comments → fix the ones we agree with → push → reply on each original comment (fixed, or why not) → get a fresh review. Lessons from each round are kept.

## Round 1 input

Copilot's review left **37 comments**, and CI has **2 red jobs**:
- `Dockerfile.web` is built with the wrong context.
- One web test is timing-dependent on CI.

I agree with all of them, so there are no planned disagreements. A fixer may still disagree after reading the code; it will say why, and that reason becomes the reply.

## How the fixes split (no two fixers share a file)

| Group | Fixer | Comments | Main files |
|---|---|---|---|
| A security and operators | Opus | 11 | operator.py, members.py, accounts.py, stream.py, webhooks.py, operator_routes.py |
| B product routes | Sonnet | 8 | webapi/product.py, api.py, repos.py, keys.py, learning.py |
| C metrics, worker, artifacts, migrations | Sonnet | 9 | metrics.py, worker.py, engine.py, runviews.py, webapi/runs.py, files*.py, migrate.py |
| D web app and CI | Sonnet | 8 + the CI test | web/**, tests.yml, a new cookie setup route |

The headline security items, all in group A:
- Invites that stay valid after someone is promoted to operator (an account takeover).
- Webhook delivery that skips the SSRF guard.
- Workspace delete while runs are live.
- Open streams that survive a workspace delete.
- The operator count that includes deleted workspaces.

**Cross-file leftovers:** webhook event subscriptions (comment c613) touch migrate.py, webhooks.py and product.py, and group D needs group A's URL for the operator run drill-down (c303). Both go in a small second wave, after the four groups finish.

## Each round ends with

1. The full fast suite and the web tests pass locally.
2. One commit on the PR branch, then a push.
3. A reply on every original comment: `Fixed in <sha>: <what changed>` or `Not changed: <reason>`.
4. A fresh adversarial review: Copilot re-reviews the new push, plus our own read-only Claude review of the new diff. New comments start the next round.
5. Stop when a round produces no new comments we agree with and CI is green.

## Lessons

Each fixer writes the mistake patterns it saw (for example, "a client calls a route nobody built" or "metrics read a row the worker deletes"). After each round I save them as superlite lessons, so future builds get them in their briefs.

## Decisions you can change

- **Outward actions:** pushing to the PR branch and posting replies on the PR comments, as you asked. Nothing is merged.
- **Rounds:** no cap. I'll stop and ask if a round finds only disagreements, or if the same issue comes back twice.
- **Run the whole test suite at finish?** No: the fast suite plus web tests each round, and the slow end-to-end check once, at the end.
