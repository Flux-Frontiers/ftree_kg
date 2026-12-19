"""filetreekg/module.py

FileTreeKG — KGModule for filetreekg.

Author: Eric G. Suchanek, PhD
License: Elastic 2.0
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kg_utils.pipeline import KGModule
from kg_utils.specs import BuildStats, EdgeSpec, NodeSpec, QueryResult, SnippetPack
from kg_utils.stats import flat_stats, kg_stats
from kg_utils.validation import bounded_int

from ftree_kg.config import load_exclude_dirs, load_include_dirs
from ftree_kg.extractor import FileTreeKGExtractor
from ftree_kg.metadata import (
    extract_metadata,
    metadata_keywords,
    metadata_prose,
    temporal_keys,
)

if TYPE_CHECKING:
    from kg_utils.embedder import Embedder

# Metadata columns carried alongside each vector in the sqlite-vec store.
# ``text`` is included beyond the kg_utils default because _semantic_query
# surfaces it as the result's ``docstring`` — filesystem nodes have no real
# docstring, so the embedded locator line is what callers see.
_META_COLUMNS = ("kind", "name", "qualname", "module_path", "text")

# Fallback embedding width, used only when a build produces no vectors to
# measure (BAAI/bge-small-en-v1.5 is 384-dimensional).
_EMBED_DIM = 384

#: Texts handed to the embedder per call, so the progress bar can move between
#: calls; the embedder still batches each call internally.
_EMBED_CHUNK = 4096


@contextmanager
def _progress(enabled: bool, label: str, total: int | None) -> Generator[Callable[[int], None]]:
    """Yield an ``advance(n)`` callable that drives a progress bar when *enabled*.

    :param enabled: Draw a bar on the terminal; when False, ``advance`` does nothing.
    :param label: The bar's label.
    :param total: Units of work, or None when unknown (the bar counts up).
    :return: A context manager yielding ``advance``.
    """
    if not enabled:
        yield lambda n=1: None
        return
    from rich.progress import (  # pylint: disable=import-outside-toplevel
        BarColumn,
        MofNCompleteColumn,
        Progress,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
    )

    with Progress(
        TextColumn("  {task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
    ) as bar:
        task = bar.add_task(label, total=total)
        yield lambda n=1: bar.advance(task, n)


# Dropping is deliberately *not* part of _SCHEMA. It used to be, which made
# `build(wipe=False)` a no-op promise: the file survived and both tables were
# dropped anyway, so an incremental build was indistinguishable from a full one.
_DROP_SQL = """
DROP TABLE IF EXISTS nodes;
DROP TABLE IF EXISTS edges;
"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    node_id     TEXT PRIMARY KEY,
    kind        TEXT,
    name        TEXT,
    qualname    TEXT,
    source_path TEXT,
    docstring   TEXT,
    size_bytes  INTEGER DEFAULT 0,
    metadata    TEXT
);
-- The primary key is what makes `INSERT OR REPLACE` idempotent. Without it
-- an incremental build re-inserted every edge, which was invisible only while
-- every build wiped. Nothing migrates a database built before this: a filesystem
-- walk is cheap, and `build()` wipes by default, so the next ordinary build
-- recreates the table correctly.
CREATE TABLE IF NOT EXISTS edges (
    source_id TEXT,
    target_id TEXT,
    relation  TEXT,
    PRIMARY KEY (source_id, target_id, relation)
);

-- This table carried no indexes at all until 2026-08-22, so every query,
-- every stats() aggregation and every pack() lookup was a full scan.
CREATE INDEX IF NOT EXISTS idx_nodes_kind        ON nodes(kind);
CREATE INDEX IF NOT EXISTS idx_nodes_name        ON nodes(name);
CREATE INDEX IF NOT EXISTS idx_nodes_source_path ON nodes(source_path);
CREATE INDEX IF NOT EXISTS idx_edges_source      ON edges(source_id);
CREATE INDEX IF NOT EXISTS idx_edges_target      ON edges(target_id);
CREATE INDEX IF NOT EXISTS idx_edges_relation    ON edges(relation);
"""


def _ascii_tree(
    rows: list[tuple[str, str]],
    max_depth: int = 3,
    max_children: int = 12,
) -> list[str]:
    """Render an ASCII tree from (source_path, kind) rows.

    :param rows: List of (source_path, kind) tuples from the nodes table.
    :param max_depth: Maximum directory depth to display.
    :param max_children: Max children shown per directory before truncating.
    :return: Lines of the ASCII tree (no trailing newlines).
    """
    # Build a nested dict tree: {name: {"_kind": kind, "_children": {...}}}
    root: dict[str, dict[str, Any]] = {}
    for source_path, kind in sorted(rows):
        parts = Path(source_path).parts
        if len(parts) > max_depth:
            continue
        node = root
        for part in parts[:-1]:
            node = node.setdefault(part, {}).setdefault("_children", {})
        leaf = parts[-1]
        entry = node.setdefault(leaf, {})
        entry["_kind"] = kind

    lines: list[str] = []

    def render(tree: dict[str, dict[str, Any]], prefix: str) -> None:
        items = [(k, v) for k, v in sorted(tree.items()) if not k.startswith("_")]
        truncated = len(items) > max_children
        if truncated:
            items = items[:max_children]
        for idx, (name, subtree) in enumerate(items):
            is_last = idx == len(items) - 1 and not truncated
            connector = "└── " if is_last else "├── "
            kind = subtree.get("_kind", "directory")
            suffix = "/" if kind == "directory" else ""
            lines.append(f"{prefix}{connector}{name}{suffix}")
            children = subtree.get("_children", {})
            if children:
                extension = "    " if is_last else "│   "
                render(children, prefix + extension)
        if truncated:
            lines.append(f"{prefix}└── … ({len(tree) - max_children} more)")

    render(root, "")
    return lines


def _fmt_size(n: int) -> str:
    """Human-readable byte size."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n //= 1024
    return f"{n:.1f} TB"


