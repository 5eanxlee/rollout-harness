"""The documentation site's source, the MCP server that answers from it, and the examples the docs point to."""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from rollout_harness import __version__
from rollout_harness import dataset as dataset_mod

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


site = load("rh_site", "tools/site.py")
server = load("rh_docs_server", "mcp/server.py")
LINK = re.compile(r"\]\(([^)\s]+)\)")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("site")
    site.build(ROOT, out)
    return out


@pytest.fixture
def docs(built):
    return server.Docs(str(built / "docs.json"))


def ask(docs, method, **params):
    return server.handle(docs, {"jsonrpc": "2.0", "id": 7, "method": method, "params": params})


def call(docs, tool, **arguments):
    result = ask(docs, "tools/call", name=tool, arguments=arguments)["result"]
    return result["isError"], result["content"][0]["text"]


def test_the_site_holds_every_page_and_what_programs_read(built):
    names = [name for name, _, _, _ in site.PAGES]
    document = json.loads((built / "docs.json").read_text())
    assert [page["name"] for page in document["pages"]] == names and document["version"] == __version__
    assert all((built / f"{name}.md").read_text().startswith("---\ntitle: ") for name in names)
    assert "baseurl: /rollout-harness\n" in (built / "_config.yml").read_text()
    assert (built / "mcp.py").read_bytes() == (ROOT / "mcp" / "server.py").read_bytes()
    listed = (built / "llms.txt").read_text()
    assert all(page["url"] in listed for page in document["pages"])


def test_links_lead_to_a_page_or_to_the_repository(built):
    for page in built.glob("*.md"):
        for target in LINK.findall(page.read_text()):
            if not re.match(r"[a-z]+:|#", target):
                assert (built / target.partition("#")[0]).is_file(), f"{page.name}: {target}"


def test_every_link_to_a_section_finds_one(docs):
    docs.load()
    anchors = {page.url: {section.anchor for section in page.sections} for page in docs.pages.values()}
    checked = 0
    for page in docs.pages.values():
        for target in LINK.findall("\n".join(page.lines)):
            address, _, anchor = target.partition("#")
            if anchor and (address or page.url) in anchors:
                assert anchor in anchors[address or page.url], f"{page.name}: {target}"
                checked += 1
    assert checked > 10


def test_the_server_names_its_tools_and_finds_a_setting(docs):
    hello = ask(docs, "initialize", protocolVersion="2025-06-18", capabilities={})["result"]
    assert hello["serverInfo"]["name"] == "rollout-harness-docs"
    tools = ask(docs, "tools/list")["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["search_rollout_harness_docs", "read_rollout_harness_docs"]
    failed, found = call(docs, "search_rollout_harness_docs", query="sandbox-lifetime", limit=3)
    assert not failed and "sandbox-lifetime" in found
    failed, section = call(docs, "read_rollout_harness_docs", page="reference", section="exit status")
    assert not failed and "Harbor ran and failed" in section


def test_the_server_answers_over_its_standard_streams(built):
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "read_rollout_harness_docs"}},
    ]
    done = subprocess.run(
        [sys.executable, str(ROOT / "mcp" / "server.py"), "--docs", str(built / "docs.json")],
        input=("\n".join(map(json.dumps, lines)) + "\n").encode(),
        capture_output=True,
        timeout=60,
    )
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert done.returncode == 0 and [reply.get("id") for reply in replies] == [1, 2]
    assert "rollout-harness documentation" in replies[1]["result"]["content"][0]["text"]


@pytest.mark.parametrize("path", sorted((ROOT / "examples").rglob("*.toml")), ids=lambda p: p.name)
def test_every_example_dataset_file_loads_and_builds_its_agents(path):
    ds = dataset_mod.load(path)
    for profile in ds.profiles.values():
        agent = dataset_mod.agent_config(ds, profile)
        assert agent["import_path"] and agent["kwargs"]["version"] == ds.pins[profile.harness]


def test_the_reference_names_every_setting_and_command():
    text = (ROOT / "docs" / "reference.md").read_text()
    keys = (dataset_mod.DATASET_KEYS | dataset_mod.DEFAULT_KEYS | dataset_mod.PROFILE_KEYS | dataset_mod.REPORT_KEYS
            | dataset_mod.MONITOR_KEYS)
    assert [k for k in sorted(keys) if f"`{k}`" not in text] == []
    assert [t for t in sorted(dataset_mod.TOP) if f"`[{t}" not in text] == []
    for command in ("run", "regrade", "report", "status", "pull", "check", "monitor", "fetch", "version"):
        assert f"## `{command}`" in text
