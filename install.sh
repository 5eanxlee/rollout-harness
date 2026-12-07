#!/usr/bin/env bash
# Install rollout-harness into a dataset, or upgrade it: <dataset>/internal/harness/ receives rollout_harness/ unaltered, and its
# README records the release and the commit. The copy is never edited; it is replaced by installing again.
#
#   install.sh <dataset root>
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="${1:?usage: install.sh <dataset root>}"
[[ -d "$root" ]] || { echo "no folder $root" >&2; exit 2; }
root="$(cd "$root" && pwd)"
version="$(tr -d '[:space:]' < "$here/VERSION")"
commit="$(git -C "$here" rev-parse HEAD 2>/dev/null)" || { echo "rollout-harness has no commit to install" >&2; exit 1; }
if [[ -n "$(git -C "$here" status --porcelain -- rollout_harness VERSION)" ]]; then
  echo "rollout_harness/ or VERSION has uncommitted changes: commit them first, so that the copy is a release" >&2
  exit 1
fi
target="$root/internal/harness"
mkdir -p "$target"
rm -rf "$target/rollout_harness"
git -C "$here" archive "$commit" rollout_harness | tar -x -C "$target"
cat > "$target/README.md" <<EOF
# Harness

The agents our own Harbor runs use, so that the tasks hold nothing of any harness. This folder is an installed copy of
rollout-harness $version, commit $commit, whose source is \`~/RL-envs/rollout-harness\` (its README describes every agent). It is
never edited here, and is replaced by installing again:

\`\`\`bash
~/RL-envs/rollout-harness/install.sh <this dataset's root>
\`\`\`

The dataset's job configurations name its agents, such as \`import_path: rollout_harness.claude_code:ClaudeCode\` with a
fixed \`version\`, and add no host to the sandbox's network at setup, since each harness is copied into the container
from the host. Every run puts this folder on \`PYTHONPATH\`:

\`\`\`bash
PYTHONPATH=internal/harness harbor run -c <job configuration>.yaml -p tasks/<task>
\`\`\`
EOF
echo "installed rollout-harness $version ($commit) in $target"
