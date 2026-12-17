# Golden archive fixtures

Archives written by **released** versions of flat-packager, used by
`tests/test_golden_archives.py` to check that the current code still restores
every archive that earlier releases wrote (the promise in
[docs/FORMAT.md §8](../../../docs/FORMAT.md#8-versioning-policy)).

All archives except `v2-large-text` use the canonical tree in
`tests/golden_tree.py`. It contains ASCII and non-ASCII text, a 3000-byte
binary file, an empty file, an executable file, a dotfile, a non-ASCII
file name, an empty directory and a symlink.

| Fixture | Made with | `flat-pack` flags |
|---|---|---|
| `0.4.2/v1-base64.flat.txt` | 0.4.2 | `--format-version 1` |
| `0.4.2/v2-base64.flat.txt` | 0.4.2 | `--chunk-size 1024` |
| `0.4.2/v2-base64.flat.txt.gz` | 0.4.2 | `--chunk-size 1024 --compress gzip` |
| `0.5.2/v1-utf8.flat.txt` | 0.5.2 | `--format-version 1` |
| `0.5.2/v2-auto.flat.txt` | 0.5.2 | `--chunk-size 1024` |
| `0.5.2/v2-auto.flat.txt.gz` | 0.5.2 | `--chunk-size 1024` (gzip from the `.gz` suffix) |
| `0.5.2/v2-large-text.flat.txt.gz` | 0.5.2 | Defaults (gzip from the `.gz` suffix) |

## Text above the default inline limit

The separate `v2-large-text` archive contains only `large.txt`. Its 4,194,305
bytes exceed the 0.5.2 inline limit by one byte. With automatic text detection
and the default 1 MiB chunk size, the writer emitted five base64 chunks.
The last chunk contains just the newline.

To reproduce the case offline from the repository root, use Python 3.12 and
the released `v0.5.2` tag (commit `8633a8718cd6417499b72e7d5219b29a7603286e`).
These commands write to a temporary directory and leave the committed
fixture untouched.

```bash
work=$(mktemp -d)
git archive v0.5.2 src | tar -x -C "$work"
(
  cd "$work" || exit 1
  mkdir boundary
  python3.12 - <<'PY'
from pathlib import Path
with Path("boundary/large.txt").open("wb") as f:
    for char in "ABCD":
        f.write(char.encode("ascii") * 2**20)
    f.write(b"\n")
PY
  chmod 644 boundary/large.txt
  PYTHONPATH=src python3.12 -S -c 'from flat_packager.pack import main; raise SystemExit(main())' \
    boundary v2-large-text.flat.txt.gz
  shasum -a 256 boundary/large.txt
)
```

The source file SHA-256 is
`c21ac7327891cc7ce172fd20ad5d89a56ad4066859dcdddee9b7199197520ac4`.
The writer and gzip include timestamps, so `SHA256SUMS` pins the original
archive. Compare the restored bytes when reproducing the case.

## Rules

- **Never edit or regenerate an existing fixture.** If one stops restoring,
  the reader broke compatibility: fix the reader. `SHA256SUMS` pins every
  fixture's bytes, and `.gitattributes` stops git from converting line endings.
- **Never change `tests/golden_tree.py`.** The canonical fixtures were made from it.
- Add fixtures only for a release that writes something the existing ones
  don't cover (a new encoding, record type or format version). For canonical
  variants, update `scripts/make_golden_archives.sh`, then run:

  ```bash
  scripts/make_golden_archives.sh X.Y.Z
  ```

  The script installs `flat-packager==X.Y.Z` from PyPI into a throwaway venv,
  packs the tree outside any git repository, and updates `SHA256SUMS`. Then
  add the new rows to the table above and to `EXPECTED_FIXTURES` in
  `tests/test_golden_archives.py`.
