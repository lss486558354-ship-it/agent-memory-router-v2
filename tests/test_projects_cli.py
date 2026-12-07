"""脚手架与 `agent-projects` 命令的测试。

重点不是文件是否存在，而是：
- `.mcp.json` 必须把当前项目绝对路径传给 Server
- 重新初始化不能覆盖用户已有配置
- 两个项目生成的数据库互不相通
"""

from __future__ import annotations

import json
import shutil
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
    assert entry["args"][-2:] == ["--project_path", "auto"]
    assert entry["env"]["PYTHONUTF8"] == "1"
    assert Path(entry["command"]).exists()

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


# ---------------------------------------------------------------------------
# doctor：只读体检
# ---------------------------------------------------------------------------


def test_doctor_ok(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    memory_core.configure(project)
    memory_core.add_entity(type="note", title="体检记录", content="正文")

    code = projects_cli.main(["doctor", "--json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    project_report = report["projects"][0]
    assert project_report["db"]["integrity"] == "ok"
    assert project_report["db"]["entities"] == 1
    assert project_report["db"]["raw"] == {"relative": 1}
    assert project_report["mcp"]["issues"] == []


def test_doctor_is_read_only(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)
    register_project.register_project(project, router_path=ROOT)

    assert not (project / "memory.db").exists()

    projects_cli.main(["doctor", "--json"])

    assert not (project / "memory.db").exists()


def test_doctor_reports_missing_db(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)
    register_project.register_project(project, router_path=ROOT)

    code = projects_cli.main(["doctor", "--json"])

    assert code == 1
    report = json.loads(capsys.readouterr().out)
    issues = report["projects"][0]["issues"]
    assert any("memory.db 不存在" in issue for issue in issues)


def test_doctor_reports_missing_raw(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    memory_core.configure(project)
    record = memory_core.add_entity(
        type="note", title="待删原文", content="正文"
    )
    (project / "raw_data" / record["id"] / "raw.txt").unlink()

    code = projects_cli.main(["doctor", "--json"])

    assert code == 1
    report = json.loads(capsys.readouterr().out)
    db = report["projects"][0]["db"]
    assert db["raw"]["missing"] == 1
    assert db["missing"][0]["id"] == record["id"]


def test_doctor_reports_bad_mcp_command(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    mcp_path = project / ".mcp.json"
    data = json.loads(mcp_path.read_text(encoding="utf-8"))
    data["mcpServers"]["agent-memory-router"]["command"] = str(
        project / "missing-python.exe"
    )
    mcp_path.write_text(json.dumps(data), encoding="utf-8")

    code = projects_cli.main(["doctor", "--json"])

    assert code == 1
    report = json.loads(capsys.readouterr().out)
    issues = report["projects"][0]["mcp"]["issues"]
    assert any("command 不存在" in issue for issue in issues)


def test_doctor_counts_legacy_fallback(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    memory_core.configure(project)
    record = memory_core.add_entity(type="note", title="旧路径", content="正文")
    with memory_core.connect() as conn:
        conn.execute(
            "UPDATE entities SET file_path = ? WHERE id = ?",
            (r"D:\old-machine\raw_data\missing\raw.txt", record["id"]),
        )

    code = projects_cli.main(["doctor", "--json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["projects"][0]["db"]["raw"] == {"fallback": 1}


def test_doctor_reports_dead_index_entry(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)
    register_project.register_project(project, router_path=ROOT)
    shutil.rmtree(project)

    code = projects_cli.main(["doctor", "--json"])

    assert code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["projects"][0]["exists"] is False
    assert any(
        "项目目录不存在" in issue
        for issue in report["projects"][0]["issues"]
    )


# ---------------------------------------------------------------------------
# 可迁移 MCP 入口
# ---------------------------------------------------------------------------


def test_mcp_entry_updates_config(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = make_project(tmp_path)

    code = projects_cli.main(
        ["mcp-entry", str(project), "--router-path", str(ROOT), "--json"]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    config = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))
    entry = config["mcpServers"]["agent-memory-router"]
    assert entry["args"][-2:] == ["--project_path", "auto"]
    assert Path(entry["command"]).exists()
    assert "launcher" not in payload


def test_mcp_entry_all_updates_registered_projects(
    registry_home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = make_project(tmp_path, "first")
    second = make_project(tmp_path, "second")
    register_project.register_project(first, router_path=ROOT)
    register_project.register_project(second, router_path=ROOT)

    code = projects_cli.main(
        ["mcp-entry", "--all", "--router-path", str(ROOT), "--json"]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["results"]) == 2
    for project in (first, second):
        config = json.loads(
            (project / ".mcp.json").read_text(encoding="utf-8")
        )
        entry = config["mcpServers"]["agent-memory-router"]
        assert entry["args"][-2:] == ["--project_path", "auto"]


# ---------------------------------------------------------------------------
# repair
# ---------------------------------------------------------------------------


def test_repair_dry_run_keeps_absolute_path(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    memory_core.configure(project)
    record = memory_core.add_entity(
        type="note", title="旧路径", content="正文"
    )
    absolute = str(project / "raw_data" / record["id"] / "raw.txt")
    with memory_core.connect() as conn:
        conn.execute(
            "UPDATE entities SET file_path = ? WHERE id = ?",
            (absolute, record["id"]),
        )

    report = projects_cli.repair_project(project, apply=False)

    assert any(a["kind"] == "file_path" for a in report["actions"])
    assert memory_core.get_entity(record["id"])["file_path"] == absolute


def test_repair_apply_rewrites_absolute_path(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    memory_core.configure(project)
    record = memory_core.add_entity(
        type="note", title="旧路径", content="正文"
    )
    absolute = str(project / "raw_data" / record["id"] / "raw.txt")
    with memory_core.connect() as conn:
        conn.execute(
            "UPDATE entities SET file_path = ? WHERE id = ?",
            (absolute, record["id"]),
        )

    projects_cli.repair_project(project, apply=True)

    assert (
        memory_core.get_entity(record["id"])["file_path"]
        == f"raw_data/{record['id']}/raw.txt"
    )
    assert memory_core.read_raw_data(record["id"])["content"] == "正文"


def test_repair_skips_missing_raw(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    memory_core.configure(project)
    record = memory_core.add_entity(
        type="note", title="缺原文", content="正文"
    )
    (project / "raw_data" / record["id"] / "raw.txt").unlink()

    report = projects_cli.repair_project(project, apply=True)

    assert any("原文缺失" in issue for issue in report["issues"])
    assert memory_core.get_entity(record["id"])["file_path"] == (
        f"raw_data/{record['id']}/raw.txt"
    )


def test_repair_rewrites_mcp_entry(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path)
    projects_cli.scaffold_project(project, router_path=ROOT)
    mcp_path = project / ".mcp.json"
    mcp_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "agent-memory-router": {
                        "command": "missing.exe",
                        "args": [],
                        "env": {},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    report = projects_cli.repair_project(project, apply=True)

    config = json.loads(mcp_path.read_text(encoding="utf-8"))
    entry = config["mcpServers"]["agent-memory-router"]
    assert entry["args"][-2:] == ["--project_path", "auto"]
    assert Path(entry["command"]).exists()
    assert any(a["kind"] == "mcp_entry_written" for a in report["actions"])


def test_repair_relocates_index(
    registry_home: Path, tmp_path: Path
) -> None:
    project = make_project(tmp_path, "old")
    projects_cli.scaffold_project(project, router_path=ROOT)
    root = tmp_path / "root"
    root.mkdir()
    moved = root / "old"
    shutil.move(str(project), str(moved))

    code = projects_cli.main(
        ["repair", "--all", "--root", str(root), "--apply", "--json"]
    )

    assert code == 0
    rows = list_projects()
    assert rows[0]["path"] == str(moved.resolve())
