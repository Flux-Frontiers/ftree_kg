# Release Notes -- v0.20.0

> Released: 2026-12-09

FTreeKG 0.20.0 no longer ships a KGRAG adapter and no longer has an
`adapter` extra. kg-rag federates FTreeKG through its own adapter, which
imports this package, so the copy here was never used. FTreeKG now depends
on kg-rag in no form.

## What changed

**The adapter copy is gone.** `ftree_kg.adapter` and the `adapter` extra are
removed. A filesystem KG registered with KGRAG is served exactly as before,
by kg-rag's own adapter.

**Dependencies.** The lock carries filelock 4.4.2, which clears 30 Dependabot
alerts, and kgmodule-utils 0.34.0, which keeps sentence-transformers below 6.

## Upgrading

Drop `[adapter]` from any `pip install 'ftree-kg[adapter]'`; pip warns about
an unknown extra and installs the core package. Code that imported
`ftree_kg.adapter` should use kg-rag (`kg_rag.adapters.make_adapter`). No
rebuild is needed.

---

_Full changelog: [CHANGELOG.md](CHANGELOG.md)_
