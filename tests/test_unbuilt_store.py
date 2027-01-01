"""A command that reads a graph refuses one that was never built, and creates nothing."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from ftree_kg.cli.main import cli
from ftree_kg.module import _SCHEMA

COMMANDS = [
    ["query", "x"],
    ["pack", "x"],
    ["status"],
    ["analyze"],
    ["snapshot", "save", "0.1.0"],
]


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run from an empty folder, with a home of its own for the reports some commands write."""
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


@pytest.mark.parametrize("args", COMMANDS, ids=" ".join)
def test_an_unbuilt_folder_is_refused_and_left_alone(args: list[str]) -> None:
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "ftreekg build" in " ".join(result.output.split())
    assert _files(Path.cwd()) == []


@pytest.mark.parametrize("args", COMMANDS, ids=" ".join)
def test_an_empty_graph_is_refused_like_a_missing_one(args: list[str]) -> None:
    """An interrupted build leaves a graph file with no nodes."""
    db = Path.cwd() / ".filetreekg" / "graph.sqlite"
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as con:
        con.executescript(_SCHEMA)
    before = _files(Path.cwd())

    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "ftreekg build" in " ".join(result.output.split())
    assert _files(Path.cwd()) == before
