"""Offline tests of rollout_harness._releases: platform names, digests, the cache and the binaries' extraction."""

import base64
import hashlib
import io
import os
import stat
import tarfile

import pytest

from rollout_harness import _releases as r


def tarball(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


@pytest.mark.parametrize(
    "machine, musl, claude, codex, agy",
    [
        ("x86_64", False, "linux-x64", "linux-x64", "linux_amd64"),
        ("x86_64", True, "linux-x64-musl", "linux-x64", "linux_amd64_musl"),
        ("aarch64", False, "linux-arm64", "linux-arm64", "linux_arm64"),
        ("arm64", True, "linux-arm64-musl", "linux-arm64", "linux_arm64_musl"),
    ],
)
def test_platform_names(machine, musl, claude, codex, agy):
    where = r.Platform(machine=machine, musl=musl)
    assert (r.claude_platform(where), r.codex_platform(where), r.antigravity_platform(where)) == (claude, codex, agy)


def test_an_unknown_machine_is_refused():
    with pytest.raises(RuntimeError, match="riscv64"):
        r.claude_platform(r.Platform(machine="riscv64", musl=False))


def test_check_takes_hex_and_npm_integrity():
    data = b"binary"
    r.check(data, "sha256", hashlib.sha256(data).hexdigest().upper(), "x")
    r.check(data, "sha512", "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode(), "x")
    with pytest.raises(RuntimeError, match="its release gives"):
        r.check(data, "sha256", "0" * 64, "x")
    with pytest.raises(RuntimeError, match="its release gives"):
        r.check(data, "sha512", "sha512-AAAA", "x")


def test_the_cache_fetches_a_build_once(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLLOUT_HARNESS_CACHE", str(tmp_path))
    calls = []

    def fetch():
        calls.append(1)
        return b"#!/bin/sh\n"

    first = r.cached("claude", "2.1.283", "linux-x64", fetch)
    second = r.cached("claude", "2.1.283", "linux-x64", fetch)
    assert first == second == tmp_path / "claude" / "2.1.283" / "linux-x64" / "claude"
    assert calls == [1]
    assert stat.S_IMODE(os.stat(first).st_mode) == 0o755


def test_a_failed_fetch_leaves_nothing_cached(tmp_path, monkeypatch):
    monkeypatch.setenv("ROLLOUT_HARNESS_CACHE", str(tmp_path))

    def fetch():
        raise RuntimeError("checksum")

    with pytest.raises(RuntimeError):
        r.cached("codex", "0.172.0", "linux-x64", fetch)
    assert not (tmp_path / "codex" / "0.172.0" / "linux-x64" / "codex").exists()


def test_the_codex_package_must_hold_the_native_binary_under_its_triple():
    assert r.codex_triple("linux-x64") == "x86_64-unknown-linux-musl"
    assert r.codex_triple("linux-arm64") == "aarch64-unknown-linux-musl"
    package = tarball(
        {
            "package/package.json": b"{}",
            "package/vendor/x86_64-unknown-linux-musl/bin/codex": b"native",
            "package/vendor/x86_64-unknown-linux-musl/codex-path/rg": b"rg",
        }
    )
    r.check_codex_package(package, "linux-x64", "x")
    with pytest.raises(RuntimeError, match="holds no package/vendor/aarch64"):
        r.check_codex_package(package, "linux-arm64", "x")
    with pytest.raises(RuntimeError, match="no Codex build"):
        r.codex_triple("linux-riscv64")


def test_the_antigravity_binary_is_the_payload_or_its_archive_member():
    assert r.antigravity_binary(b"agy", "https://example/agy", "x") == b"agy"
    archive = tarball({"antigravity": b"agy", "README": b"readme"})
    assert r.antigravity_binary(archive, "https://example/agy.tar.gz", "x") == b"agy"
    with pytest.raises(RuntimeError, match="no `antigravity`"):
        r.antigravity_binary(tarball({"README": b""}), "https://example/agy.tar.gz", "x")


def test_antigravity_refuses_a_version_the_service_no_longer_offers(monkeypatch):
    monkeypatch.setattr(r, "get_json", lambda url: {"version": "1.2.3", "url": "u", "sha512": "s"})
    with pytest.raises(RuntimeError, match="offers only its latest build, 1.2.3"):
        r.fetch_antigravity("1.2.2", "linux_amd64")
