#!/usr/bin/env bash
# Generate golden archive fixtures with a released flat-packager version.
#
#   scripts/make_golden_archives.sh 0.5.2
#
# Installs flat-packager==VERSION from PyPI into a throwaway venv, builds the
# canonical tree from tests/golden_tree.py outside any git repository, and
# packs it once per variant into tests/fixtures/archives/VERSION/. Existing
# fixtures are never overwritten. See tests/fixtures/archives/README.md.
set -euo pipefail

version="${1:?usage: $0 VERSION}"
repo="$(cd "$(dirname "$0")/.." && pwd)"
out="$repo/tests/fixtures/archives/$version"

case "$version" in
  0.4.2)
    variants=(
      "v1-base64.flat.txt|--format-version 1"
      "v2-base64.flat.txt|--chunk-size 1024"
      "v2-base64.flat.txt.gz|--chunk-size 1024 --compress gzip"
    )
    ;;
  0.5.2)
    variants=(
      "v1-utf8.flat.txt|--format-version 1"
      "v2-auto.flat.txt|--chunk-size 1024"
      "v2-auto.flat.txt.gz|--chunk-size 1024"
    )
    ;;
  *)
    echo "no variants defined for $version; add them to this script first" >&2
    exit 1
    ;;
esac

if [ -e "$out" ]; then
  echo "refusing to overwrite existing fixtures: $out" >&2
  exit 1
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

python3 -m venv "$work/venv"
"$work/venv/bin/pip" install --quiet "flat-packager==$version"

PYTHONPATH="$repo/tests" python3 -c \
  'import sys, pathlib, golden_tree; golden_tree.build_tree(pathlib.Path(sys.argv[1]))' \
  "$work/golden"

mkdir -p "$out"
for variant in "${variants[@]}"; do
  name="${variant%%|*}"
  flags="${variant#*|}"
  # shellcheck disable=SC2086
  (cd "$work" && "$work/venv/bin/flat-pack" golden "$out/$name" $flags)
done

cd "$repo/tests/fixtures/archives"
find . -type f -path './*/*' ! -name README.md -print | sed 's|^\./||' | LC_ALL=C sort \
  | xargs shasum -a 256 > SHA256SUMS
echo "wrote fixtures to $out and updated SHA256SUMS"
