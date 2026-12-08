"""The proxy store is never part of a project's commits: MIMIR keeps it out through the
repository's own ``info/exclude``, without touching the project's files."""
from __future__ import annotations

import os
import subprocess

import pytest

from mimir.shared import git_project
from mimir.shared.git_project import keep_out_of_commits


def _git(cwd, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          capture_output=True, text=True, check=True).stdout


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(git_project, "_KEPT_OUT", set())


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "code.py").write_text("x = 1\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    store = tmp_path / "proxy_bench"
    (store / "opt_runs").mkdir(parents=True)
    (store / "registry.json").write_text("{}")
    return store


def test_a_store_in_a_repository_is_left_out_of_every_add(tmp_path):
    store = _repo(tmp_path)
    assert keep_out_of_commits(str(store))
    _git(tmp_path, "add", "-A")
    assert "proxy_bench" not in _git(tmp_path, "status", "--porcelain")
    # The project's own files are untouched, and a second write adds nothing.
    assert not (tmp_path / ".gitignore").exists()
    git_project._KEPT_OUT.clear()
    assert keep_out_of_commits(str(store))
    assert (tmp_path / ".git" / "info" / "exclude").read_text().count("/proxy_bench/") == 1


def test_every_worktree_of_it_leaves_it_out_too(tmp_path):
    store = _repo(tmp_path)
    keep_out_of_commits(str(store))
    copy = tmp_path.parent / (tmp_path.name + "-copy")
    _git(tmp_path, "worktree", "add", "-q", str(copy))
    (copy / "proxy_bench").mkdir()
    (copy / "proxy_bench" / "ledger.jsonl").write_text("{}\n")
    _git(copy, "add", "-A")
    assert "proxy_bench" not in _git(copy, "status", "--porcelain")


def test_a_store_in_a_subdirectory_is_named_where_it_is(tmp_path):
    _repo(tmp_path)
    store = tmp_path / "solver" / "proxy_bench"
    store.mkdir(parents=True)
    (store / "registry.json").write_text("{}")
    assert keep_out_of_commits(str(store))
    assert "/solver/proxy_bench/" in (tmp_path / ".git" / "info" / "exclude").read_text()
    assert "solver/proxy_bench" not in _git(tmp_path, "status", "--porcelain", "--untracked-files=all")


def test_one_the_project_already_ignores_writes_nothing(tmp_path):
    store = _repo(tmp_path)
    (tmp_path / ".gitignore").write_text("proxy_bench/\n")
    exclude = tmp_path / ".git" / "info" / "exclude"
    before = exclude.read_text() if exclude.exists() else ""
    assert keep_out_of_commits(str(store))
    assert (exclude.read_text() if exclude.exists() else "") == before


def test_outside_a_repository_it_is_asked_again_later(tmp_path):
    store = tmp_path / "proxy_bench"
    store.mkdir()
    assert not keep_out_of_commits(str(store))
    _git(tmp_path, "init", "-q")
    assert keep_out_of_commits(str(store))


def test_a_store_written_is_kept_out(tmp_path, monkeypatch):
    from mimir.servers.proxy._lib.store import Store
    _git(tmp_path, "init", "-q")
    monkeypatch.setenv("MCP_FILES_ROOT", str(tmp_path))
    monkeypatch.delenv("MIMIR_PROXY_BENCH_DIR", raising=False)
    Store.at(str(tmp_path)).save_opt_config({"proxy_name": "wave"})
    assert os.path.isdir(tmp_path / "proxy_bench")
    assert "proxy_bench" not in _git(tmp_path, "status", "--porcelain", "--untracked-files=all")
