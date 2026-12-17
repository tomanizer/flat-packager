# Running an agent development session

Start with one coordinator. The maintainer sets the scope, permissions and
stopping point for each run. For example, after authorising a pilot:

> Run Level 1 for the named ready issues only. Delegate independent tasks
> to separate workers, obtain fresh independent review, and prepare each
> PR for my merge. Stop at handoff or when all remaining work is blocked.

## Authority and risk

| Level | Who can merge after all checks pass? |
| --- | --- |
| 1 (default) | The maintainer. Agents prepare PRs, fix findings and report readiness. |
| 2 | Agents may also merge explicitly authorised low-risk prose or routine test additions. |
| 3 | Agents may also merge explicitly authorised routine implementation changes. |

Higher levels require an explicit maintainer grant for the run. A label,
a prior run or green CI cannot raise the level. Use the more restrictive
rule if scope or risk is unclear.

Always leave sensitive changes for human merge. This includes path handling,
restore or overwrite behaviour, credential handling, compatibility promises,
public defaults, CI, agent permissions, dependencies and release machinery.
Changes that weaken tests or alter golden data require maintainer review.
Routine changes are localised, reversible and preserve these boundaries.
Do not tag, publish, approve deployments, bypass protections or change access
as part of backlog processing.

An agent using the maintainer's login has the same GitHub identity. Level 1
is an operating rule. For unattended enforcement use a separate identity
without merge, administration or deployment approval authority. A reviewer
agent's verdict is evidence for the maintainer, not a GitHub approval.

## Claim and recover work

1. Fetch origin and inspect open PRs, reviews, branch tips, worktrees and
   issue labels. Resume in-scope work before starting anything new. Use
   GitHub for progress and link the PR to its issue. Skip parent epics.
2. Select unblocked ready issues in the authorised milestone or allowlist.
   Respect dependencies first, then P0, P1, P2 and lowest issue number.
   Require acceptance criteria, verification steps and a clear scope.
3. Run only one coordinator per repository. Labels are not locks. Before
   enabling overlapping schedules, add a shared exclusive lock. If another
   coordinator may be running, stop claiming work. Recheck each issue and
   existing branch or PR before replacing its status label.
4. Keep priority, area and type labels intact. Use one workflow label per
   active issue. A maintainer authorises entry or re-entry into the queue.

| Status | Meaning and next step |
| --- | --- |
| `agent:ready` | Authorised for selection. The coordinator claims it before delegation. |
| `agent:working` | Record the branch and run identifier on the issue. Reuse the existing branch on recovery. |
| `agent:review` | Link the open PR and track fixes there. This state alone does not mean ready to merge. |
| `agent:blocked` | Record the reason, evidence, last SHA and decision or dependency needed. Continue independent work. |

If interrupted, compare recorded SHAs and inspect uncommitted changes.
Resume only after confirming ownership and that the previous run ended.
Preserve dirty worktrees. If a PR closed without merging, investigate before
restarting or closing its issue. Never reclaim a task based on age alone.

## Implement and review

Use up to four agents including the coordinator, two implementation workers
and a reviewer. Cap concurrent implementation PRs at two. Start from
current origin/main with a branch such as `agent/123-short-topic`. Give each
worker its own worktree and environment. Serialize changes to shared files,
interfaces or fixtures. Recheck the second PR after the first merges.

Choose available models to suit the work. Suggested starting assignments
are GPT-6.3 Astra High for coordination, sensitive changes and review, and
GPT-6.2 Sol High for routine implementation. Use a fresh reviewer context
per PR. If independent review is unavailable, report the gap and request
human review. Never substitute the author's own verdict.

1. Give the worker the issue, acceptance criteria, allowed paths, base SHA
   and [quality checks](QUALITY.md). Reproduce defects before fixing them.
   Record the tests, their results and any skipped checks.
2. Ask a read-only reviewer to inspect the full base-to-head diff against
   the issue before reading the author's conclusions. Independently check
   edge cases, safety, complexity and test evidence. Report locations,
   impact and remedies. Classify findings as blocker, required or suggestion.
   Record PASS, CHANGES REQUIRED or BLOCKED with the base and head SHAs.
3. Resolve blockers and required findings. Open a linked PR with verification
   evidence and update the issue label. Use a draft if review is incomplete.
   After any push, repeat affected tests and obtain review of the new SHA.
   Reassess against current main if the base changes.

## Monitor and hand off

Check the latest head, required checks, mergeability, reviews, comments and
unresolved threads together. Diagnose failures from logs. Fix branch-related
failures and push before resolving verified findings. Resolve outdated
threads only after confirming the concern is addressed. Escalate disputes
and remaining human decisions. Do not send replies on the maintainer's
behalf without permission.

Retry confirmed transient infrastructure failures at most twice on the same
SHA. After three unsuccessful correction attempts for the same problem,
escalate for deeper diagnosis or mark blocked. Preserve evidence. Do not
retry deterministic failures blindly or wait indefinitely for permissions.

Hand off only when the [review checklist](QUALITY.md#merge-checklist)
passes, or clearly report a blocker. Give issue and PR links, branch,
reviewed SHA and verdict, tests and skips, CI, open threads, residual risks
and recommended merge order. Stop at the requested handoff unless asked to
keep watching. Revalidate the latest revision before any authorised merge.

After confirmed merge, check main CI and issue closure, remove stale workflow
labels, and clean up only owned, merged branches and clean worktrees. Keep
open PR branches intact. If main fails, pause dependent work and investigate.
