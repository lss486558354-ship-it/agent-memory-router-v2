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
import shutil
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


def _mcp_entry(project_root: Path, router_root: Path) -> dict[str, Any]:
    # 用当前解释器，避免编辑器环境里 `python` 指向另一个没装 mcp 的环境
    return {
        "command": sys.executable,
        "args": [
            str(router_root / "mcp_server.py"),
            "--project_path",
            str(project_root),
        ],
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
