"""agent-projects：项目级记忆工作区的统一入口。

    agent-projects init [项目路径]    一键生成骨架并注册
    agent-projects list               查看本机已注册的项目
    agent-projects register [路径]    只注册，不改项目文件
    agent-projects unregister <路径>  从全局索引移除
    agent-projects where              显示全局索引位置

未安装时等价用法：

    python projects_cli.py init D:/my-project
    python projects_cli.py list
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

from project_registry import (
    ProjectRegistryError,
    index_path,
    list_projects,
    register_project,
    resolve_router_path,
    unregister_project,
    workflow_home,
)

TEMPLATES = resources.files("templates")
MANAGED_START = "# >>> agent-workflow:managed >>>"
MANAGED_END = "# <<< agent-workflow:managed <<<"
SKILL_RELATIVE = Path(".claude/skills/memory-manager/SKILL.md")
GITIGNORE_BODY = """\
/memory.db
/memory.db-wal
/memory.db-shm
/raw_data/
/.longrun/
/.agent-workflow-backups/
"""


class ScaffoldError(RuntimeError):
    """脚手架生成失败。"""


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _backup(path: Path, project_root: Path) -> Path | None:
    """改动用户文件前先备份到项目内。"""
    if not path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    relative = (
        path.relative_to(project_root)
        if path.is_relative_to(project_root)
        else Path(path.name)
    )
    destination = project_root / ".agent-workflow-backups" / stamp / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)
    return destination


def _managed_block(body: str) -> str:
    return f"{MANAGED_START}\n{body.strip()}\n{MANAGED_END}\n"


def _merge_managed(path: Path, body: str, project_root: Path) -> dict[str, Any]:
    """写入/替换标记块；不动标记块之外的用户内容。"""
    block = _managed_block(body)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    backup = _backup(path, project_root)

    if MANAGED_START in existing and MANAGED_END in existing:
        start = existing.index(MANAGED_START)
        end = existing.index(MANAGED_END, start) + len(MANAGED_END)
        merged = existing[:start] + block.rstrip("\n") + existing[end:]
        if not merged.endswith("\n"):
            merged += "\n"
    else:
        prefix = existing
        if prefix and not prefix.endswith("\n"):
            prefix += "\n"
        merged = (prefix + "\n" if prefix else "") + block

    _atomic_write(path, merged)
    return {
        "action": "updated" if backup else "created",
        "path": str(path),
        "backup": str(backup) if backup else None,
    }


def user_entry() -> Path | None:
    """用户级 venv 里的 console script；不存在时返回 None。"""
    scripts = "Scripts" if os.name == "nt" else "bin"
    exe = "agent-memory-mcp.exe" if os.name == "nt" else "agent-memory-mcp"
    candidate = Path.home() / ".agent-memory-router" / "venv" / scripts / exe
    return candidate if candidate.exists() else None


def _mcp_entry(project_root: Path, router_root: Path) -> dict[str, Any]:
    # 优先用用户级 venv 的 console script：它不依赖 PATH（Claude Code
    # 在 Windows 上对 PATH 命令的解析不可靠），也不写死项目路径。
    # --project_path auto 让 MCP 从 cwd 向上找 memory.db。
    entry = user_entry()
    if entry is not None:
        command = str(entry)
        args = ["--project_path", "auto"]
    else:
        # 用户级 venv 未安装时退回当前解释器；doctor 会提示迁移后重建。
        command = sys.executable
        args = [str(router_root / "mcp_server.py"), "--project_path", "auto"]
    return {
        "command": command,
        "args": args,
        "env": {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        },
    }


def _merge_mcp_config(
    project_root: Path, router_root: Path, force: bool
) -> dict[str, Any]:
    path = project_root / ".mcp.json"
    backup = _backup(path, project_root)
    data: dict[str, Any] = {}

    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            if not force:
                raise ScaffoldError(
                    f"{path} 不是合法 JSON。修复后重试，或加 --force 覆盖。"
                ) from exc
            loaded = {}
        if not isinstance(loaded, dict):
            if not force:
                raise ScaffoldError(f"{path} 顶层必须是 JSON 对象。")
            loaded = {}
        data = loaded

    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        if not force:
            raise ScaffoldError(f"{path} 的 mcpServers 必须是对象。")
        servers = {}
        data["mcpServers"] = servers

    servers["agent-memory-router"] = _mcp_entry(project_root, router_root)
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    return {
        "action": "updated" if backup else "created",
        "path": str(path),
        "backup": str(backup) if backup else None,
    }


def _scaffold_skill(project_root: Path, force: bool) -> dict[str, Any]:
    path = project_root / SKILL_RELATIVE
    if path.exists() and not force:
        return {
            "action": "skipped",
            "path": str(path),
            "reason": "已存在；加 --force 才会覆盖",
        }

    template = (TEMPLATES / "memory-manager-skill.md").read_text(
        encoding="utf-8"
    )
    backup = _backup(path, project_root)
    _atomic_write(path, template)
    return {
        "action": "updated" if backup else "created",
        "path": str(path),
        "backup": str(backup) if backup else None,
    }


def _init_memory(project_root: Path, router_root: Path) -> dict[str, Any]:
    if str(router_root) not in sys.path:
        sys.path.insert(0, str(router_root))
    try:
        import memory_core

        memory_core.configure(str(project_root))
        return memory_core.init_db()
    except Exception as exc:  # noqa: BLE001 - 统一转成脚手架错误
        raise ScaffoldError(f"初始化记忆库失败：{exc}") from exc


def scaffold_project(
    project_path: str | Path = ".",
    *,
    name: str | None = None,
    router_path: str | Path | None = None,
    force: bool = False,
    register: bool = True,
    index: str | Path | None = None,
) -> dict[str, Any]:
    """在项目根目录生成 `.mcp.json` / `.cursorrules` / skill，并初始化记忆库。"""
    root = Path(project_path).expanduser().resolve()
    if not root.exists():
        raise ScaffoldError(f"项目目录不存在：{root}")
    if not root.is_dir():
        raise ScaffoldError(f"项目路径不是目录：{root}")

    router = resolve_router_path(router_path)
    cursorrules = (TEMPLATES / "cursorrules.md").read_text(encoding="utf-8")

    files: dict[str, Any] = {}
    files[".mcp.json"] = _merge_mcp_config(root, router, force)
    files[".cursorrules"] = _merge_managed(root / ".cursorrules", cursorrules, root)
    files[str(SKILL_RELATIVE).replace("\\", "/")] = _scaffold_skill(root, force)
    files[".gitignore"] = _merge_managed(root / ".gitignore", GITIGNORE_BODY, root)

    memory = _init_memory(root, router)
    registry = (
        register_project(root, name=name, router_path=router, index=index)
        if register
        else None
    )
    return {
        "project": str(root),
        "router": str(router),
        "files": files,
        "memory": memory,
        "registry": registry,
    }


def mcp_entry(
    project_path: str | Path = ".",
    *,
    router_path: str | Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """只更新 .mcp.json 为可迁移入口，不碰其他项目文件。"""
    root = Path(project_path).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise ScaffoldError(f"项目目录不存在：{root}")

    router = resolve_router_path(router_path)
    merged = _merge_mcp_config(root, router, force)
    return {
        "project": str(root),
        "router": str(router),
        "config": merged,
    }


def _print_scaffold(result: dict[str, Any]) -> None:
    print("✅ 项目初始化完成")
    print(f"   项目：{result['project']}")
    print(f"   路由：{result['router']}")
    print(f"   数据库：{result['memory']['db_path']}")
    print(f"   原文：{result['memory']['raw_dir']}")
    if result["memory"].get("migrated_from"):
        print(f"   已迁移旧库：{result['memory']['migrated_from']}")
    print("   文件：")
    for relative, info in result["files"].items():
        extra = f"；备份 {info['backup']}" if info.get("backup") else ""
        reason = f"；{info['reason']}" if info.get("reason") else ""
        print(f"     - {relative}: {info['action']}{extra}{reason}")
    if result["registry"]:
        print(f"   已注册：{result['registry']['name']}")
        print(f"   全局索引：{index_path()}")
    else:
        print("   未注册（--no-register）")


def cmd_init(args: argparse.Namespace) -> int:
    result = scaffold_project(
        args.path,
        name=args.name,
        router_path=args.router_path,
        force=args.force,
        register=not args.no_register,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_scaffold(result)
    return 0


def cmd_register(args: argparse.Namespace) -> int:
    entry = register_project(
        args.path, name=args.name, router_path=args.router_path
    )
    if args.json:
        print(json.dumps(entry, ensure_ascii=False, indent=2))
    else:
        print(f"✅ 已注册：{entry['name']}")
        print(f"   {entry['path']}")
        print(f"   数据库：{entry['db_path']}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    rows = list_projects()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("还没有注册任何项目。")
        print("在项目根目录运行：agent-projects init")
        return 0

    print(f"{'NAME':<24} {'DB':<4} {'RAW':<4} PATH")
    for row in rows:
        print(
            f"{row.get('name', ''):<24} "
            f"{'yes' if row['db_exists'] else 'no':<4} "
            f"{'yes' if row['raw_exists'] else 'no':<4} "
            f"{row.get('path', '')}"
        )
    print(f"\n全局索引：{index_path()}")
    return 0


def cmd_unregister(args: argparse.Namespace) -> int:
    removed = unregister_project(args.path)
    if args.json:
        print(json.dumps({"removed": removed, "path": args.path}, ensure_ascii=False))
    elif removed:
        print(f"✅ 已移除：{args.path}")
    else:
        print(f"未注册：{args.path}", file=sys.stderr)
    return 0 if removed else 1


def cmd_where(args: argparse.Namespace) -> int:
    payload = {"home": str(workflow_home()), "index": str(index_path())}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"全局目录：{payload['home']}")
        print(f"项目索引：{payload['index']}")
    return 0


def cmd_mcp_entry(args: argparse.Namespace) -> int:
    if args.all:
        results = []
        for row in list_projects():
            try:
                results.append(
                    mcp_entry(
                        row["path"],
                        router_path=args.router_path,
                        force=args.force,
                    )
                )
            except (ScaffoldError, OSError) as exc:
                results.append({"project": row.get("path"), "error": str(exc)})
        if args.json:
            print(
                json.dumps(
                    {"results": results}, ensure_ascii=False, indent=2
                )
            )
        else:
            for result in results:
                if "error" in result:
                    print(f"❌ {result['project']}：{result['error']}")
                else:
                    print(f"✅ {result['project']}")
        return 0 if all("error" not in item for item in results) else 1

    result = mcp_entry(
        args.path, router_path=args.router_path, force=args.force
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"✅ 已更新 MCP 入口：{result['project']}")
        print(f"   配置：{result['config']['path']}")
    return 0


# ---------------------------------------------------------------------------
# doctor：只读体检
# ---------------------------------------------------------------------------


def _check_mcp_config(project_root: Path) -> dict[str, Any]:
    path = project_root / ".mcp.json"
    result: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "server": None,
        "issues": [],
    }
    if not path.exists():
        result["issues"].append(".mcp.json 不存在")
        return result

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        result["issues"].append(f".mcp.json 无法解析：{exc}")
        return result

    servers = data.get("mcpServers") if isinstance(data, dict) else None
    server = (
        servers.get("agent-memory-router")
        if isinstance(servers, dict)
        else None
    )
    if not isinstance(server, dict):
        result["issues"].append("缺少 agent-memory-router 条目")
        return result
    result["server"] = server

    command = server.get("command")
    if not isinstance(command, str) or not command.strip():
        result["issues"].append("command 为空")
    else:
        resolved = shutil.which(command)
        command_path = Path(command).expanduser()
        if resolved:
            result["command_resolved"] = resolved
        elif command_path.exists():
            result["command_resolved"] = str(command_path)
        else:
            result["issues"].append(f"command 不存在：{command}")

    args = server.get("args")
    if not isinstance(args, list):
        result["issues"].append("args 不是数组")
        return result

    project_arg: str | None = None
    for index, arg in enumerate(args):
        if arg == "--project_path" and index + 1 < len(args):
            project_arg = args[index + 1]
            break
    result["project_arg"] = project_arg
    if project_arg is None:
        result["issues"].append("缺少 --project_path（会退回 cwd）")
    elif project_arg != "auto":
        try:
            same = (
                Path(project_arg).expanduser().resolve()
                == project_root.resolve()
            )
        except OSError:
            same = False
        if not same:
            result["issues"].append(
                f"--project_path 指向 {project_arg}，不是当前项目根"
            )

    if args and isinstance(args[0], str) and args[0].endswith(".py"):
        if not Path(args[0]).expanduser().exists():
            result["issues"].append(f"mcp_server.py 不存在：{args[0]}")

    return result


def _check_database(project_root: Path) -> dict[str, Any]:
    import memory_core

    db_path = project_root / "memory.db"
    result: dict[str, Any] = {
        "path": str(db_path),
        "exists": db_path.exists(),
        "integrity": None,
        "entities": 0,
        "raw": {},
        "missing": [],
        "orphans": [],
        "sidecars": {},
        "issues": [],
    }
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            result["sidecars"][suffix] = sidecar.stat().st_size

    if not db_path.exists():
        result["issues"].append("memory.db 不存在")
        return result

    uri = db_path.as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        result["issues"].append(f"无法只读打开 memory.db：{exc}")
        return result

    try:
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            result["integrity"] = row[0] if row else None
            if result["integrity"] != "ok":
                result["issues"].append(
                    f"integrity_check 返回 {result['integrity']}"
                )
        except sqlite3.Error as exc:
            result["issues"].append(f"integrity_check 失败：{exc}")

        try:
            rows = conn.execute(
                "SELECT id, file_path FROM entities ORDER BY id"
            ).fetchall()
        except sqlite3.Error as exc:
            result["issues"].append(f"读取 entities 失败：{exc}")
            rows = []

        result["entities"] = len(rows)

        if rows:
            memory_core.configure(project_root)
            for rid, file_path in rows:
                try:
                    info = memory_core.inspect_raw_path(rid, file_path)
                except memory_core.MemoryRouterError as exc:
                    result["raw"]["missing"] = (
                        result["raw"].get("missing", 0) + 1
                    )
                    result["missing"].append(
                        {
                            "id": rid,
                            "file_path": file_path,
                            "error": str(exc),
                        }
                    )
                    continue

                status = info["status"]
                result["raw"][status] = result["raw"].get(status, 0) + 1
                if status == "missing":
                    result["missing"].append(
                        {
                            "id": rid,
                            "file_path": file_path,
                            "attempted": info["attempted"],
                        }
                    )

            raw_dir = project_root / "raw_data"
            if raw_dir.is_dir():
                known = {rid for rid, _ in rows}
                try:
                    children = list(raw_dir.iterdir())
                except OSError as exc:
                    result["issues"].append(f"读取 raw_data 失败：{exc}")
                    children = []
                for child in children:
                    if child.is_dir() and child.name not in known:
                        result["orphans"].append(child.name)

        if result["missing"]:
            result["issues"].append(
                f"{len(result['missing'])} 条记录原文缺失"
            )
        if result["orphans"]:
            result["issues"].append(
                f"{len(result['orphans'])} 个孤儿 raw 目录"
            )
    finally:
        conn.close()

    return result


def _check_project(entry: dict[str, Any]) -> dict[str, Any]:
    root = Path(entry.get("path", ".")).expanduser()
    result: dict[str, Any] = {
        "name": entry.get("name") or root.name,
        "path": str(root),
        "exists": root.exists() and root.is_dir(),
        "db": None,
        "mcp": None,
        "issues": [],
    }
    if not result["exists"]:
        result["issues"].append("项目目录不存在（迁移后路径可能已变化）")
        return result

    root = root.resolve()
    result["path"] = str(root)
    result["db"] = _check_database(root)
    result["mcp"] = _check_mcp_config(root)
    result["issues"].extend(result["db"]["issues"])
    result["issues"].extend(result["mcp"]["issues"])
    return result


def doctor(project_paths: list[str] | None = None) -> dict[str, Any]:
    """只读体检：不创建数据库、不修改配置、不清理文件。"""
    index = index_path()
    report: dict[str, Any] = {
        "index": str(index),
        "index_exists": index.exists(),
        "projects": [],
        "issues": [],
        "ok": False,
    }
    if project_paths:
        entries = [
            {"name": Path(path).expanduser().name, "path": path}
            for path in project_paths
        ]
    else:
        if not index.exists():
            report["issues"].append(f"全局项目索引不存在：{index}")
        entries = list_projects()

    report["projects"] = [_check_project(entry) for entry in entries]
    for project in report["projects"]:
        report["issues"].extend(
            f"{project['name']}: {issue}" for issue in project["issues"]
        )
    report["ok"] = not report["issues"]
    return report


def _print_doctor(report: dict[str, Any]) -> None:
    print(f"项目索引：{report['index']}")
    if not report["projects"]:
        print("没有可检查的项目。")

    for project in report["projects"]:
        mark = "✅" if not project["issues"] else "❌"
        print(f"{mark} {project['name']}  {project['path']}")

        db = project["db"]
        if db:
            raw = ", ".join(f"{k}={v}" for k, v in sorted(db["raw"].items()))
            print(
                f"   DB: {db['integrity'] or 'n/a'}，{db['entities']} 条"
                f"；raw: {raw or '无'}"
            )
            for item in db["missing"]:
                print(f"   缺失原文：{item['id']} -> {item['file_path']}")
            if db["orphans"]:
                print(f"   孤儿 raw 目录：{', '.join(db['orphans'])}")
            if db["sidecars"]:
                side = ", ".join(
                    f"{k}={v}B" for k, v in db["sidecars"].items()
                )
                print(f"   sidecar: {side}")

        mcp = project["mcp"]
        if mcp:
            if mcp["server"]:
                print(
                    f"   MCP: command={mcp['server'].get('command')}，"
                    f"--project_path={mcp.get('project_arg')}"
                )
            else:
                print("   MCP: 无 agent-memory-router 条目")

        for issue in project["issues"]:
            print(f"   - {issue}")

    if report["ok"]:
        print("\n✅ 全部正常")
    else:
        print(f"\n❌ {len(report['issues'])} 个问题")


def cmd_doctor(args: argparse.Namespace) -> int:
    report = doctor(args.project)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_doctor(report)
    return 0 if report["ok"] else 1


# ---------------------------------------------------------------------------
# repair：修复配置与路径（默认 dry-run）
# ---------------------------------------------------------------------------


def repair_project(
    project_path: str | Path,
    *,
    apply: bool = False,
    clean_sidecars: bool = False,
    router_path: str | Path | None = None,
) -> dict[str, Any]:
    """修复单个项目；`apply=False` 时只报告，不写文件。"""
    import memory_core

    root = Path(project_path).expanduser().resolve()
    result: dict[str, Any] = {
        "project": str(root),
        "exists": root.exists() and root.is_dir(),
        "apply": apply,
        "actions": [],
        "issues": [],
    }
    if not result["exists"]:
        result["issues"].append("项目目录不存在")
        return result

    memory_core.configure(root)
    db_path = root / "memory.db"

    if not db_path.exists():
        result["issues"].append("memory.db 不存在")
    else:
        rows: list[dict[str, Any]] = []
        offset = 0
        try:
            while True:
                batch = memory_core.list_entities(limit=50, offset=offset)
                if not batch:
                    break
                rows.extend(batch)
                offset += len(batch)
                if len(batch) < 50:
                    break
        except (sqlite3.Error, memory_core.MemoryRouterError) as exc:
            result["issues"].append(f"读取记忆库失败：{exc}")

        changes: list[tuple[str, str]] = []
        for row in rows:
            rid = row["id"]
            try:
                info = memory_core.inspect_raw_path(rid, row["file_path"])
            except memory_core.MemoryRouterError as exc:
                result["issues"].append(f"{rid}: {exc}")
                continue

            status = info["status"]
            if status == "relative":
                continue
            if status in ("absolute", "fallback"):
                new_path = f"raw_data/{rid}/raw.txt"
                changes.append((new_path, rid))
                result["actions"].append(
                    {
                        "kind": "file_path",
                        "id": rid,
                        "from": row["file_path"],
                        "to": new_path,
                    }
                )
            else:
                result["issues"].append(f"{rid}: 原文缺失，未修复")

        if changes and apply:
            backup = _backup(db_path, root)
            if backup is not None:
                result["actions"].append(
                    {"kind": "backup", "path": str(backup)}
                )
            try:
                with memory_core.connect() as conn:
                    conn.executemany(
                        "UPDATE entities SET file_path = ? WHERE id = ?",
                        changes,
                    )
            except (sqlite3.Error, memory_core.MemoryRouterError) as exc:
                result["issues"].append(f"写入记忆库失败：{exc}")

    wal = Path(str(db_path) + "-wal")
    if wal.exists():
        size = wal.stat().st_size
        result["actions"].append(
            {"kind": "sidecar", "path": str(wal), "size": size}
        )
        if apply and clean_sidecars and size == 0:
            try:
                wal.unlink()
                result["actions"].append(
                    {"kind": "sidecar_deleted", "path": str(wal)}
                )
            except OSError as exc:
                result["issues"].append(f"删除 WAL 失败：{exc}")
        elif size > 0:
            result["issues"].append(f"{wal.name} 非空（{size} 字节），未删除")

    shm = Path(str(db_path) + "-shm")
    if shm.exists():
        result["actions"].append(
            {"kind": "sidecar", "path": str(shm), "size": shm.stat().st_size}
        )
        if apply and clean_sidecars:
            try:
                shm.unlink()
                result["actions"].append(
                    {"kind": "sidecar_deleted", "path": str(shm)}
                )
            except OSError as exc:
                result["issues"].append(f"删除 SHM 失败：{exc}")

    router = resolve_router_path(router_path)
    mcp_path = root / ".mcp.json"
    desired = _mcp_entry(root, router)
    current: dict[str, Any] | None = None
    if mcp_path.exists():
        try:
            data = json.loads(mcp_path.read_text(encoding="utf-8"))
            servers = data.get("mcpServers") if isinstance(data, dict) else {}
            entry = (
                servers.get("agent-memory-router")
                if isinstance(servers, dict)
                else None
            )
            current = entry if isinstance(entry, dict) else None
        except (OSError, json.JSONDecodeError):
            current = None

    if current != desired:
        result["actions"].append(
            {"kind": "mcp_entry", "path": str(mcp_path)}
        )
        if apply:
            try:
                merged = _merge_mcp_config(root, router, force=False)
                result["actions"].append(
                    {"kind": "mcp_entry_written", "path": merged["path"]}
                )
            except ScaffoldError as exc:
                result["issues"].append(f"重写 .mcp.json 失败：{exc}")

    return result


def _relocate_index(root: Path, apply: bool) -> dict[str, Any]:
    """按项目名，在迁移后的根目录里重新定位索引条目。"""
    from project_registry import (
        index_path,
        list_projects,
        register_project,
        unregister_project,
    )

    index = index_path()
    result: dict[str, Any] = {
        "index": str(index),
        "actions": [],
        "issues": [],
    }
    if not index.exists():
        result["issues"].append("全局项目索引不存在")
        return result
    if not root.exists() or not root.is_dir():
        result["issues"].append(f"根目录不存在：{root}")
        return result

    backup: Path | None = None
    for row in list_projects():
        old_path = row.get("path")
        if not old_path:
            continue
        old = Path(old_path).expanduser()
        if old.exists():
            continue
        name = row.get("name") or old.name
        candidates = [
            child
            for child in root.iterdir()
            if child.is_dir() and child.name.lower() == name.lower()
        ]
        if not candidates:
            result["issues"].append(f"{name}: 未在 {root} 找到同名目录")
            continue
        new = candidates[0].resolve()
        result["actions"].append(
            {
                "kind": "relocate",
                "name": name,
                "from": str(old),
                "to": str(new),
            }
        )
        if apply:
            if backup is None:
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                backup = index.with_name(index.name + f".bak-{stamp}")
                shutil.copy2(index, backup)
                result["actions"].append(
                    {"kind": "backup", "path": str(backup)}
                )
            unregister_project(old)
            register_project(
                new, name=name, router_path=resolve_router_path()
            )
    return result


def repair(
    project_path: str | Path = ".",
    *,
    all_projects: bool = False,
    root: str | Path | None = None,
    apply: bool = False,
    clean_sidecars: bool = False,
    router_path: str | Path | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "apply": apply,
        "relocation": None,
        "projects": [],
        "issues": [],
    }
    if root:
        report["relocation"] = _relocate_index(
            Path(root).expanduser().resolve(), apply
        )
        report["issues"].extend(report["relocation"]["issues"])

    if all_projects:
        paths = [row["path"] for row in list_projects() if row.get("path")]
    else:
        paths = [str(project_path)]

    for path in paths:
        report["projects"].append(
            repair_project(
                path,
                apply=apply,
                clean_sidecars=clean_sidecars,
                router_path=router_path,
            )
        )
    for project in report["projects"]:
        report["issues"].extend(
            f"{project['project']}: {issue}" for issue in project["issues"]
        )
    report["ok"] = not report["issues"]
    return report


def _print_repair(report: dict[str, Any]) -> None:
    mode = "APPLY" if report["apply"] else "DRY-RUN"
    print(f"repair [{mode}]")

    relocation = report.get("relocation")
    if relocation:
        print(f"索引重定位：{relocation['index']}")
        for action in relocation["actions"]:
            print(f"  - {action}")
        for issue in relocation["issues"]:
            print(f"  ! {issue}")

    for project in report["projects"]:
        print(f"=== {project['project']} ===")
        for action in project["actions"]:
            if action["kind"] == "file_path":
                print(
                    f"  file_path: {action['id']}  "
                    f"{action['from']} -> {action['to']}"
                )
            else:
                print(
                    f"  {action['kind']}: {action.get('path', '')}"
                )
        for issue in project["issues"]:
            print(f"  ! {issue}")

    if report["ok"]:
        print("\n✅ 无问题")
    else:
        print(f"\n❌ {len(report['issues'])} 个问题")
    if not report["apply"]:
        print("dry-run：未修改任何文件；加 --apply 执行。")


def cmd_repair(args: argparse.Namespace) -> int:
    report = repair(
        args.path,
        all_projects=args.all,
        root=args.root,
        apply=args.apply,
        clean_sidecars=args.clean_sidecars,
        router_path=args.router_path,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_repair(report)
    return 0 if report["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-projects",
        description="管理本机具备记忆功能的项目工作区",
    )
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("init", help="生成项目骨架、初始化记忆库并注册")
    p.add_argument("path", nargs="?", default=".", help="项目根目录，默认当前目录")
    p.add_argument("--name", help="项目名，默认取目录名")
    p.add_argument("--router-path", help="agent-memory-router-v2 的位置")
    p.add_argument("--force", action="store_true", help="覆盖已存在的 skill / 损坏的 JSON")
    p.add_argument("--no-register", action="store_true", help="只生成骨架，不写全局索引")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("register", help="只注册项目，不修改项目文件")
    p.add_argument("path", nargs="?", default=".", help="项目根目录")
    p.add_argument("--name", help="项目名")
    p.add_argument("--router-path", help="agent-memory-router-v2 的位置")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("list", help="列出已注册的项目")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("unregister", help="从全局索引移除项目")
    p.add_argument("path", help="项目根目录")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_unregister)

    p = sub.add_parser("where", help="显示全局索引位置")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_where)

    p = sub.add_parser("mcp-entry", help="只更新 .mcp.json 为可迁移入口")
    p.add_argument("path", nargs="?", default=".", help="项目根目录")
    p.add_argument(
        "--all", action="store_true", help="更新全局索引中的全部项目"
    )
    p.add_argument("--router-path", help="agent-memory-router-v2 的位置")
    p.add_argument("--force", action="store_true", help="覆盖损坏的 .mcp.json")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_mcp_entry)

    p = sub.add_parser("doctor", help="只读体检：路径、数据库、原文、MCP 配置")
    p.add_argument(
        "--project",
        action="append",
        default=None,
        help="只检查指定项目（可重复）；默认检查全局索引里的全部项目",
    )
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser(
        "repair", help="修复 .mcp.json、原文路径和 sidecar（默认 dry-run）"
    )
    p.add_argument("path", nargs="?", default=".", help="项目根目录")
    p.add_argument(
        "--all", action="store_true", help="修复全局索引中的全部项目"
    )
    p.add_argument("--root", help="迁移后项目所在根目录；用于重定位索引条目")
    p.add_argument("--apply", action="store_true", help="实际写入；默认只报告")
    p.add_argument(
        "--clean-sidecars",
        action="store_true",
        help="删除 0 字节 WAL 和 SHM（可能失败）",
    )
    p.add_argument("--router-path", help="agent-memory-router-v2 的位置")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.set_defaults(func=cmd_repair)

    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        return cmd_list(argparse.Namespace(json=False))

    try:
        return int(args.func(args))
    except (ProjectRegistryError, ScaffoldError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
