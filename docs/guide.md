# FTreeKG Documentation

## Overview

FTreeKG (FileTreeKG) is a KGModule that transforms filesystem hierarchies into queryable knowledge graphs. It indexes files, directories, symlinks, and logical modules with semantic search capabilities.

## Architecture

### Node Types
- **file** — Regular files indexed with semantic search
- **directory** — Directory nodes organizing hierarchy
- **symlink** — Symbolic links in the filesystem
- **module** — Logical groupings or modules

### Edge Relations
- **CONTAINS** — Parent-child containment relationships
- **CHILD_OF** — Inverse child relationship
- **PARENT_OF** — Inverse parent relationship

### KGKind
- **meta** — Classified as metadata/structural knowledge graph

## Usage

### Building an Index

```python
from ftree_kg import FileTreeKG

kg = FileTreeKG(repo_root="/path/to/analyze")
kg.build(wipe=True)                 # quiet
kg.build(wipe=True, progress=True)  # a progress bar for each pass
```

### Querying

```python
# Semantic search
results = kg.query("configuration files", k=5)

# Drop seeds whose cosine is below 0.5
results = kg.query("configuration files", k=5, min_score=0.5)

# A metadata block for each matched node
pack = kg.pack("directory structure", k=3)
for node in pack.nodes:
    print(node["snippet"]["text"])
```

Each node carries `relevance`: `semantic` is the cosine of the seed it came
from, and `score` is that cosine divided by the best seed's. `pack()` takes
`k`, `context` and `min_score` by name; `context` has no effect, because a
metadata block has no lines.

### Sharing an Embedder

To serve several KGs from one loaded model, pass `embedder=`:

```python
from kg_utils.embedder import get_embedder

kg = FileTreeKG(repo_root="/path/to/analyze", embedder=get_embedder())
```

Without it, `FileTreeKG` loads the default model on first use and keeps it.

### Analysis

```python
# Get statistics
stats = kg.stats()
print(f"Total nodes: {stats['nodes']['total']}")
print(f"Total edges: {stats['edges']['total']}")

# Full analysis report
analysis = kg.analyze()
print(analysis)
```

## Claude Code Plugin

The `ftreekg` plugin starts the MCP server for the open project and adds
the `ftreekg` skill. It runs the globally installed tool, so install that
first:

```bash
uv tool install ftree-kg
```

Then, in Claude Code:

```
/plugin marketplace add Flux-Frontiers/KGRAG
/plugin install ftreekg@flux-frontiers
```

See [MCP.md](MCP.md#claude-code-plugin) for tool names and for
regenerating the plugin's files.

## Integration with KGRAG

FileTreeKG integrates with KGRAG for federated queries across PyCodeKG, DocKG, and other knowledge graphs:

```python
from kg_rag import KGRAG

kgrag = KGRAG()
# Query all registered KGs including FileTreeKG
results = kgrag.query("find all config files", kinds=["filetree"])
```

## Project Structure

```
FTreeKG/
├── filetreekg/           # Main package
│   ├── extractor.py      # FileTreeKGExtractor
│   ├── module.py         # FileTreeKG KGModule
│   └── tests/            # Test suite
├── docs/                 # Documentation
├── .claude/              # Project config
│   └── CLAUDE.md         # Development guide
├── .github/workflows/    # CI/CD
├── .mcp.json             # MCP server config
├── pyproject.toml        # Poetry configuration
└── pytest.ini            # Pytest config
```

## Development

See [`CLAUDE.md`](../.claude/CLAUDE.md) for project-specific instructions.
