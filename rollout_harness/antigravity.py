"""Google's Antigravity CLI for Harbor, copied into the task's container from the host.

Harbor's own antigravity-cli agent runs Google's installer inside the container, which fetches the latest build and
pins no version. Its `binary_path` option uploads a build from the host instead, but that branch also runs
`apt-get install ca-certificates` at every setup, whether or not the image has them, which needs package archives on
the network. This agent provisions the binary as that branch does, at the same path, without the package install:
every agent image holds ca-certificates. The host fetches the build from Google's release service once per version and
platform, checks it against the release manifest's sha512 and keeps it in its cache. Harbor's agent does all the rest.

The service offers only its latest build, so a pinned version must be the latest one when a host first fetches it; a
host that already holds it keeps serving it from its cache. The model is named as `agy models` lists it, with no
provider before it, such as gemini-3.8-flash-medium.

    import_path: rollout_harness.antigravity:AntigravityCli
    kwargs: {version: "1.5.18"}                          a fixed version is required
"""

from __future__ import annotations

import asyncio

from harbor.agents.installed.antigravity_cli import AntigravityCli as HarborAntigravityCli

from rollout_harness._container import platform, upload
from rollout_harness._releases import antigravity_platform, cached, fetch_antigravity


class AntigravityCli(HarborAntigravityCli):
    async def install(self, environment) -> None:
        if not self._version:
            raise ValueError("the job configuration fixes no version of the Antigravity CLI (the agent's kwargs: version)")
        name = antigravity_platform(await platform(environment))
        version = self._version
        binary = await asyncio.to_thread(cached, "agy", version, name, lambda: fetch_antigravity(version, name))
        staged = await upload(self, environment, binary, "agy")
        # The path Google's installer and Harbor's binary_path branch install to, so Harbor's commands find it unchanged
        await self.exec_as_agent(environment, command=f"install -D -m 755 {staged} $HOME/.local/bin/agy")
        await self.exec_as_root(environment, command=f"rm -f {staged}")
        reported = await self.exec_as_agent(environment, command="$HOME/.local/bin/agy --version")
        if version not in (reported.stdout or ""):
            raise RuntimeError(f"the Antigravity CLI copied in reports {(reported.stdout or '').strip()!r}, not {version}")
