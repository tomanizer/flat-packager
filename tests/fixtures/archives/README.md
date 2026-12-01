# Golden archive fixtures

Archives written by **released** versions of flat-packager, used by
`tests/test_golden_archives.py` to check that the current code still restores
every archive that earlier releases wrote (the promise in
[docs/FORMAT.md §8](../../../docs/FORMAT.md#8-versioning-policy)).

Each archive is packed from the canonical tree in `tests/golden_tree.py`:
ASCII and non-ASCII text, a 3000-byte binary file, an empty file, an
executable file, a dotfile, a non-ASCII file name, an empty directory and a
symlink.

| Fixture | Made with | `flat-pack` flags |
|---|---|---|
| `0.4.2/v1-base64.flat.txt` | 0.4.2 | `--format-version 1` |
| `0.4.2/v2-base64.flat.txt` | 0.4.2 | `--chunk-size 1024` |
| `0.4.2/v2-base64.flat.txt.gz` | 0.4.2 | `--chunk-size 1024 --compress gzip` |
| `0.5.2/v1-utf8.flat.txt` | 0.5.2 | `--format-version 1` |
| `0.5.2/v2-auto.flat.txt` | 0.5.2 | `--chunk-size 1024` |
| `0.5.2/v2-auto.flat.txt.gz` | 0.5.2 | `--chunk-size 1024` (gzip from the `.gz` suffix) |

## Rules

- **Never edit or regenerate an existing fixture.** If one stops restoring,
  the reader broke compatibility: fix the reader. `SHA256SUMS` pins every
  fixture's bytes, and `.gitattributes` stops git from converting line endings.
- **Never change `tests/golden_tree.py`.** The fixtures were made from it.
- Add fixtures only for a release that writes something the existing ones
  don't cover (a new encoding, record type or format version). Add its
  variants to `scripts/make_golden_archives.sh`, then run:

  ```bash
  scripts/make_golden_archives.sh X.Y.Z
  ```

  The script installs `flat-packager==X.Y.Z` from PyPI into a throwaway venv,
  packs the tree outside any git repository, and updates `SHA256SUMS`. Then
  add the new rows to the table above and to `EXPECTED_FIXTURES` in
  `tests/test_golden_archives.py`.