def _size_bar(value: int, total: int, width: int = 20) -> str:
    """ASCII bar proportional to value/total."""
    filled = int(width * value / total) if total else 0
    return "█" * filled + "░" * (width - filled)


def _decode_metadata(blob: str | None) -> dict[str, Any]:
    """Decode a stored metadata blob, tolerating anything unreadable.

    :param blob: JSON text from the ``metadata`` column, or ``None``.
    :return: The decoded mapping, or ``{}``.
    """
    if not blob:
        return {}
    try:
        loaded = json.loads(blob)
    except (TypeError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _node_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    """Turn a ``nodes`` row into the node dict :meth:`FileTreeKG.node` returns.

    :param row: ``(node_id, kind, name, qualname, source_path, docstring,
                size_bytes, metadata)``.
    :return: The node, with ``id`` (the kg_utils contract) beside ``node_id``.
    """
    node_id, kind, name, qualname, source_path, docstring, size_bytes, metadata = row
    return {
        "id": node_id,
        "node_id": node_id,
        "kind": kind,
        "name": name,
        "qualname": qualname,
        "source_path": source_path,
        "module_path": source_path,
        "docstring": docstring,
        "size_bytes": size_bytes,
        "metadata": _decode_metadata(metadata),
    }


def _embed_text(row: tuple[Any, ...]) -> str:
    """Build the canonical text document used to embed a filesystem node.

    A file tree's semantic axes are intentionally narrow: a node is identified
    by its **kind** (file / directory / symlink), its **basename** (with
    extension), the **path components** that lead to it, and the **extension**
    itself.  There is no docstring, no qualname, no module — those concepts
    belong to source code, not filesystem entries.

    The text is two lines:

    * a one-sentence locator (``"{kind} {basename} at {source_path}"``)
    * a flat keyword line containing the path components, the basename split
      on ``_``/``-``/``.``, and the extension as its own token

    For ``src/ftree_kg/cli/cmd_build.py`` this produces::

        file cmd_build.py at src/ftree_kg/cli/cmd_build.py
        keywords: src ftree_kg cli cmd_build cmd build py

    making ``"build script"``, ``"CLI"``, ``"py"``, and ``"cmd_build"`` all
    plausible matches against the same vector.

    When the row carries per-format metadata (EXIF for images, etc.), prose
    tokens projected from that metadata (camera make/model, capture year, GPS
    coordinates, description) are appended to the keyword line so a query
    like ``"iPhone photos from 2023"`` can hit a vacation snapshot whose path
    says nothing about either.

    :param row: SQLite row ``(node_id, kind, name, qualname, source_path,
                docstring, size_bytes, metadata)`` — only ``kind``, ``name``,
                ``source_path``, and ``metadata`` are used.
    :return: Canonical text document.
    """
    _node_id, kind, name, _qualname, source_path, _docstring, _size, metadata = row
    src = source_path or ""
    parts = [p for p in Path(src).parts if p and p != "."]

    # Basename split: drop the extension, keep the stem itself, then split it
    # on _/-/. so both literal ("cmd_build") and tokenised ("cmd", "build")
    # forms are reachable from the same vector.
    basename = name or (parts[-1] if parts else "")
    stem, _dot, ext = basename.rpartition(".")
    stem = stem or basename
    base_tokens = [t for t in re.split(r"[._\-]+", stem) if t]

    meta_dict: dict[str, Any] | None = None
    if metadata:
        try:
            meta_dict = json.loads(metadata)
        except (TypeError, ValueError):
            meta_dict = None
    meta_tokens = metadata_keywords(meta_dict)

    keywords = " ".join(
        dict.fromkeys([*parts, stem, *base_tokens, *([ext] if ext else []), *meta_tokens])
    )
    return f"{kind} {basename} at {src}\nkeywords: {keywords}"


class FileTreeKG(KGModule):
    """Knowledge graph module for filetreekg.

    Provides build, query, pack, analyze, and snapshot operations
    over filetreekg sources using the KGModule infrastructure.

    :param repo_root: Absolute path to the repository or corpus root.
    :param db_path: Path for the SQLite graph database.
    :param vectors_path: Path to the sqlite-vec vector store file.
    :param config: Optional domain-specific configuration dict.
    :param include_dirs: Directory names to restrict indexing to. ``None`` (the
        default) loads ``[tool.filetreekg].include`` from ``pyproject.toml``.
        An empty set means "no restriction", which is not the same as ``None``.
    :param exclude_dirs: Directory names to skip at every depth. ``None`` (the
        default) loads ``[tool.filetreekg].exclude`` from ``pyproject.toml``.
    :param embedder: An embedder the caller already holds; ``None`` loads the
        default model on first use.
    """

    _default_dir = ".filetreekg"

    def __init__(
        self,
        repo_root: Path | str,
        db_path: Path | str | None = None,
        vectors_path: Path | str | None = None,
        config: dict[str, Any] | None = None,
        include_dirs: set[str] | None = None,
        exclude_dirs: set[str] | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        repo_root = Path(repo_root).resolve()
        db_path = Path(db_path) if db_path else repo_root / ".filetreekg" / "graph.sqlite"
        super().__init__(
            repo_root=repo_root,
            db_path=db_path,
            vector_backend="sqlite-vec",
            embedder=embedder,
        )
        if vectors_path is not None:
            self.vectors_path = Path(vectors_path)
        self.config = config or {}
        # Kept as None when not supplied so make_extractor can tell "caller said
        # nothing" (load pyproject.toml) from "caller said no restriction"
        # (an empty set).  Collapsing the two is what made the CLI flags dead.
        self.include_dirs = include_dirs
        self.exclude_dirs = exclude_dirs

    def make_extractor(self) -> FileTreeKGExtractor:
        """Return the domain extractor for this module.

        Uses the ``include_dirs``/``exclude_dirs`` passed to the constructor.
        Either one left as ``None`` falls back to the matching
        ``[tool.filetreekg]`` key in ``pyproject.toml``.

        :return: FileTreeKGExtractor instance.
        """
        include = (
            self.include_dirs
            if self.include_dirs is not None
            else load_include_dirs(self.repo_root)
        )
        exclude = (
            self.exclude_dirs
            if self.exclude_dirs is not None
            else load_exclude_dirs(self.repo_root)
        )
        return FileTreeKGExtractor(
            self.repo_root,
            self.config,
            include_dirs=include,
            exclude_dirs=exclude,
        )

    def kind(self) -> str:
        """Return the KGKind string for this module.

        :return: "filetree"
        """
        return "filetree"

    def build(
        self,
        wipe: bool = True,
        embed: bool = True,
        metadata: bool = True,
        progress: bool = False,
    ) -> BuildStats:
        """Build the SQLite graph index and (optionally) the sqlite-vec vector index.

        FileTreeKG predates kgmodule-utils 0.4's GraphStore/SemanticIndex-based
        pipeline and keeps its own raw-SQL schema (``size_bytes``, ``metadata``
        columns GraphStore's canonical node schema has no room for), so this
        override drives its own passes rather than delegating to
        :meth:`KGModule.build_graph`/:meth:`KGModule.build_index`. It still
        returns :class:`~kg_utils.specs.BuildStats` to satisfy the base
        contract.

        Pass 1   — extract nodes/edges from the filesystem.
        Pass 2   — re-stat each file node to populate ``size_bytes``.
        Pass 2.5 — extract per-format metadata (EXIF, etc.) into the
                   ``metadata`` column when ``metadata=True``.
        Pass 3   — embed each node's canonical text and write to sqlite-vec
                   when ``embed=True`` and ``kg_utils.embedder`` is available.

        :param wipe: If True, delete the existing database and drop both tables
            before building. If False, the existing rows are kept and this build
            upserts over them — which is what the flag has always claimed and,
            until this was fixed, never did.
        :param embed: If True, populate the sqlite-vec vector index after Pass 2.5.
        :param metadata: If True, extract per-format metadata (image EXIF, etc.)
            for each file node.  Cheap — the dispatcher returns immediately
            for files outside the supported extension set.
        :param progress: If True, draw a progress bar on the terminal for each
            pass. Off by default, so library callers and tests stay quiet.
        :return: :class:`~kg_utils.specs.BuildStats` for this build.
        """
        assert self.db_path is not None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if wipe and self.db_path.exists():
            self.db_path.unlink()

        extractor = self.make_extractor()

        # Pass 1: extract nodes and edges
        with sqlite3.connect(self.db_path) as conn:
            if wipe:
                conn.executescript(_DROP_SQL)
            conn.executescript(_SCHEMA)
            with _progress(progress, "Scanning", None) as advance:
                for spec in extractor.extract():
                    if isinstance(spec, NodeSpec):
                        conn.execute(
                            "INSERT OR REPLACE INTO nodes "
                            "(node_id, kind, name, qualname, source_path, docstring,"
                            " size_bytes, metadata) "
                            "VALUES (?,?,?,?,?,?,0,NULL)",
                            (
                                spec.node_id,
                                spec.kind,
                                spec.name,
                                spec.qualname,
                                spec.source_path,
                                spec.docstring,
                            ),
                        )
                        advance(1)
                    elif isinstance(spec, EdgeSpec):
                        conn.execute(
                            "INSERT OR REPLACE INTO edges VALUES (?,?,?)",
                            (spec.source_id, spec.target_id, spec.relation),
                        )
            conn.commit()

        # Pass 2: populate size_bytes for file nodes
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT node_id, source_path FROM nodes WHERE kind = 'file'"
            ).fetchall()
            updates = []
            with _progress(progress, "Sizing files", len(rows)) as advance:
                for node_id, source_path in rows:
                    full_path = self.repo_root / source_path
                    try:
                        size = full_path.stat().st_size
                    except OSError:
                        size = 0
                    updates.append((size, node_id))
                    advance(1)
            conn.executemany("UPDATE nodes SET size_bytes = ? WHERE node_id = ?", updates)
            conn.commit()

        # Pass 2.5: extract per-format metadata (EXIF for images, etc.)
        if metadata:
            self._extract_node_metadata(progress=progress)

        # Pass 3: embed nodes into the sqlite-vec store
        indexed_rows: int | None = None
        index_dim: int | None = None
        if embed:
            indexed_rows, index_dim = self._embed_nodes(wipe=wipe, progress=progress)

        s = flat_stats(self.stats())
        return BuildStats(
            repo_root=str(self.repo_root),
            db_path=str(self.db_path),
            total_nodes=s["total_nodes"],
            total_edges=s["total_edges"],
            node_counts=s["node_counts"],
            edge_counts=s["edge_counts"],
            indexed_rows=indexed_rows,
            index_dim=index_dim,
        )

    def _extract_node_metadata(self, progress: bool = False) -> None:
        """Walk every file node, run :func:`extract_metadata`, persist as JSON.

        Directories and symlinks are skipped (no per-format metadata applies).
        Failures on individual files are silently swallowed — a single bad
        image must not abort the build.

        The shared :mod:`kg_utils.temporal` contract is merged in alongside the
        format-specific fields, via :func:`~ftree_kg.metadata.temporal_keys`, so
        a federated query can scope the filesystem by time. Every file gets it,
        not just the ones with EXIF: the modification time is always available,
        and a tree where only photographs are dated would answer "what changed
        in April" with photographs alone.

        :param progress: If True, draw a progress bar on the terminal.
        """
        assert self.db_path is not None
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT node_id, source_path FROM nodes WHERE kind = 'file'"
            ).fetchall()
            updates: list[tuple[str | None, str]] = []
            with _progress(progress, "Reading metadata", len(rows)) as advance:
                for node_id, source_path in rows:
                    full_path = self.repo_root / source_path
                    try:
                        meta = extract_metadata(full_path)
                    except Exception:  # pylint: disable=broad-exception-caught
                        meta = None
                    try:
                        temporal = temporal_keys(full_path, meta)
                    except Exception:  # pylint: disable=broad-exception-caught
                        temporal = {}
                    merged = {**(meta or {}), **temporal}
                    blob = json.dumps(merged) if merged else None
                    updates.append((blob, node_id))
                    advance(1)
            conn.executemany("UPDATE nodes SET metadata = ? WHERE node_id = ?", updates)
            conn.commit()

    def _embed_nodes(
        self, wipe: bool = True, progress: bool = False
    ) -> tuple[int | None, int | None]:
        """Embed every node into the sqlite-vec store at ``self.vectors_path``.

        Builds a canonical text document per node (kind, name, qualname, source
        path, docstring, keywords derived from path components), embeds it with
        :attr:`embedder`, and upserts ``(id, kind, name, qualname, module_path,
        text, vector)`` rows into the sqlite-vec store.

        ``text`` is carried as an extra metadata column because
        :meth:`_semantic_query` surfaces it as the result's ``docstring`` — a
        filesystem node has no real docstring, so the embedded locator line is
        what the caller sees.

        Silently no-ops (and prints a brief warning to stderr) when the
        sentence-transformer embedder is unavailable, so a missing model cache
        or a CI runner without ``sentence-transformers`` does not break the
        build.

        :param wipe: If True, wipe and recreate the store; if False, upsert.
        :param progress: If True, draw a progress bar on the terminal; the
            texts are embedded in chunks of ``_EMBED_CHUNK`` so it can move.
        :return: ``(indexed_rows, index_dim)``, both ``None`` if the pass was
            skipped or no nodes were embedded.
        """
        if self.vectors_path is None:
            return None, None
        try:
            from kg_utils.vector_backend import (  # pylint: disable=import-outside-toplevel
                SqliteVecBackend,
            )
        except ImportError as exc:  # pragma: no cover
            import sys  # pylint: disable=import-outside-toplevel

            print(
                f"[FileTreeKG] embedding pass skipped — {exc}",
                file=sys.stderr,
            )
            return None, None

        assert self.db_path is not None
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT node_id, kind, name, qualname, source_path, docstring,"
                " size_bytes, metadata FROM nodes"
            ).fetchall()
        if not rows:
            return None, None

        try:
            embedder = self.embedder
        except Exception as exc:  # pylint: disable=broad-exception-caught # pragma: no cover
            import sys  # pylint: disable=import-outside-toplevel

            print(
                f"[FileTreeKG] embedding pass skipped — embedder load failed: {exc}",
                file=sys.stderr,
            )
            return None, None

        texts = [_embed_text(r) for r in rows]
        vectors: list[Any] = []
        with _progress(progress, "Embedding", len(texts)) as advance:
            for start in range(0, len(texts), _EMBED_CHUNK):
                chunk = texts[start : start + _EMBED_CHUNK]
                vectors.extend(embedder.embed_texts(chunk))
                advance(len(chunk))

        records: list[dict[str, Any]] = []
        for (
            (
                node_id,
                kind,
                name,
                qualname,
                source_path,
                _docstring,
                _size,
                _metadata,
            ),
            text,
            vec,
        ) in zip(rows, texts, vectors, strict=True):
            records.append(
                {
                    "id": node_id,
                    "kind": kind,
                    "name": name,
                    "qualname": qualname,
                    "module_path": source_path,
                    "text": text,
                    "vector": vec,
                }
            )

        dim = len(vectors[0]) if vectors else _EMBED_DIM
        backend = SqliteVecBackend(self.vectors_path, dim=dim, meta_columns=_META_COLUMNS)
        backend.open(wipe=wipe)
        try:
            backend.upsert(records)
        finally:
            backend.close()

        return len(records), (len(vectors[0]) if vectors else None)

    def stats(self) -> dict[str, Any]:
        """Return statistics about the knowledge graph, in the fleet shape.

        :return: ``{"kind", "nodes": {"total", "by_kind"}, "edges": {"total",
                 "by_rel"}}`` (:func:`kg_utils.stats.kg_stats`) plus
                 ``total_size_bytes`` and ``size_by_top_dir``.
        """
        assert self.db_path is not None
        with sqlite3.connect(self.db_path) as conn:
            node_counts: dict[str, int] = dict(
                conn.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind").fetchall()
            )
            edge_counts: dict[str, int] = dict(
                conn.execute("SELECT relation, COUNT(*) FROM edges GROUP BY relation").fetchall()
            )
            total_size: int = conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) FROM nodes WHERE kind = 'file'"
            ).fetchone()[0]
            # Size by top-level directory
            rows = conn.execute(
                "SELECT source_path, size_bytes FROM nodes WHERE kind = 'file'"
            ).fetchall()

        size_by_dir: dict[str, int] = {}
        for source_path, size in rows:
            parts = Path(source_path).parts
            top = parts[0] if len(parts) > 1 else "."
            size_by_dir[top] = size_by_dir.get(top, 0) + size

        return kg_stats(
            self.kind(),
            node_counts,
            edge_counts,
            total_size_bytes=total_size,
            size_by_top_dir=dict(sorted(size_by_dir.items(), key=lambda x: x[1], reverse=True)),
        )

    def node(self, node_id: str) -> dict[str, Any] | None:
        """Fetch a single node by ID.

        FileTreeKG keeps its own schema, so the inherited
        :class:`~kg_utils.store.GraphStore` lookup cannot read it.

        :param node_id: Stable node identifier.
        :return: Node dict (both ``id`` and ``node_id``, ``size_bytes`` and the
                 decoded ``metadata``), or ``None`` if not found.
        """
        assert self.db_path is not None
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT node_id, kind, name, qualname, source_path, docstring,"
                " size_bytes, metadata FROM nodes WHERE node_id = ?",
                (node_id,),
            ).fetchone()
        return _node_dict(row) if row else None

    def neighbors(
        self,
        node_id: str,
        *,
        rels: tuple[str, ...] | list[str] | None = None,
        direction: str = "both",
        limit: int = 50,
    ) -> dict[str, Any] | None:
        """Return a node's one-hop neighbourhood over FileTreeKG's own schema.

        Same contract as :meth:`kg_utils.pipeline.KGModule.neighbors`: edges
        come back as ``{"src", "rel", "dst"}``.

        :param node_id: The node whose neighbours to return.
        :param rels: Relation types to follow, or ``None`` for all of them.
        :param direction: ``"out"``, ``"in"`` or ``"both"``.
        :param limit: Maximum number of edges, between 1 and
            :attr:`max_max_nodes`.
        :return: ``{"node": ..., "edges": [...], "nodes": [...]}``, or ``None``
                 if *node_id* is not in the graph.
        :raises ValueError: On an empty *node_id*, an unknown *direction* or an
            out-of-range *limit*.
        """
        if not isinstance(node_id, str) or not node_id.strip():
            raise ValueError("node_id must be a non-empty string")
        bounded_int("limit", limit, 1, self.max_max_nodes)
        if direction not in ("out", "in", "both"):
            raise ValueError(f"direction must be 'out', 'in' or 'both', got {direction!r}")
        node = self.node(node_id)
        if node is None:
            return None
        sides = {"out": ["source_id"], "in": ["target_id"], "both": ["source_id", "target_id"]}
        where = " OR ".join(f"{col} = ?" for col in sides[direction])
        params: list[Any] = [node_id] * len(sides[direction])
        if rels:
            where = f"({where}) AND relation IN ({','.join('?' * len(rels))})"
            params.extend(rels)
        assert self.db_path is not None
        with sqlite3.connect(self.db_path) as conn:
            edge_rows = conn.execute(
                f"SELECT source_id, relation, target_id FROM edges WHERE {where}"
                " ORDER BY relation, source_id, target_id LIMIT ?",
                [*params, limit],
            ).fetchall()
        edges = [{"src": s, "rel": r, "dst": d} for s, r, d in edge_rows]
        nodes: list[dict[str, Any]] = []
        seen: set[str] = set()
        for e in edges:
            other = e["dst"] if e["src"] == node_id else e["src"]
            if other in seen:
                continue
            seen.add(other)
            far = self.node(other)
            if far is not None:
                nodes.append(far)
        return {"node": node, "edges": edges, "nodes": nodes}

    def query(self, q: str, k: int = 8, min_score: float = 0.0, **kwargs: Any) -> QueryResult:
        """Semantic query against the sqlite-vec vector index, with LIKE fallback.

        Vector-seeds via the kg_utils embedder against the sqlite-vec store and
        ranks by cosine distance.  When the sqlite-vec store is missing or empty
        (e.g. embeddings not yet built), falls back to a substring LIKE match
        against ``qualname``, ``kind``, and ``docstring`` so the method always
        returns something useful.

        With ``hop`` above 0 the seeds are expanded through the graph's edges
        (CONTAINS for a tree), so a matched directory brings its entries.

        Each node carries ``relevance`` (the kg_utils contract): ``semantic`` is
        the cosine of the seed it came from, ``score`` that divided by the best
        seed's, so the top hit reads 1.0. A lexical-fallback hit has no cosine,
        so its ``semantic`` is 0.0.

        :param q: Query string.
        :param k: Maximum number of seeds.
        :param min_score: Drop seeds whose cosine is below this; nodes reached
            from them go too.
        :param hop: Graph hops to expand from the seeds (0-5, default 0).
        :param rels: Relation types to follow when expanding; ``None`` for all.
        :param max_nodes: Most nodes to return; ``None`` for no cap.
        :return: QueryResult with the seeds ranked by score, then expanded
                 nodes in the order reached, and the edges among them.
        """
        hop: int = kwargs.get("hop", 0)
        rels: list[str] | None = list(kwargs["rels"]) if kwargs.get("rels") else None
        max_nodes: int | None = kwargs.get("max_nodes")
        bounded_int("hop", hop, 0, 5)
        nodes = self._semantic_query(q, k)
        if not nodes:
            nodes = self._lexical_query(q, k)
            for n in nodes:
                n["relevance"] = {"semantic": 0.0, "score": 1.0, "hop": 0}
        nodes = [n for n in nodes if n["relevance"]["semantic"] >= min_score]
        seeds = len(nodes)
        edges: list[dict[str, Any]] = []
        if hop:
            nodes, edges = self._expand(nodes, hop, rels)
        expanded = len(nodes)
        if max_nodes is not None:
            nodes = nodes[:max_nodes]
            kept = {n["id"] for n in nodes}
            edges = [e for e in edges if e["src"] in kept and e["dst"] in kept]
        return QueryResult(
            query=q,
            nodes=nodes,
            edges=edges,
            seeds=seeds,
            expanded_nodes=expanded,
            returned_nodes=len(nodes),
            hop=hop,
            rels=rels or [],
        )

    def _expand(
        self, seeds: list[dict[str, Any]], hop: int, rels: list[str] | None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Breadth-first expansion of *seeds* through :meth:`neighbors`.

        :param seeds: Seed node dicts, kept first and in order.
        :param hop: Number of hops.
        :param rels: Relation types to follow; ``None`` for all.
        :return: ``(nodes, edges)``; reached nodes carry ``score`` 0.0, the
                 ``hop`` they were reached at, and the ``relevance`` of the seed
                 they were reached from.
        """
        nodes = list(seeds)
        seen = {n["id"] for n in nodes}
        edges: list[dict[str, Any]] = []
        edge_keys: set[tuple[str, str, str]] = set()
        frontier = [n["id"] for n in nodes]
        via = {n["id"]: n["relevance"] for n in nodes}
        for depth in range(1, hop + 1):
            reached: list[str] = []
            for nid in frontier:
                near = self.neighbors(nid, rels=rels, limit=self.max_max_nodes)
                if near is None:
                    continue
                for e in near["edges"]:
                    key = (e["src"], e["rel"], e["dst"])
                    if key not in edge_keys:
                        edge_keys.add(key)
                        edges.append(e)
                for far in near["nodes"]:
                    if far["id"] not in seen:
                        seen.add(far["id"])
                        relevance = {**via[nid], "hop": depth}
                        via[far["id"]] = relevance
                        nodes.append({**far, "score": 0.0, "hop": depth, "relevance": relevance})
                        reached.append(far["id"])
            frontier = reached
        return nodes, edges

    def _semantic_query(self, q: str, k: int) -> list[dict[str, Any]]:
        """Vector search over the sqlite-vec store; returns [] if unavailable."""
        if self.vectors_path is None or not Path(self.vectors_path).exists():
            return []
        try:
            from kg_utils.vector_backend import (  # pylint: disable=import-outside-toplevel
                SqliteVecBackend,
            )

            vec = self.embedder.embed_query(q)
            backend = SqliteVecBackend(self.vectors_path, dim=len(vec), meta_columns=_META_COLUMNS)
            backend.open()
            try:
                rows = backend.search(vec, k)
            finally:
                backend.close()
        except Exception:  # pylint: disable=broad-exception-caught
            return []

        nodes: list[dict[str, Any]] = []
        best = max((1.0 - float(r.get("_distance", 0.0)) for r in rows), default=0.0)
        for r in rows:
            # sqlite-vec reports cosine distance (1 - cosine_similarity), so the
            # similarity is 1 - d.  The previous LanceDB table was created
            # without an explicit metric and so returned squared L2, which for
            # normalised embeddings is 2*(1 - cos) — hence the old `1 - d/2`.
            # Both forms yield the same score; only the metric scale differs.
            dist = float(r.get("_distance", 0.0))
            score = max(0.0, 1.0 - dist)
            nodes.append(
                {
                    # ``id`` is the kg_utils node contract (SnippetPack.to_markdown
                    # reads it); ``node_id`` is kept as the long-standing FTreeKG
                    # spelling so existing consumers keep working.
                    "id": r.get("id", ""),
                    "node_id": r.get("id", ""),
                    "kind": r.get("kind", ""),
                    "name": r.get("name", ""),
                    "qualname": r.get("qualname", ""),
                    "source_path": r.get("module_path", ""),
                    "module_path": r.get("module_path", ""),
                    "docstring": r.get("text", ""),
                    "score": score,
                    "relevance": {
                        "semantic": score,
                        "score": score / best if best > 0 else 0.0,
                        "hop": 0,
                    },
                }
            )
        return self._attach_metadata(nodes)

    def _attach_metadata(self, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Fill in each node's ``metadata`` from SQLite, in place.

        The vector store carries only ``_META_COLUMNS`` — deliberately, since
        duplicating the metadata blob into the index would bloat it and give
        the same fact two homes. SQLite stays authoritative, so a semantic hit
        has to come back here for it.

        Without this a semantic hit reaches a federated query with no dates on
        it, and any ``time_range`` scope discards the whole KG as undated.

        :param nodes: Node dicts from :meth:`_semantic_query`, mutated in place.
        :return: The same list, for chaining.
        """
        if not nodes or self.db_path is None:
            return nodes
        ids = [n.get("node_id", "") for n in nodes if n.get("node_id")]
        if not ids:
            return nodes
        placeholders = ",".join("?" * len(ids))
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                f"SELECT node_id, metadata FROM nodes WHERE node_id IN ({placeholders})",
                ids,
            ).fetchall()
        blobs = {nid: blob for nid, blob in rows}
        for n in nodes:
            n["metadata"] = _decode_metadata(blobs.get(n.get("node_id", "")))
        return nodes

    def _lexical_query(self, q: str, k: int) -> list[dict[str, Any]]:
        """Substring LIKE fallback used when no vector index is available.

        Searches ``qualname``, ``kind``, ``docstring``, and the JSON-encoded
        ``metadata`` column so a query like ``"sunset"`` can match an image
        whose EXIF description contains it, even without an embedding index.
        """
        assert self.db_path is not None
        pattern = f"%{q}%"
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT node_id, kind, name, qualname, source_path, docstring, metadata
                FROM nodes
                WHERE qualname LIKE ? OR kind LIKE ? OR docstring LIKE ?
                   OR metadata LIKE ?
                LIMIT ?
                """,
                (pattern, pattern, pattern, pattern, k),
            ).fetchall()
        return [
            {
                "id": r[0],
                "node_id": r[0],
                "kind": r[1],
                "name": r[2],
                "qualname": r[3],
                "source_path": r[4],
                "module_path": r[4],
                "docstring": r[5],
                "score": 1.0,
                "metadata": _decode_metadata(r[6]),
            }
            for r in rows
        ]

    def pack(
        self, q: str, k: int = 8, context: int = 5, min_score: float = 0.0, **kwargs: Any
    ) -> SnippetPack:
        """Pack metadata "snippets" for filesystem nodes.

        Filesystem nodes have no source body, so each snippet's ``content`` is
        a compact metadata blob — kind + path + size + docstring — assembled
        from the SQLite ``nodes`` table.  Both ``SnippetPack.nodes`` and
        ``SnippetPack.snippets`` are populated; consumers of either will work.

        Each returned node also carries the snippet as ``snippet`` (the
        kg_utils contract), with no line span: ``start`` and ``end`` are None.

        :param q: Query string.
        :param k: Number of seeds.
        :param context: Accepted for the kg_utils contract; a metadata snippet
            has no lines, so it has no effect.
        :param min_score: Drop seeds whose cosine is below this, as in :meth:`query`.
        :param hop: Graph hops to expand, as in :meth:`query` (default 0).
        :param rels: Relation types to follow when expanding.
        :param max_nodes: Max nodes in pack.
        :return: SnippetPack with snippet dicts (node_id, source_path, content,
            score, kind, name, metadata).
        """
        del context  # no line span to widen
        max_nodes: int = kwargs.get("max_nodes", 15)
        qresult = self.query(
            q, k=k, min_score=min_score, hop=kwargs.get("hop", 0), rels=kwargs.get("rels")
        )

        # Scoped to the nodes this pack will actually render. This read used to
        # be `SELECT ... FROM nodes` with no WHERE, pulling every row in the
        # tree into memory to annotate at most `max_nodes` of them.
        wanted = [n.get("node_id", "") for n in qresult.nodes[:max_nodes] if n.get("node_id")]
        sizes: dict[str, int] = {}
        meta_blobs: dict[str, str | None] = {}
        if self.db_path is not None and wanted:
            placeholders = ",".join("?" * len(wanted))
            with sqlite3.connect(self.db_path) as conn:
                rows = conn.execute(
                    f"SELECT node_id, size_bytes, metadata FROM nodes "
                    f"WHERE node_id IN ({placeholders})",
                    wanted,
                ).fetchall()
            for nid, sz, mb in rows:
                sizes[nid] = sz
                meta_blobs[nid] = mb

        snippets: list[dict[str, Any]] = []
        nodes: list[dict[str, Any]] = []
        for n in qresult.nodes[:max_nodes]:
            nid = n.get("node_id", "")
            kind = n.get("kind", "")
            path = n.get("source_path", "")
            docstring = (n.get("docstring") or "").strip()
            size_bytes = sizes.get(nid, 0)
            lines = [f"{kind}: {path}"]
            if size_bytes:
                lines.append(f"size: {_fmt_size(size_bytes)}")
            if docstring:
                lines.append(docstring)
            meta = _decode_metadata(meta_blobs.get(nid))
            if meta:
                prose = metadata_prose(meta)
                if prose:
                    lines.append(prose)
            content = "\n".join(lines)
            nodes.append(
                {**n, "snippet": {"path": path, "text": content, "start": None, "end": None}}
            )
            snippets.append(
                {
                    "node_id": nid,
                    "source_path": path,
                    "content": content,
                    "score": n.get("score", 0.0),
                    "kind": kind,
                    "name": n.get("name", ""),
                    "metadata": meta,
                }
            )

        return SnippetPack(
            query=q,
            seeds=qresult.seeds,
            expanded_nodes=qresult.expanded_nodes,
            returned_nodes=qresult.returned_nodes,
            hop=qresult.hop,
            rels=qresult.rels,
            model="",
            nodes=nodes,
            edges=qresult.edges,
            snippets=snippets,
        )

    def analyze(self) -> str:
        """Run full analysis and return a Markdown report.

        :return: Markdown-formatted analysis report.
        """
        try:
            s = flat_stats(self.stats())
            total_size = s.get("total_size_bytes", 0)
            size_by_dir: dict[str, int] = s.get("size_by_top_dir", {})
            node_counts: dict[str, int] = s.get("node_counts", {})
            edge_counts: dict[str, int] = s.get("edge_counts", {})

            assert self.db_path is not None
            with sqlite3.connect(self.db_path) as conn:
                tree_rows: list[tuple[str, str]] = conn.execute(
                    "SELECT source_path, kind FROM nodes ORDER BY source_path"
                ).fetchall()

            lines = [
                "# FileTreeKG Analysis",
                "",
                "## Summary",
                "",
                "| Metric | Value |",
                "|--------|-------|",
                f"| Total paths | {s['total_nodes']:,} |",
                f"| Total links | {s['total_edges']:,} |",
                f"| Files | {node_counts.get('file', 0):,} |",
                f"| Directories | {node_counts.get('directory', 0):,} |",
                f"| Symlinks | {node_counts.get('symlink', 0):,} |",
                f"| Total size (files) | {_fmt_size(total_size)} |",
                "",
                "## Size by top-level directory",
                "",
            ]

            if size_by_dir:
                max_size = max(size_by_dir.values()) or 1
                lines.append("```")
                for top_dir, size in size_by_dir.items():
                    size_bar = _size_bar(size, max_size)
                    lines.append(f"{top_dir:<20} {size_bar}  {_fmt_size(size):>10}")
                lines.append("```")
            else:
                lines.append("_No file size data available._")

            tree_lines = _ascii_tree(tree_rows)
            if tree_lines:
                lines += ["", "## Directory tree (depth ≤ 3)", "", "```"]
                lines.extend(tree_lines)
                lines.append("```")

            lines += [
                "",
                "## Path breakdown",
                "",
                "| Kind | Count |",
                "|------|-------|",
            ]
            for kind, count in sorted(node_counts.items()):
                lines.append(f"| `{kind}` | {count:,} |")

            lines += [
                "",
                "## Link breakdown",
                "",
                "| Relation | Count |",
                "|----------|-------|",
            ]
            for rel, count in sorted(edge_counts.items()):
                lines.append(f"| `{rel}` | {count:,} |")

            return "\n".join(lines)

        except Exception as exc:  # pylint: disable=broad-exception-caught
            return f"# FileTreeKG Analysis\n\nAnalysis failed: {exc}\n"
