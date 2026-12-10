# Release Notes -- v0.21.0

> Released: 2026-12-10

FTreeKG 0.21.0 keeps the kg_utils contract, so kg-rag can serve a filesystem
tree through its generic adapter, and `FileTreeKG` can share an embedding
model the caller already holds. The old result keys stay.

## What changed

**Relevance on every node, and `min_score`.** Each node from `query()` and
`pack()` carries `relevance`: `semantic` is the cosine of the seed the node
came from, and `score` is that cosine divided by the best seed's. `query()`
and `pack()` take `min_score`, which drops seeds whose cosine is below it and
the nodes reached from them. A hit from the lexical fallback has no cosine,
so its `semantic` is 0.0.

**A pack node carries its snippet.** Each node `pack()` returns has its
metadata block as `snippet`, with no line span. `pack()` takes `k`,
`context` and `min_score` by name; `context` has no effect on a metadata
block. The MCP `pack` tool shows each node's relevance.

**`FileTreeKG` takes `embedder=`.** Given a `kg_utils.embedder.Embedder`, it
embeds queries and builds with it and loads no model of its own. Without
one, it loads the default model once and keeps it. Before, `query()` loaded
the model again on every call.

**Docs.** The README, guide, CLI reference and pipeline document describe
all of the above. Two examples that no longer ran are corrected: the README
read `stats['total_nodes']`, and the guide imported from `filetreekg`.

**Dependencies.** FTreeKG requires kgmodule-utils 0.35.0.

## Upgrading

No rebuild is needed. Code that reads `node_id`, `score`, `source_path` or
`SnippetPack.snippets` keeps working.

---

_Full changelog: [CHANGELOG.md](CHANGELOG.md)_
