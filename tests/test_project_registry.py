"""全局项目索引的行为测试。

守三件事：
1. 同一路径重复注册不产生重复条目
2. 索引损坏要报错，不能静默清空
3. 删除后能立即从列表消失
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import project_registry
from project_registry import (
    ProjectRegistryError,
    index_path,
    list_projects,
    read_index,
    register_project,
    resolve_router_path,
    unregister_project,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def registry_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "workflow-home"
    monkeypatch.setenv("AGENT_WORKFLOW_HOME", str(home))
    return home


def make_project(tmp_path: Path, name: str = "demo") -> Path:
    project = tmp_path / name
    project.mkdir()
    return project


def test_register_and_list(registry_home: Path, tmp_path: Path) -> None:
    project = make_project(tmp_path)

    entry = register_project(project, router_path=ROOT)

    assert entry["db_path"] == str(project.resolve() / "memory.db")
    assert entry["raw_dir"] == str(project.resolve() / "raw_data")
    assert entry["mcp_server"] == str(ROOT / "mcp_server.py")

    rows = list_projects()
    assert len(rows) == 1
    assert rows[0]["name"] == "demo"
    assert rows[0]["path"] == str(project.resolve())
    assert rows[0]["db_exists"] is False

    assert index_path() == registry_home / "projects_index.json"
    raw = json.loads(index_path().read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert raw["updated_at"]


def test_register_is_idempotent(registry_home: Path, tmp_path: Path) -> None:
    project = make_project(tmp_path)
    first = register_project(project, name="first", router_path=ROOT)

    second = register_project(project, name="renamed", router_path=ROOT)

    rows = list_projects()
    assert len(rows) == 1
    assert rows[0]["name"] == "renamed"
    assert second["registered_at"] == first["registered_at"]


def test_unregister(registry_home: Path, tmp_path: Path) -> None:
    project = make_project(tmp_path)
    register_project(project, router_path=ROOT)

    assert unregister_project(project) is True
    assert list_projects() == []
    assert unregister_project(project) is False


def test_corrupt_index_raises(registry_home: Path) -> None:
    index_path().parent.mkdir(parents=True, exist_ok=True)
    index_path().write_text("{not json", encoding="utf-8")

    with pytest.raises(ProjectRegistryError, match="损坏"):
        read_index()


def test_missing_index_is_empty(registry_home: Path) -> None:
    assert read_index()["projects"] == []
    assert list_projects() == []


def test_resolve_router_path() -> None:
    assert resolve_router_path(ROOT) == ROOT.resolve()


def test_resolve_router_path_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 模拟「模块被单独拷走、旁边没有 mcp_server.py」的情况
    monkeypatch.setattr(
        project_registry, "__file__", str(tmp_path / "project_registry.py")
    )
    monkeypatch.delenv("AGENT_MEMORY_ROUTER_PATH", raising=False)

    with pytest.raises(ProjectRegistryError, match="找不到"):
        resolve_router_path(tmp_path / "no-such-dir")
