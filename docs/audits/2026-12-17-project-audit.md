# Project audit, 17 December 2026

Scope: [c829416](https://github.com/tomanizer/flat-packager/tree/c829416)
on macOS with Python 3.11. This records one local assessment. Follow the
[roadmap](../ROADMAP.md) for current priorities.

## What worked

The local suite ran 182 tests with 173 passes, nine skips and no failures.
Coverage including branches was 91%. The wheel and source distribution built.
Packing this checkout, verifying the archive and restoring it to an empty
directory reproduced all 53 tracked files byte for byte. The audit did not
rerun the full cross-platform CI matrix.

## Findings

| Evidence at the audited revision | Recommended action |
| --- | --- |
| A POSIX file with a literal backslash in its name packed successfully. Verification rejected its path. | [#43](https://github.com/tomanizer/flat-packager/issues/43) Reject unsupported paths before replacing the output. Keep reader protections. |
| Code inspection showed the supplied source label flowing into JSONL and Markdown headers. No live credential was tested. | [#44](https://github.com/tomanizer/flat-packager/issues/44) Sanitise display metadata and test offline with synthetic labels. |
| An earlier archive inside the source tree carried a synthetic marker into a later Markdown export even when the original file was excluded. Filename checks cannot identify every copy of content. | [#45](https://github.com/tomanizer/flat-packager/issues/45) Keep exports outside the source tree and explain the limits of filename checks. [#48](https://github.com/tomanizer/flat-packager/issues/48) Warn during preview while preserving deliberate fixtures. |

The six released-writer fixtures cover v1, v2, gzip and multiple chunks.
The separate text test lowers the inline threshold to 1 KiB. The remaining
[#33](https://github.com/tomanizer/flat-packager/issues/33) question is
coverage of the default 4 MiB boundary using an older released writer.

## How much context does a reviewer need?

The following measurements used the same checkout and outputs outside it.
The last two rows compare the merge with its first parent.

| Representation | Bytes |
| --- | ---: |
| Default uncompressed JSONL | 405,822 |
| Full Markdown | 376,101 |
| Markdown limited to src and README.md | 135,377 |
| Markdown with the five changed files in full | 129,131 |
| Git diff alone | 9,275 |

A diff is compact but may omit definitions or tests a reviewer needs.
These sizes measure bytes. They do not establish token counts or user demand.
For [review documents](https://github.com/tomanizer/flat-packager/issues/50),
compare a diff, a diff with surrounding code and tests, and a full export on
three real changes. Record follow-up requests for context as well as size and
time to useful feedback.
