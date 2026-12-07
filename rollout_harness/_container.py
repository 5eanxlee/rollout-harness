"""What the agents do in the container: tell its platform, and copy a binary in from the host."""

from __future__ import annotations

from pathlib import Path

from rollout_harness._releases import Platform

# The container's machine and C library, tested as the harnesses' own installers test them. Harbor runs a command with
# `sh -c`, so this is POSIX sh. An image without bash fails here, since every harness runs its commands in bash.
PROBE = r"""
command -v bash >/dev/null 2>&1 || { echo "the image has no bash" >&2; exit 3; }
if [ -f /lib/libc.musl-x86_64.so.1 ] || [ -f /lib/libc.musl-aarch64.so.1 ] || ldd /bin/ls 2>&1 | grep -q musl; then
  libc=musl
else
  libc=glibc
fi
echo "$(uname -m) $libc"
"""


async def platform(environment) -> Platform:
    result = await environment.exec(command=PROBE)
    if result.return_code == 3:
        raise RuntimeError("the image has no bash, which every harness runs its commands in (handbook: The Task Image)")
    if result.return_code != 0:
        raise RuntimeError(f"could not tell the container's platform: {(result.stderr or result.stdout or '').strip()}")
    machine, libc = (result.stdout or "").strip().splitlines()[-1].split()
    return Platform(machine=machine, musl=libc == "musl")


async def upload(agent, environment, binary: Path, name: str) -> str:
    """Copy a binary into the container, at a staging path that every user can read, and return the path.

    Harbor's upload_file lands a file as root and keeps the host's mode, so it is opened to the agent's user here, as
    Harbor's own antigravity-cli agent does with its binary_path.
    """
    staged = f"/tmp/.rollout-harness-{name}"
    await environment.upload_file(binary, staged)
    await agent.exec_as_root(environment, command=f"chmod 0755 {staged}")
    return staged
