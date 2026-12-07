"""Fetching a harness's release on the host: platform names, checks against the release's own digests, and the cache.

Nothing here imports Harbor, so it can be tested anywhere. Each harness names its builds in its own way, and each
function below follows the harness's own installer: Anthropic's bootstrap.sh for Claude Code, npm's platform packages
for Codex, and Google's install.sh for the Antigravity CLI.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import io
import json
import os
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

FETCH_TIMEOUT_S = 600

CLAUDE_RELEASES = "https://downloads.claude.ai/claude-code-releases"
CODEX_REGISTRY = "https://registry.npmjs.org/@openai/codex"
ANTIGRAVITY_SERVICE = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app"

_ARCH = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}


@dataclass(frozen=True)
class Platform:
    """The container's machine, as `uname -m` gives it, and whether its C library is musl."""

    machine: str
    musl: bool

    @property
    def arch(self) -> str:
        try:
            return _ARCH[self.machine]
        except KeyError:
            raise RuntimeError(f"no harness build for the machine {self.machine!r}") from None


def claude_platform(where: Platform) -> str:
    """linux-x64, linux-arm64, linux-x64-musl or linux-arm64-musl, as bootstrap.sh names them."""
    return f"linux-{where.arch}" + ("-musl" if where.musl else "")


def codex_platform(where: Platform) -> str:
    """linux-x64 or linux-arm64: Codex's Linux builds are linked statically against musl, so libc does not matter."""
    return f"linux-{where.arch}"


def antigravity_platform(where: Platform) -> str:
    """linux_amd64, linux_arm64, linux_amd64_musl or linux_arm64_musl, as install.sh names them."""
    arch = {"x64": "amd64", "arm64": "arm64"}[where.arch]
    return f"linux_{arch}" + ("_musl" if where.musl else "")


def cache_root() -> Path:
    return Path(os.environ.get("ROLLOUT_HARNESS_CACHE") or Path.home() / ".cache" / "rollout-harness")


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "rollout-harness"})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S) as response:
        return response.read()


def get_json(url: str) -> dict:
    return json.loads(get(url))


def check(data: bytes, algorithm: str, expected: str, what: str) -> None:
    """Raise unless the data's digest is the one its release gives, as hex or as npm's `sha512-<base64>`."""
    digest = hashlib.new(algorithm, data)
    if expected.startswith(f"{algorithm}-"):
        found = f"{algorithm}-" + base64.b64encode(digest.digest()).decode()
    else:
        found, expected = digest.hexdigest(), expected.lower()
    if found != expected:
        raise RuntimeError(f"{what}: {algorithm} {found}, but its release gives {expected}")


def cached(harness: str, version: str, platform: str, fetch: Callable[[], bytes], filename: str | None = None) -> Path:
    """A harness's build, as one file: from the host's cache, or fetched, and checked by `fetch`, the first time.

    A lock keeps the trials and processes of one host from fetching the same build twice at once.
    """
    folder = cache_root() / harness / version / platform
    binary = folder / (filename or harness)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not binary.is_file():
            data = fetch()
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as part:
                part.write(data)
            os.chmod(part.name, 0o755)
            os.replace(part.name, binary)
    return binary


def fetch_claude(version: str, platform: str) -> bytes:
    """Claude Code's binary, checked against the release's manifest.json, as bootstrap.sh checks it."""
    manifest = get_json(f"{CLAUDE_RELEASES}/{version}/manifest.json")
    expected = (manifest.get("platforms", {}).get(platform) or {}).get("checksum")
    if not expected:
        raise RuntimeError(f"Claude Code {version}'s manifest lists no {platform} build")
    data = get(f"{CLAUDE_RELEASES}/{version}/{platform}/claude")
    check(data, "sha256", expected, f"Claude Code {version} for {platform}")
    return data


CODEX_TRIPLES = {"linux-x64": "x86_64-unknown-linux-musl", "linux-arm64": "aarch64-unknown-linux-musl"}


def codex_triple(platform: str) -> str:
    """The target triple under which npm's platform package holds Codex's build."""
    try:
        return CODEX_TRIPLES[platform]
    except KeyError:
        raise RuntimeError(f"no Codex build for {platform}") from None


def check_codex_package(tarball: bytes, platform: str, what: str) -> None:
    """Raise unless the platform package holds Codex's native binary at package/vendor/<triple>/bin/codex."""
    binary = f"package/vendor/{codex_triple(platform)}/bin/codex"
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
        try:
            member = archive.getmember(binary)
        except KeyError:
            raise RuntimeError(f"{what}: the package holds no {binary}") from None
        if not member.isfile():
            raise RuntimeError(f"{what}: {binary} is not a file")


def fetch_codex(version: str, platform: str) -> bytes:
    """npm's platform package of Codex, such as @openai/codex@0.172.0-linux-x64, checked by the registry's sha512.

    The package's vendor/<triple>/ folder is Codex as npm installs it: its native binary in bin/, with the helpers and
    resources beside it that the binary finds from its own place. The container unpacks that folder whole.
    """
    what = f"Codex {version} for {platform}"
    dist = get_json(f"{CODEX_REGISTRY}/{version}-{platform}").get("dist") or {}
    if not dist.get("tarball") or not dist.get("integrity"):
        raise RuntimeError(f"{what}: npm lists no tarball with an integrity digest")
    tarball = get(dist["tarball"])
    check(tarball, "sha512", dist["integrity"], what)
    check_codex_package(tarball, platform, what)
    return tarball


def antigravity_binary(payload: bytes, url: str, what: str) -> bytes:
    """The `agy` binary: the payload itself, or the `antigravity` member of a .tar.gz payload, as install.sh takes it."""
    if ".tar.gz" not in url:
        return payload
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        try:
            extracted = archive.extractfile("antigravity")
        except KeyError:
            raise RuntimeError(f"{what}: the archive holds no `antigravity`") from None
        assert extracted is not None
        return extracted.read()


def fetch_antigravity(version: str, platform: str) -> bytes:
    """The Antigravity CLI's build, checked against its manifest's sha512.

    Google's release service offers only its latest build, so a pinned version must be the latest when a host first
    fetches it; once in a host's cache, it is served from there.
    """
    what = f"Antigravity CLI {version} for {platform}"
    manifest = get_json(f"{ANTIGRAVITY_SERVICE}/manifests/{platform}.json")
    latest = manifest.get("version")
    if latest != version:
        raise RuntimeError(
            f"{what}: Google's release service offers only its latest build, {latest}, and this host's cache has no "
            f"{version}. Pin {latest}, or put the {version} build at {cache_root() / 'agy' / version / platform / 'agy'}."
        )
    payload = get(manifest["url"])
    check(payload, "sha512", manifest["sha512"], what)
    return antigravity_binary(payload, manifest["url"], what)
