# Contributing

## Setting up

The tool needs Python 3.12 or later and Harbor 0.25.0. Development needs [uv](https://docs.astral.sh/uv/).

```bash
uv run --no-project --with pytest --with pyyaml python -m pytest tests      # the offline tests
tools/build.sh                                                               # dist/ and the site's source in site/
```

The offline tests need neither Harbor nor Docker. They stand in for Harbor with a small script that records the job
file it is given, and for SSH with a script that runs the other side on this machine.

The smoke test needs an x86_64 machine with Docker and Harbor 0.25.0:

```bash
smoke/run.sh /tmp/smoke claude-code codex antigravity
```

Every trial uses a deliberately invalid key, so it ends in the endpoint's refusal and spends nothing. Never run real
model rollouts to test the tool.

## The documentation site

The site is built from `README.md`, `CHANGELOG.md`, `CONTRIBUTING.md` and `docs/`; nothing generated is committed.
`python3 tools/site.py site` writes it locally. `mcp/server.py` is the documentation's MCP server, published with the
site. It uses the standard library only, so that it runs from its address without an install.

## What belongs in the tool

The tool is a thin layer over Harbor. A change belongs here when:

- it changes what goes into the job file, or what is checked before Harbor starts;
- it reads what Harbor wrote, to report, regrade or fetch it;
- more than one dataset needs it.

Anything Harbor does stays Harbor's: building environments, running agents, network rules, verifiers, records. If
Harbor lacks something, propose it to Harbor. Every run must still write a job file that plain `harbor run -c` can
repeat.

A setting that only one dataset uses belongs in that dataset's file, through the general keys (`[job]`, a profile's
`env`, `kwargs`, `agent`), not as a new key here.

## The agents

The agents' `import_path`s are part of every dataset's job files and records. Never rename them, and never change
what they do in a trial, other than copying the harness in. Run the smoke test after any change to them.

## Writing

Documentation is in plain English: short sentences, plain words, and nothing of the project's history in user-facing
pages. The changelog says what changed and what a user must do about it.

## Releases

1. Set `__version__` in `rollout_harness/__init__.py` and add the release to `CHANGELOG.md`.
2. Run the offline tests and the smoke test.
3. Build with `tools/build.sh`, which gives the same bytes for the same source.
4. Tag `v<version>`, and attach the wheel to the GitHub release of that tag.
