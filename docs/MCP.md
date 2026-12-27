# MCP Integration

FTreeKG ships its own MCP server, `ftreekg mcp`, and a Claude Code plugin
that starts it.

This document covers four things: the FTreeKG server itself, the Claude
Code plugin, how FTreeKG developers get the servers for this checkout,
and the federated KGRAG alternative.

---

## The FTreeKG MCP server

```bash
ftreekg mcp --repo /path/to/tree                                 # stdio (default)
ftreekg mcp --repo /path/to/tree --transport streamable-http --port 8765
ftreekg mcp --manifest                                           # list the tools as JSON
```

`ftreekg-mcp` is the same command under its older name. The server is
built on the fleet's shared base, `kg_utils.mcp`, so the first five tools
have the same names and arguments on every fleet KG server:

| Tool | Description |
|---|---|
| `stats()` | Node and edge counts by kind and relation, plus `total_size_bytes` and `size_by_top_dir` -- start here |
| `query(q, k, hop, max_nodes, rels)` | Semantic search; ranked filesystem nodes and the edges among them. `hop=1` adds a matched directory's entries |
| `pack(q, k, hop, max_nodes, rels)` | Same search, emitting per-node metadata blocks as Markdown (kind, path, size, EXIF prose), each under its relevance line |
| `get_node(node_id)` | One node: kind, path, size and decoded metadata |
| `neighbors(node_id, rels, direction, limit)` | A node's edges and the nodes at their far ends: a directory's entries (`direction="out"`), a file's parent (`"in"`) |
| `analyze_tree()` | Render the full Markdown analysis report |

`hop` defaults to 0 here, so `query` and `pack` return only the semantic
matches unless asked to expand.

Options: `--repo`, `--db` (default `.filetreekg/graph.sqlite`),
`--vectors` (default derived next to the graph), `--model`, `--transport`
(`stdio` or `streamable-http`), `--host`, `--port`, `--manifest`. A
relative `--db` or `--vectors` is taken from `--repo`.

A tree with no graph is refused at session start rather than served
empty, so build first:

```bash
ftreekg build --repo .
```

Queries degrade gracefully. When no vector index is present, `query`
and `pack` fall back to a substring `LIKE` match over `qualname`,
`kind`, `docstring`, and the JSON `metadata` column -- so an EXIF
description is still reachable without embeddings.

---

## Claude Code plugin

In Claude Code, the `ftreekg` plugin replaces a `.mcp.json` entry. It
starts the server for the open project and adds the `ftreekg` skill.

1. Install the tool globally. The plugin runs it and never installs Python:

   ```bash
   uv tool install ftree-kg
   ```

2. Add the fleet marketplace and install the plugin:

   ```
   /plugin marketplace add Flux-Frontiers/KGRAG
   /plugin install ftreekg@flux-frontiers
   ```

3. In `/plugin`, turn on auto-update for the `flux-frontiers` marketplace.

Under the plugin, tools are named `mcp__plugin_ftreekg_ftreekg__<tool>` and
the skill `ftreekg:ftreekg`. Remove any `ftreekg` entry from the project's
`.mcp.json`, or Claude Code starts the server twice. In a tree with no
graph, the server starts and each tool call returns an error until you run
`ftreekg build`.

## Codex plugin

The same plugin installs in Codex. Install the tool globally as above, then:

```bash
codex plugin marketplace add Flux-Frontiers/KGRAG
codex plugin add ftreekg@flux-frontiers
```

Remove any `[mcp_servers.ftreekg]` entry from `.codex/config.toml`: it takes
precedence over the plugin's server. The plugin forwards `FTREEKG_REPO`,
`KG_EMBED_DEVICE` and `KGRAG_MODEL_DIR` from your environment.

## Regenerating the plugin

To regenerate the plugin's files after changing a tool, run
`ftreekg mcp --write-plugin plugin` from the repo root;
`tests/test_plugin.py` fails until you do.

---

## Local `.mcp.json` (this repo)

The `.mcp.json` at the project root defines no servers. In this checkout,
three Claude Code plugins from the `flux-frontiers` marketplace provide
three read-only servers that index this very repo:

