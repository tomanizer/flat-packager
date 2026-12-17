# Flat Packager roadmap

Flat Packager moves a repository through a single text file. Preserve two
clear choices. JSONL snapshots must restore the selected files faithfully.
Markdown exports help a reader understand a project and should make omissions
easy to see. Keep both workflows local with no mandatory runtime dependencies.

## Now — reliable snapshots

[Road to 1.0](https://github.com/tomanizer/flat-packager/issues/36)
tracks the release sequence.

- [0.7.0](https://github.com/tomanizer/flat-packager/milestone/2) addresses
  path validation, credentials in source metadata and guidance for sharing
  repeated exports. Keep the 0.6 Python API migration warnings.
- [1.0](https://github.com/tomanizer/flat-packager/milestone/1) completes
  compatibility testing with older archives, aligns the Python API defaults
  with the CLI and publishes the compatibility promise for readers, commands
  and Python callers. See the [format policy](FORMAT.md#8-versioning-policy)
  and [release checklist](RELEASING.md).

## Next — know what you are sharing

[Smarter repository sharing](https://github.com/tomanizer/flat-packager/issues/42)
tracks additive work for 1.x. These proposals can ship independently of 1.0.

Start with a [preview](https://github.com/tomanizer/flat-packager/issues/46)
that uses the same selection rules as a real export. For unchanged inputs,
users should see the same paths and counts without writing a file. Explain
individual decisions and flag earlier exports that may contain stale content.

Then try a reusable sharing profile, Git review documents and explicit
Markdown size budgets. Compare real reviews for missing context, document
size and the time it takes to give useful feedback. Keep estimates distinct
from measured bytes and report anything left out.

## Later — questions to explore

| User need | Possible experiment |
| --- | --- |
| Understand an unfamiliar project | Generate a repository map or a searchable offline HTML document. |
| Share an update with a returning reviewer | Compare two archives and send only changed context. |
| Repeat the same export across a team | Try declarative project settings and reproducible snapshots. |

These ideas have no release assignment. Promote one when a concrete workflow
and a measurable benefit justify it.

## How to contribute

[GitHub issues](https://github.com/tomanizer/flat-packager/issues) hold live
status. Use a parent issue for a shared outcome and a milestone for a release.
Choose a focused sub-issue with acceptance criteria and a verification step.
Link its PR, include test evidence and update the changelog for user-visible
changes. P0 means an immediate blocker, P1 a priority within the planned work
and P2 a follow-up or experiment.

See the [agent workflow](AGENT_WORKFLOW.md) for issue ownership and handoff,
and the [quality checklist](QUALITY.md) for verification.

The [December 2026 audit](audits/2026-12-17-project-audit.md) records the
evidence behind these priorities.
