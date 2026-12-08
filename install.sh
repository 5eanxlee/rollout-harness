#!/usr/bin/env bash
# Install rollout-harness into Harbor's own uv tool environment, so that job configurations' import_path agents load
# with no PYTHONPATH, and put the rollout-harness command on PATH. Every other package installed with Harbor, such as
# the rollout monitor's collector, is kept, with its commands.
#
#   install.sh                  this checkout's version, from its GitHub release
#   install.sh 0.2.0            a released version
#   install.sh <wheel or dir>   a wheel file or URL, or a source folder (for development); a wheel file is kept
#                               in ~/.local/share/rollout-harness/wheels
#
# HARBOR_VERSION chooses Harbor's version; by default the one installed, or 0.25.0 where Harbor is not a uv tool.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="https://github.com/5eanxlee/rollout-harness"
own="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$here/rollout_harness/__init__.py" 2>/dev/null || true)"
given="${1:-$own}"
[[ -n "$given" ]] || { echo "usage: install.sh <version | wheel | folder | URL>" >&2; exit 2; }

if [[ "$given" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  requirement="rollout-harness @ $repo/releases/download/v$given/rollout_harness-$given-py3-none-any.whl"
elif [[ -f "$given" ]]; then
  # a wheel file is kept where later reinstalls of Harbor, which reinstall every package, can still find it
  wheels="${XDG_DATA_HOME:-$HOME/.local/share}/rollout-harness/wheels"
  mkdir -p "$wheels" && cp -f "$given" "$wheels/"
  requirement="rollout-harness @ file://$wheels/$(basename "$given")"
elif [[ -d "$given" ]]; then
  requirement="rollout-harness @ file://$(cd "$given" && pwd)"
else
  requirement="rollout-harness @ $given"
fi

UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
[[ -x "$UV" ]] || { echo "uv is not installed (https://docs.astral.sh/uv/)" >&2; exit 1; }
receipt="$("$UV" tool dir)/harbor/uv-receipt.toml"
installed="$("$UV" tool list 2>/dev/null | awk '$1 == "harbor" { sub(/^v/, "", $2); print $2 }')"
harbor="${HARBOR_VERSION:-${installed:-0.25.0}}"

# The packages installed with Harbor, and the ones whose commands it exposes, other than Harbor and this one.
read -r -d '' KEEP <<'PY' || true
import sys, tomllib
tool = tomllib.load(open(sys.argv[1], "rb")).get("tool", {})
skip = {"harbor", "rollout-harness"}
specs = {}
for r in tool.get("requirements", []):
    name = r.get("name")
    if not name or name in skip:
        continue
    if r.get("url"):
        spec = f"{name} @ {r['url']}"
    elif r.get("git"):
        spec = f"{name} @ git+{r['git']}"
    elif r.get("directory") or r.get("path"):
        spec = f"{name} @ file://{r.get('directory') or r.get('path')}"
    else:
        spec = name + (r.get("specifier") or "")
    if name not in specs or specs[name] == name:  # a bare name, as --with-executables-from records, never replaces a source
        specs[name] = spec
out = [a for spec in specs.values() for a in ("--with", spec)]
for name in sorted({e.get("from") for e in tool.get("entrypoints", [])} - skip - {None}):
    out += ["--with-executables-from", name]
print("\n".join(out))
PY
keep=()
if [[ -f "$receipt" ]]; then
  py="$("$UV" tool dir)/harbor/bin/python"; [[ -x "$py" ]] || py=python3   # tomllib needs Python 3.11
  while IFS= read -r arg; do [[ -n "$arg" ]] && keep+=("$arg"); done < <("$py" -c "$KEEP" "$receipt")
fi

echo "installing Harbor $harbor with $requirement${keep[*]:+, keeping ${keep[*]}}"
"$UV" tool install "harbor==$harbor" ${keep[@]+"${keep[@]}"} --with "$requirement" --with-executables-from rollout-harness \
  --force --reinstall-package rollout-harness --refresh-package rollout-harness
command -v rollout-harness >/dev/null || export PATH="$HOME/.local/bin:$PATH"
rollout-harness check
