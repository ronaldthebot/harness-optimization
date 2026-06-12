# Future Work

Deferred items, captured so they are not lost. None of these are implemented yet.

## CourtListener MCP for legal research

The hosted [CourtListener MCP](https://mcp.courtlistener.com) (Free Law Project) exposes
case-law search, citation verification, dockets, judges, and oral-argument data over
Streamable HTTP with OAuth 2.0. Wiring it in as an extra agent tool could help on
`research` work_type tasks.

Tension to resolve first: LAB tasks are **closed-universe** (everything needed is in the
data room) and agent runs execute in a `--network=none` Podman sandbox. Adding the MCP
therefore requires either:

- relaxing the sandbox to allow egress only to `mcp.courtlistener.com`, or
- running the agent without the sandbox (host mode) for MCP-enabled runs, or
- enabling the MCP only for `research`-type tasks.

There is also a methodological question: external research is arguably out-of-distribution
for a closed-universe benchmark and could help or hurt depending on the task. Recommend
gating it behind a flag and measuring its effect on the `research` slice specifically.

## Additional comparison harnesses

We currently compare LAB-vanilla vs **Goose**. Other harnesses to add later, each driven by
DeepSeek-V4-Pro on the same closed workspace + task prompt, scored with the identical LAB
judge:

- **Pi** (open-source agent CLI)
- **OpenCode**
- **mini-swe-agent**
- **ReAct** (a minimal baseline scaffold)

## Podman on macOS (applehv) stability

The macOS `applehv` VM proved fragile under concurrent `podman run` calls during sweeps
(the VM wedges into "Currently starting"). A single container is stable. Options for
full-fidelity sandboxed sweeps on macOS:

- run the podman path at low parallelism (`--parallel 1`), or
- install `podman-mac-helper`, or
- run sweeps on a Linux host (podman is daemonless there and far more robust).

`--no-sandbox` host mode is faithful to LAB behavior except for container isolation and is
the recommended local default over synthetic benchmark data.

## Judge auth alternatives

The judge runs on an Anthropic API key (LAB default `claude-sonnet-4-6`). If a key-free
setup is ever required, the cleanest option is an HF-billed DeepSeek judge rather than an
OAuth hack; note it diverges from LAB's published numbers.
