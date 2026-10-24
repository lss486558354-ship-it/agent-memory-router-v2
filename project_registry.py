"""用户级项目索引。

每个项目的记忆库是自治的；这里只维护「本机有哪些工作区」的清单，
方便 `agent-projects list` 统一查看。

索引位置：`~/.agent-workflow/projects_index.json`
可用环境变量 `AGENT_WORKFLOW_HOME` 覆盖（测试用）。

为什么用 JSON 而不是 SQLite：
- 条目数量少（通常几十个），不需要索引
- 人类可读、可手改、可进版本库做 dotfiles
- 原子写（tmp → replace）足以避免半截文件
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

INDEX_VERSION = 1
INDEX_FILENAME = "projects_index.json"


class ProjectRegistryError(RuntimeError):
    """全局索引相关错误。"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def workflow_home() -> Path:
    """全局工作流目录，默认 `~/.agent-workflow`。"""
    raw = os.environ.get("AGENT_WORKFLOW_HOME") or (Path.home() / ".agent-workflow")
    return Path(raw).expanduser().resolve()


def index_path() -> Path:
    return workflow_home() / INDEX_FILENAME


def _normalize(path: str | Path) -> str:
    """Windows 下大小写不敏感，用 normcase 做去重键。"""
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def _empty_index() -> dict[str, Any]:
    return {"version": INDEX_VERSION, "updated_at": None, "projects": []}


def read_index(path: str | Path | None = None) -> dict[str, Any]:
    """读取索引；不存在时返回空索引，损坏时明确报错。

    损坏时不能静默重置 —— 那会把用户已有的项目清单清空。
    """
    target = Path(path) if path else index_path()
    if not target.exists():
        return _empty_index()

    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProjectRegistryError(
            f"项目索引损坏：{target}（{exc}）。"
            "请修复或删除该文件后重新注册。"
        ) from exc

    if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
        raise ProjectRegistryError(f"项目索引格式不正确：{target}")

    data.setdefault("version", INDEX_VERSION)
    data.setdefault("updated_at", None)
    return data


def write_index(data: dict[str, Any], path: str | Path | None = None) -> Path:
    """原子写入索引。"""
    target = Path(path) if path else index_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(target)
    return target


def resolve_router_path(explicit: str | Path | None = None) -> Path:
    """定位包含 mcp_server.py 的路由器仓库。"""
    candidates: list[str | Path | None] = [
        explicit,
        os.environ.get("AGENT_MEMORY_ROUTER_PATH"),
        Path(__file__).resolve().parent,
    ]
    for candidate in candidates:
        if not candidate:
            continue
        root = Path(candidate).expanduser().resolve()
        if (root / "mcp_server.py").exists():
            return root
    raise ProjectRegistryError(
        "找不到 mcp_server.py。请用 --router-path 指定 "
        "agent-memory-router-v2 的位置，或设置 AGENT_MEMORY_ROUTER_PATH。"
    )


def register_project(
    project_path: str | Path = ".",
    *,
    name: str | None = None,
    router_path: str | Path | None = None,
    index: str | Path | None = None,
) -> dict[str, Any]:
    """注册（或更新）一个项目。同一路径不会产生重复条目。"""
    root = Path(project_path).expanduser().resolve()
    if not root.exists():
        raise ProjectRegistryError(f"项目目录不存在：{root}")
    if not root.is_dir():
        raise ProjectRegistryError(f"项目路径不是目录：{root}")

    router = resolve_router_path(router_path)
    project_name = (name or root.name or "root").strip()

    data = read_index(index)
    previous = next(
        (
            item
            for item in data["projects"]
            if isinstance(item, dict)
            and item.get("path")
            and _normalize(item["path"]) == _normalize(root)
        ),
        None,
    )

    timestamp = now_iso()
    entry: dict[str, Any] = {
        "name": project_name,
        "path": str(root),
        "db_path": str(root / "memory.db"),
        "raw_dir": str(root / "raw_data"),
        "router_path": str(router),
        "mcp_server": str(router / "mcp_server.py"),
        "registered_at": (previous or {}).get("registered_at") or timestamp,
        "last_seen": timestamp,
    }

    projects = [
        item
        for item in data["projects"]
        if not (
            isinstance(item, dict)
            and item.get("path")
            and _normalize(item["path"]) == _normalize(root)
        )
    ]
    projects.append(entry)

    data["version"] = INDEX_VERSION
    data["updated_at"] = timestamp
    data["projects"] = sorted(
        projects,
        key=lambda item: (
            str(item.get("name", "")).lower(),
            _normalize(item.get("path", ".")),
        ),
    )
    write_index(data, index)
    return entry


def list_projects(index: str | Path | None = None) -> list[dict[str, Any]]:
    """返回项目列表，并补充数据库/原文目录是否存在。"""
    rows: list[dict[str, Any]] = []
    for item in read_index(index)["projects"]:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        row = dict(item)
        row["db_exists"] = Path(row.get("db_path", "")).exists()
        row["raw_exists"] = Path(row.get("raw_dir", "")).exists()
        rows.append(row)
    return rows


def unregister_project(
    project_path: str | Path, index: str | Path | None = None
) -> bool:
    """移除一个项目；未注册时返回 False。"""
    root = Path(project_path).expanduser().resolve()
    data = read_index(index)
    before = len(data["projects"])
    data["projects"] = [
        item
        for item in data["projects"]
        if not (
            isinstance(item, dict)
            and item.get("path")
            and _normalize(item["path"]) == _normalize(root)
        )
    ]
    if len(data["projects"]) == before:
        return False

    data["updated_at"] = now_iso()
    write_index(data, index)
    return True
