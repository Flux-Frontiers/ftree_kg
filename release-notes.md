# Release Notes -- v0.23.0

> Released: 2027-01-01

FTreeKG now refuses a folder that was never built, instead of writing an
empty report or ending in a traceback. The `ftreekg` plugin also installs in
Codex.

## What changed

**A missing or empty graph is refused.** `query`, `pack`, `status`, `analyze`
and `snapshot save` stop with `No graph at <path>. Build it first with 'ftreekg
build'.`, exit with status 1 and write nothing. A graph left with no nodes by an
interrupted build counts as missing. Scripts that relied on exit status 0 for an
unbuilt folder need a build step first.

**Codex plugin.** It comes from the same marketplace as the Claude Code plugin
and runs the globally installed `ftreekg`:

```
uv tool install ftree-kg
codex plugin marketplace add Flux-Frontiers/KGRAG
codex plugin add ftreekg@flux-frontiers
```

**Docs.** The README, cheatsheet and pipeline page now describe `hop`, which
brings a matched directory's entries. It is available from Python and the MCP
tools, not from the `ftreekg query` command.

## Upgrading

Upgrade with `uv tool upgrade ftree-kg` or `pip install -U ftree-kg`. FTreeKG now
requires kgmodule-utils 0.41.0 or later. Existing graphs stay valid.

---

_Full changelog: [CHANGELOG.md](CHANGELOG.md)_