```
/plugin marketplace add Flux-Frontiers/KGRAG
/plugin install pycodekg@flux-frontiers
/plugin install dockg@flux-frontiers
/plugin install ftreekg@flux-frontiers
```

What that gets you, working in FTreeKG:

- **`pycodekg`** — the PyCodeKG server pointed at FTreeKG's own Python
  source. `stats`, `query`, `pack`, `get_node`, `neighbors`, then
  `callers`, `explain`, `centrality`, `analyze_repo`, snapshots, and
  the rest. This is how Claude navigates the FTreeKG codebase.
- **`dockg`** — the DocKG server pointed at FTreeKG's documentation
  corpus, with the same five canonical tools. This is how Claude finds
  prose from the README, docs/, and CHANGELOG.
- **`ftreekg`** — this repo's own filesystem graph, dogfooding the server
  described above.

To activate: install each tool globally (`uv tool install pycode-kg`,
`uv tool install doc-kg`, and `uv tool install ftree-kg`), build the
indices (`pycodekg build --repo .`, `dockg build --repo .`, and
`ftreekg build --repo .`), then start a new Claude Code session. All three
servers come up read-only: they query existing indices and never write
back.

### Other providers

Provider configuration mirrors the patterns documented in
`pycode_kg/docs/MCP.md` and `doc_kg/docs/MCP.md`:

- **Claude Code / Kilo Code** — per-repo `.mcp.json` with a `ftreekg`
  entry pointing at `ftreekg mcp --repo .`.
- **GitHub Copilot** — per-repo `.vscode/mcp.json` with an absolute
  `--db` and `--vectors` to satisfy Copilot's no-cwd-inheritance
  behavior.
- **Claude Desktop** — global `claude_desktop_config.json` with an
  absolute path to the `ftreekg-mcp` venv binary.
- **Cline** — global, per-repo-keyed entry under
  `cline_mcp_settings.json` (`ftreekg-<repo-name>`).

---

## Without a server: the CLI

Every tool has a CLI equivalent, and each invocation opens the SQLite
store, runs the lookup, and exits — no daemon required:

```bash
ftreekg query "config files" -k 8     # -> query
ftreekg pack  "large images"  -k 8    # -> pack
ftreekg status                        # -> stats
ftreekg analyze                       # -> analyze_tree
```

This is a first-class path, not a fallback — useful for one-shot lookups
and for agents that prefer a Bash tool call to an MCP round-trip.

---

## Federated alternative: KGRAG

KGRAG also exposes `FileTreeKG` to MCP clients **via federation**.
Once the FTreeKG instance is registered with `kgrag`, the
`kgrag.query(q, kinds=["filetree"])` path returns FTreeKG hits inside
the same `CrossHit` / `CrossSnippet` envelope as PyCodeKG and DocKG
results — and the KGRAG MCP server makes that available to Claude as its
`query` tool.

```python
from kg_rag import KGRAG

kgrag = KGRAG()
# Filesystem context only
fs_hits = kgrag.query("config files", kinds=["filetree"])
# Cross-graph: code + docs + filesystem in one query
combined = kgrag.query("how do we ship releases",
                       kinds=["code", "doc", "filetree"])
```

Prefer this when an agent needs filesystem context *alongside* code or
docs — one federation layer instead of three server registrations. Prefer
`ftreekg mcp` when the filesystem tree is the subject rather than a
supporting cast.

---

## See also

- [CLI.md](CLI.md) — full `ftreekg` command reference
- [SCHEMA.md](SCHEMA.md) — node and edge schema (what the MCP tools
  return)
- [pipeline.md](pipeline.md) — how the index is built (what the MCP
  server queries against)
- [pycode_kg's `docs/MCP.md`](https://github.com/Flux-Frontiers/pycode_kg/blob/main/docs/MCP.md)
  — the canonical multi-provider MCP setup template
- [doc_kg's `docs/MCP.md`](https://github.com/Flux-Frontiers/doc_kg/blob/main/docs/MCP.md)
  — same template adapted for a document corpus
