"""Codex for Harbor, copied into the task's container from the host.

Harbor's own codex agent installs Node.js, npm and ripgrep with the image's package manager wherever they are missing,
then, on glibc images, nvm from GitHub and Node.js 22 from nodejs.org, and Codex from npm: all inside the container, at
setup. Codex itself is a native program that needs none of them. OpenAI publishes each platform's build as a version of
the npm package, such as @openai/codex@0.172.0-linux-x64, with the registry's sha512 of it; its vendor/<triple>/ folder
holds the native binary with the helpers and resources it finds from its own place. The host fetches that package once,
checks it, and the container unpacks the folder whole into /usr/local/lib/codex, linked from /usr/local/bin/codex,
where Harbor's own install links it, so Harbor's run finds it unchanged. Codex's Linux builds are linked statically
against musl, so one serves glibc and musl images alike, and it searches with the image's ripgrep.

    import_path: rollout_harness.codex:Codex
    kwargs: {version: "0.172.0"}                         a fixed version is required
"""

from __future__ import annotations

import asyncio

from harbor.agents.installed.codex import Codex as HarborCodex

from rollout_harness._container import platform, upload
from rollout_harness._releases import cached, codex_platform, codex_triple, fetch_codex

HOME = "/usr/local/lib/codex"


class Codex(HarborCodex):
    async def install(self, environment) -> None:
        if not self._version:
            raise ValueError("the job configuration fixes no version of Codex (the agent's kwargs: version)")
        if await self._installed_codex_satisfies_version(environment):
            return
        name = codex_platform(await platform(environment))
        version = self._version
        package = await asyncio.to_thread(
            cached, "codex", version, name, lambda: fetch_codex(version, name), filename="codex.tgz"
        )
        staged = await upload(self, environment, package, "codex.tgz")
        await self.exec_as_root(
            environment,
            command=(
                "set -eu; "
                f"rm -rf {HOME}; mkdir -p {HOME} /usr/local/bin; "
                f"tar -xzf {staged} -C {HOME} --no-same-owner --strip-components=3 package/vendor/{codex_triple(name)}; "
                f"chmod -R a+rX {HOME}; ln -sfn {HOME}/bin/codex /usr/local/bin/codex; rm -f {staged}"
            ),
        )
        if not await self._installed_codex_satisfies_version(environment):
            raise RuntimeError(f"Codex {version} was copied in, but does not report that version")
