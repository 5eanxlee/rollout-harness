#!/bin/sh
# Build the wheel into dist/, and the documentation site's source into site/ (nothing here is published).
# The same source always gives the same bytes, so a release has one hash.
set -eu
cd "$(dirname "$0")/.."
rm -rf dist
SOURCE_DATE_EPOCH=1767225600 uv build --wheel --out-dir dist
sha256sum dist/*.whl 2>/dev/null || shasum -a 256 dist/*.whl
python3 tools/site.py site
