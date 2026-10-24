"""在任意项目根目录注册当前项目。

    cd D:/my-project
    python D:/agent-memory-router-v2/register_project.py

    python register_project.py --path D:/my-project --name my-project
    python register_project.py --json

只写全局索引 `~/.agent-workflow/projects_index.json`，
不修改项目文件；需要一键生成骨架请用 `agent-projects init`。
"""

from __future__ import annotations

import argparse
import json
import sys

from project_registry import (
    ProjectRegistryError,
    index_path,
    register_project,
)


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = argparse.ArgumentParser(description="注册一个具备记忆功能的项目")
    parser.add_argument("path", nargs="?", default=".", help="项目根目录，默认当前目录")
    parser.add_argument("--name", help="项目名，默认取目录名")
    parser.add_argument("--router-path", help="agent-memory-router-v2 的位置")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    args = parser.parse_args(argv)

    try:
        entry = register_project(
            args.path, name=args.name, router_path=args.router_path
        )
    except ProjectRegistryError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0

    print("✅ 已注册项目")
    print(f"   名称：{entry['name']}")
    print(f"   路径：{entry['path']}")
    print(f"   数据库：{entry['db_path']}")
    print(f"   索引：{index_path()}")
    print("   查看全部：agent-projects list")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
