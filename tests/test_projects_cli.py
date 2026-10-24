"""脚手架与 `agent-projects` 命令的测试。

重点不是文件是否存在，而是：
- `.mcp.json` 必须把当前项目绝对路径传给 Server
- 重新初始化不能覆盖用户已有配置
- 两个项目生成的数据库互不相通
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import memory_core
import projects_cli
import register_project
from project_registry import list_projects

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


def test_scaffold_creates_expected_files(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)

    result = projects_cli.scaffold_project(project, router_path=ROOT)
    root = project.resolve()

    config = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))
    entry = config["mcpServers"]["agent-memory-router"]
    assert entry["args"][0] == str(ROOT / "mcp_server.py")
    assert entry["args"][1:3] == ["--project_path", str(root)]
    assert entry["env"]["PYTHONUTF8"] == "1"

    assert (root / "memory.db").exists()
    assert (root / "raw_data").is_dir()
    assert (root / ".cursorrules").exists()
    assert (root / ".gitignore").exists()
    skill = root / ".claude" / "skills" / "memory-manager" / "SKILL.md"
    assert skill.exists()
    assert "memory-manager" in skill.read_text(encoding="utf-8")

    rows = list_projects()
    assert len(rows) == 1
    assert rows[0]["db_exists"] is True
    assert rows[0]["raw_exists"] is True
    assert result["registry"]["path"] == str(root)


def test_existing_mcp_servers_are_preserved(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    mcp_path = project / ".mcp.json"
    mcp_path.write_text(
        json.dumps({"mcpServers": {"other": {"command": "other-server"}}}),
        encoding="utf-8",
    )

    projects_cli.scaffold_project(project, router_path=ROOT)

    config = json.loads(mcp_path.read_text(encoding="utf-8"))
    assert config["mcpServers"]["other"]["command"] == "other-server"
    assert "agent-memory-router" in config["mcpServers"]


def test_skill_is_skipped_without_force(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    skill = project / ".claude" / "skills" / "memory-manager" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("custom skill", encoding="utf-8")

    result = projects_cli.scaffold_project(project, router_path=ROOT)

    assert skill.read_text(encoding="utf-8") == "custom skill"
    key = ".claude/skills/memory-manager/SKILL.md"
    assert result["files"][key]["action"] == "skipped"


def test_force_overwrites_skill_and_backs_up(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    skill = project / ".claude" / "skills" / "memory-manager" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("custom skill", encoding="utf-8")

    result = projects_cli.scaffold_project(project, router_path=ROOT, force=True)

    assert "memory-manager" in skill.read_text(encoding="utf-8")
    assert result["files"][".claude/skills/memory-manager/SKILL.md"]["backup"]
    backups = list((project / ".agent-workflow-backups").rglob("SKILL.md"))
    assert backups
    assert backups[0].read_text(encoding="utf-8") == "custom skill"


def test_cursorrules_appends_without_losing_user_rules(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    rules = project / ".cursorrules"
    rules.write_text("# 我自己的规则\n", encoding="utf-8")

    projects_cli.scaffold_project(project, router_path=ROOT)

    text = rules.read_text(encoding="utf-8")
    assert "# 我自己的规则" in text
    assert projects_cli.MANAGED_START in text
    assert text.count(projects_cli.MANAGED_START) == 1


def test_two_projects_have_isolated_databases(
    registry_home: Path, tmp_path: Path
) -> None:
    first = make_project(tmp_path, "first")
    second = make_project(tmp_path, "second")
    projects_cli.scaffold_project(first, router_path=ROOT)
    projects_cli.scaffold_project(second, router_path=ROOT)

    memory_core.configure(first)
    memory_core.add_entity(type="note", title="只属于 first", content="正文")

    memory_core.configure(second)
    assert memory_core.search_memory("只属于 first") == []

    memory_core.configure(first)
    assert len(memory_core.search_memory("只属于 first")) == 1


def test_cli_init_and_list_json(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)

    code = projects_cli.main(
        ["init", str(project), "--router-path", str(ROOT), "--json"]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"] == str(project.resolve())

    code = projects_cli.main(["list", "--json"])
    assert code == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert rows[0]["name"] == "demo"


def test_register_script(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)

    code = register_project.main(
        [str(project), "--router-path", str(ROOT), "--json"]
    )

    assert code == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["path"] == str(project.resolve())
    assert len(list_projects()) == 1
