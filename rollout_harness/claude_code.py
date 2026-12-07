"""Claude Code for Harbor, copied into the task's container from the host.

Harbor's own claude-code agent installs Claude Code inside the container at setup. Wherever curl, bash, Node.js, npm or
procps is missing, it first installs it with the image's package manager, which needs package archives on the
container's network; on an image without Node.js that adds some five hundred packages, a C compiler among them, to the
image the task was built and checked on. This agent replaces that one step and nothing else: the host fetches Claude
Code's build once per version and platform, checks it against the release's manifest, and copies it into the container,
laid out as Anthropic's native installer lays it out. Harbor's own agent does all the rest, from the command it runs to
the trajectory it records, and the agent keeps its name, claude-code.

    import_path: rollout_harness.claude_code:ClaudeCode      (the folder that holds rollout_harness on PYTHONPATH)
    kwargs: {version: "2.1.283"}                         a fixed version is required
"""

from __future__ import annotations

import asyncio
import shlex

from harbor.agents.installed.claude_code import ClaudeCode as HarborClaudeCode

from rollout_harness._container import platform, upload
from rollout_harness._releases import cached, claude_platform, fetch_claude


class ClaudeCode(HarborClaudeCode):
    async def install(self, environment) -> None:
        if not self._version:
            raise ValueError("the job configuration fixes no version of Claude Code (the agent's kwargs: version)")
        if await self._installed_claude_satisfies_version(environment):
            return
        name = claude_platform(await platform(environment))
        version = self._version
        binary = await asyncio.to_thread(cached, "claude", version, name, lambda: fetch_claude(version, name))
        staged = await upload(self, environment, binary, "claude")
        quoted = shlex.quote(version)
        # The native installer's layout: the version's binary in ~/.local/share/claude/versions/, linked from ~/.local/bin
        await self.exec_as_agent(
            environment,
            command=(
                "set -eu; "
                'versions="$HOME/.local/share/claude/versions"; mkdir -p "$versions" "$HOME/.local/bin"; '
                f'cp {staged} "$versions/"{quoted}; chmod 0755 "$versions/"{quoted}; '
                f'ln -sfn "$versions/"{quoted} "$HOME/.local/bin/claude"; '
                "grep -qs '.local/bin' \"$HOME/.bashrc\" "
                "|| echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> \"$HOME/.bashrc\"; "
                '"$HOME/.local/bin/claude" --version'
            ),
        )
        await self.exec_as_root(environment, command=f"rm -f {staged}")
        if not await self._installed_claude_satisfies_version(environment):
            raise RuntimeError(f"Claude Code {version} was copied in, but does not report that version")
