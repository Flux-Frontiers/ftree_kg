<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Flux-Frontiers/ftree_kg/main/assets/ftreekg_banner.png">
    <img src="https://raw.githubusercontent.com/Flux-Frontiers/ftree_kg/main/assets/ftreekg_banner_paper.png" alt="FTreeKG" width="720"/>
  </picture>
</p>

[![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13-blue.svg)](https://www.python.org/)
[![License: Elastic-2.0](https://img.shields.io/badge/License-Elastic%202.0-blue.svg)](https://www.elastic.co/licensing/elastic-license)
[![Version](https://img.shields.io/badge/version-0.22.0-blue.svg)](https://github.com/Flux-Frontiers/ftree_kg/releases)
[![CI](https://github.com/Flux-Frontiers/ftree_kg/actions/workflows/ci.yml/badge.svg)](https://github.com/Flux-Frontiers/ftree_kg/actions/workflows/ci.yml)
[![Poetry](https://img.shields.io/endpoint?url=https://python-poetry.org/badge/v0.json)](https://python-poetry.org/)
[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.19742541-blue.svg)](https://doi.org/10.5281/zenodo.19742541)

**FTreeKG** — A Knowledge Graph for Filesystem Hierarchies
with Semantic Indexing and Per-Format Metadata Extraction

*Author: Eric G. Suchanek, PhD*
*Flux-Frontiers, Liberty TWP, OH*

---

## Overview

FTreeKG turns any directory tree into a knowledge graph you can talk to.
It walks the filesystem, classifies every entry as a file, directory, or
symlink, captures the cheap stat the OS already exposes — size, mtime,
mode, symlink target — and reaches one step further to lift per-format
metadata (image EXIF today; audio, video, and PDF reserved) into a
JSON blob that travels with each node. The skeleton is persisted to
SQLite; a sqlite-vec vector index sits on top for semantic search.

The point is to make a filesystem **askable**. *"Where do we keep
configuration?" "Which photos came from the iPhone in 2023?" "What
changed in `src/` since the last release?"* — questions that normally
require some combination of `find`, `mdfind`, manual inspection, and
guesswork get a single, ranked answer. The graph is small, fast to
build, and cheap to rebuild, so it works equally well as a one-shot
analysis tool, an LLM context source, and a structural complement to
codebase- and document-level knowledge graphs in the same workflow.

FTreeKG is a member of the [KGRAG](https://github.com/Flux-Frontiers/kgrag)
family of knowledge graphs. It uses the same hybrid SQLite-plus-sqlite-vec
architecture as its sister projects [PyCodeKG](https://github.com/Flux-Frontiers/pycode_kg)
(Python source) and [DocKG](https://github.com/Flux-Frontiers/doc_kg)
(document corpora), exposes itself to KGRAG's federated query layer with
the dedicated `KGKind.FILETREE` kind, and is built on the shared
[KGModule](https://github.com/Flux-Frontiers/kg_utils) primitives so it
slots cleanly into the same agents and pipelines.

The technical reading list:

- **[docs/SCHEMA.md](docs/SCHEMA.md)** — node kinds, edge types, node-ID
  format, full SQLite and sqlite-vec column reference, per-format metadata
  fields.
- **[docs/CHEATSHEET.md](docs/CHEATSHEET.md)** — query patterns, EXIF
  search recipes, snapshot workflows, common questions answered with
  one-liners.
- **[docs/CLI.md](docs/CLI.md)** — flag-by-flag reference for every
  `ftreekg` subcommand, plus the `pyproject.toml` configuration surface.
- **[docs/pipeline.md](docs/pipeline.md)** — the build and query
  pipelines as flowing prose, with diagram hints suitable for
  PaperBanana or any other generator.
- **[docs/MCP.md](docs/MCP.md)** — the `ftreekg mcp` server and its
  tools, the Claude Code plugin, and the federated KGRAG alternative.

---

## Quick start

After installing the package, point `ftreekg build` at any directory.
The first run wipes any existing index and produces a fresh
`.filetreekg/` folder with the SQLite graph and the sqlite-vec vector
store inside it. Subsequent commands operate against that store with no
further setup.

```bash
ftreekg build --repo /path/to/project    # walk + extract + embed
ftreekg query "configuration files"      # natural-language search
ftreekg query "iPhone photos from 2023"  # EXIF-grounded search
ftreekg status                           # live dashboard
ftreekg analyze                          # full Markdown report
```

The `query` and `pack` commands are deliberately the primary surface:
`query` returns a ranked list of nodes, `pack` returns the same nodes
with their metadata rendered as paste-ready blocks for LLM context.
`status` is the orientation tool — run it whenever you want to know
what's in the index right now. `analyze` writes a longer report to
`analysis/filetreekg_analysis.md` with a summary table, an
ASCII size-by-top-directory bar chart, a depth-3 directory tree, and
per-kind/per-relation breakdowns.

For the full set of commands and flags see [docs/CLI.md](docs/CLI.md);
for query recipes see [docs/CHEATSHEET.md](docs/CHEATSHEET.md).

---

## Installation

FTreeKG requires Python 3.12 or 3.13. The core install pulls Click,
Rich, Pillow, and the shared `kgmodule-utils` package with its
`[semantic,sqlite-vec,mcp]` extras:

```bash
uv tool install ftree-kg              # the ftreekg command, from any directory
```

`ftreekg` is a tool, installed once and run against any tree; the Claude
Code plugin runs that copy. To import FTreeKG as a library instead, use
`pip install ftree-kg` or `poetry add ftree-kg`.

KGRAG federation needs nothing extra here: kg-rag ships its own FTreeKG
adapter and imports this package, not the other way round. The `adapter`
extra and `ftree_kg.adapter` are gone.

The `kgdeps` extra was removed in 0.11.0. It pinned PyCodeKG and DocKG, which
FTreeKG never imports — they are development tooling, and they now live in a
Poetry group that is not part of the published package:

```bash
poetry install --with kg              # dockg / pycodekg CLIs, for contributors
```

For a complete development setup (linting, tests, pre-commit, all extras), see
[docs/CLI.md#development-setup](docs/CLI.md).

---

## How it works

A build runs three meaningful passes. The first walks the tree with
`Path.rglob`, applies the include/exclude/dotdir rules, and inserts a
node row per entry plus a `CONTAINS` edge from each parent. The second
re-stats every file to fill in `size_bytes`. The third — the per-format
metadata pass — calls into the dispatcher in `ftree_kg.metadata`, which
opens images with Pillow and decodes camera, lens, capture timestamp,
GPS coordinates, and dimensions; the resulting dict is JSON-serialized
into the `metadata` column. A final embedding step builds a canonical
two-line text document for each node — `"{kind} {basename} at {path}"`
plus a keyword line that includes path components, basename token
splits, the file extension, and projected metadata tokens (camera
make/model, year, year-month, GPS) — embeds them in batches via
`kg_utils.embedder`, and writes the vectors to the sqlite-vec store.

That metadata projection is what makes EXIF-grounded queries work
without any filename hints. A photo whose path is just
`photos/IMG_0042.jpg` ends up with an embed line that mentions
`apple iphone 14 pro 2023 2023-07 gps:37.7749,-122.4194`, so a query
like *"iPhone photos from 2023"* matches it directly. The schema doc
walks through the embed-text format end-to-end:
[docs/SCHEMA.md#embed-text-format](docs/SCHEMA.md#embed-text-format).

Querying is intentionally simple: the query string is embedded with the
same model used at build time, sqlite-vec returns the top-`k` nodes
ranked by cosine distance, and that's the answer by default. From Python
and the MCP tools, `hop=1` also brings each match's neighbors along
`CONTAINS` edges: a directory's entries, and the folder a match sits in.
The `ftreekg query` command has no such option. When the vector store is
missing or the embedder fails to load, `query` falls back to a substring
`LIKE` search across `qualname`, `kind`, `docstring`, and `metadata`, so
it always returns something useful even on a freshly extracted tree with
no embeddings.

The full pipeline is described in flowing prose, layer by layer, in
[docs/pipeline.md](docs/pipeline.md), which doubles as the input format
for diagram generators.

---

## Python API

Everything the CLI does is one method call away on `FileTreeKG`:

```python
from ftree_kg import FileTreeKG

kg = FileTreeKG(repo_root="/path/to/project")
kg.build()                              # wipe=True, embed=True, metadata=True

result = kg.query("configuration files", k=5)
for node in result.nodes:
    print(f"{node['kind']:12} {node['qualname']}  ({node['score']:.3f})")

pack = kg.pack("configuration files", k=3)
for node in pack.nodes:
    print(node["snippet"]["text"])      # kind, path, size, metadata prose

stats = kg.stats()
print(f"{stats['nodes']['total']:,} paths, {stats['total_size_bytes']:,} bytes")

print(kg.analyze())                     # Markdown report as a string
kg.close()
```

`build()` accepts `embed=False` and `metadata=False` to skip the
expensive passes — useful when you want a fast structural index for
testing, or when the embedder isn't available in CI. It is quiet by
default; `progress=True` draws a bar for each pass, as `ftreekg build`
does.

Each node from `query()` and `pack()` carries a `relevance` dict.
`semantic` is the cosine of the seed the node came from. `score` is that
cosine divided by the best seed's, so the top hit reads 1.0. To drop weak
matches, pass `min_score`: a seed whose cosine is below it is dropped,
with the nodes reached from it.

```python
result = kg.query("configuration files", k=5, min_score=0.5)
pack = kg.pack("configuration files", k=3, min_score=0.5)
```

A hit from the `LIKE` fallback has no cosine, so its `semantic` is 0.0
and any `min_score` above 0 drops it. `pack()` also takes `context`, which
the kg_utils contract passes and which has no effect here: a metadata
block has no lines to widen, so `snippet["start"]` and `snippet["end"]`
are `None`.

To share one loaded model between several KGs, pass `embedder=`.
`FileTreeKG` then embeds queries and builds with it and loads no model of
its own:

```python
from kg_utils.embedder import get_embedder

embedder = get_embedder()               # BAAI/bge-small-en-v1.5
kg = FileTreeKG(repo_root="/path/to/project", embedder=embedder)
```

Without `embedder=`, `FileTreeKG` loads the default model on first use and
keeps it.

---

## Configuration

Indexing scope is configurable from `pyproject.toml`. The block lives
under `[tool.filetreekg]` and has two keys, both optional:

```toml
[tool.filetreekg]
include = ["src", "docs"]   # restrict to these top-level directories
exclude = ["archives"]      # skip in addition to the built-in skip list
```

`include` is a whitelist — when it's non-empty, only paths under one of
the listed directories are indexed. `exclude` is additive on top of
the always-skipped names (`venv`, `env`, `__pycache__`, `build`,
`dist`, `egg-info`, `node_modules`). All dotdirs (`.git`, `.venv`,
`.pycodekg`, …) are skipped automatically unless you explicitly list them
in `include`.

CLI flags `--include-dir` and `--exclude-dir` override the config when
specified. Full precedence rules and per-command examples live in
[docs/CLI.md](docs/CLI.md).

---

## Storage

A built tree gets a single hidden directory:

```
.filetreekg/
  graph.sqlite       # canonical knowledge graph (nodes + edges + metadata)
  vectors.sqlite     # derived sqlite-vec store (vec_meta + vec_nodes)
  snapshots/         # temporal metric snapshots, keyed by git tree hash
    manifest.json
    <tree-hash>.json
```

SQLite is **canonical** — it is the source of truth. The vector store is
**derived and disposable**: deleting `.filetreekg/vectors.sqlite` and
re-running `ftreekg build` reproduces it without re-walking the tree
(the embed pass reads from SQLite). Snapshots are append-only and
keyed by the git tree hash of the staged index, so they form a
deterministic timeline you can `diff` between commits or releases.
`ftreekg install-hooks` writes a pre-commit hook that captures a
snapshot on every commit.

For column-level details — node IDs, every SQLite column, every
sqlite-vec column, every per-format metadata field — see
[docs/SCHEMA.md](docs/SCHEMA.md).

---

## KGRAG federation

`FileTreeKG.kind()` returns `"filetree"` (the dedicated
`KGKind.FILETREE` enum value), and kg-rag's own adapter exposes the
module to the [KGRAG](https://github.com/Flux-Frontiers/kgrag)
federation layer. That means a single federated query can combine
filesystem context with code and document context from PyCodeKG and
DocKG indexed against the same repo:

```python
from kg_rag import KGRAG

kgrag = KGRAG()
result = kgrag.query("how do we ship releases",
                     kinds=["code", "doc", "filetree"])
```

For working with the repo through MCP-compatible AI agents — the
`ftreekg mcp` server, the Claude Code plugin, and the
federated KGRAG alternative — see [docs/MCP.md](docs/MCP.md).

In Claude Code, install the `ftreekg` plugin instead of editing
`.mcp.json`. It brings the server and the FTreeKG skill, and runs the
globally installed `ftreekg` (`uv tool install ftree-kg`):

```
/plugin marketplace add Flux-Frontiers/KGRAG
/plugin install ftreekg@flux-frontiers
```

The same plugin installs in Codex:

```bash
codex plugin marketplace add Flux-Frontiers/KGRAG
codex plugin add ftreekg@flux-frontiers
```

In Claude Code, turn on auto-update for the `flux-frontiers` marketplace in `/plugin` to
get each release. Details:
[docs/MCP.md](docs/MCP.md#claude-code-plugin).

---

## Citation

If you use FTreeKG in research or a project, please cite it:

[![DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.19742541-blue.svg)](https://doi.org/10.5281/zenodo.19742541)

**APA**

> Suchanek, E. G. (2026). *FTreeKG: Knowledge Graph for Filesystem Hierarchies* (Version 0.22.0) [Software]. Flux-Frontiers. https://doi.org/10.5281/zenodo.19742541

**BibTeX**

```bibtex
@software{suchanek_ftree_kg,
  author    = {Suchanek, Eric G.},
  title     = {{FTreeKG}: Knowledge Graph for Filesystem Hierarchies},
  version   = {0.22.0},
  year      = {2026},
  publisher = {Flux-Frontiers},
  url       = {https://github.com/Flux-Frontiers/ftree_kg},
  doi       = {10.5281/zenodo.19742541},
}
```

---

## License

[Elastic License 2.0](LICENSE) — free for non-commercial and internal
use; commercial redistribution requires a license from Flux-Frontiers.
