from __future__ import annotations

import json
from pathlib import Path

from capabilities import cli, model, probe, report


class FakeRunner:
    def __init__(self, commands: dict[str, tuple[int, str]]) -> None:
        self.commands = commands

    def which(self, command: str) -> str | None:
        return f"/fake/{command}" if command in self.commands else None

    def run(self, command: str, args, timeout: float) -> probe.CommandResult:
        if command not in self.commands:
            return probe.CommandResult(found=False)
        code, output = self.commands[command]
        return probe.CommandResult(found=True, exit_code=code, stdout=output)


def test_extract_version() -> None:
    assert probe.extract_version("Python 3.12.10") == "3.12.10"
    assert probe.extract_version("pytest 9.2.0") == "9.2.0"
    assert probe.extract_version("no version here") is None


def test_probe_commands_never_stores_raw_output() -> None:
    spec = probe.CommandSpec(
        "cli.demo", "demo", "Demo", ("--version",), "local_read"
    )
    caps = probe.probe_commands(
        FakeRunner({"demo": (0, "demo 1.2.3\nC:\\Users\\alice\\bin\\demo")}),
        specs=[spec],
    )
    assert caps[0]["status"] == "available"
    assert caps[0]["version"] == "1.2.3"
    serialized = json.dumps(caps)
    assert "alice" not in serialized
    assert "C:\\\\Users" not in serialized


def test_probe_commands_missing() -> None:
    spec = probe.CommandSpec(
        "cli.demo", "demo", "Demo", ("--version",), "local_read"
    )
    caps = probe.probe_commands(FakeRunner({}), specs=[spec])
    assert caps[0]["status"] == "missing"


def test_probe_paths_does_not_store_path(tmp_path: Path) -> None:
    target = tmp_path / "tool.exe"
    target.write_text("x", encoding="utf-8")
    spec = probe.PathSpec("app.demo", "Demo", (str(target),), "local_read")
    caps = probe.probe_paths(specs=[spec])
    assert caps[0]["status"] == "available"
    assert str(tmp_path) not in json.dumps(caps)


def test_skills_are_inventory_only(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    skill_dir = tmp_path / "home" / ".claude" / "skills" / "My Skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "description: super-secret-description\n", encoding="utf-8"
    )
    caps = probe.probe_skills(project, home=tmp_path / "home")
    serialized = json.dumps(caps)
    assert "super-secret-description" not in serialized
    skill = next(cap for cap in caps if cap["id"] == "skill.user.my-skill")
    assert skill["details"]["session_loaded"] == "unknown"


def test_mcp_env_values_are_not_stored(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    config = {
        "mcpServers": {
            "demo": {
                "command": "demo-server",
                "env": {"TOKEN": "mcp-super-secret"},
            }
        }
    }
    (project / ".mcp.json").write_text(json.dumps(config), encoding="utf-8")
    caps = probe.probe_mcp(project)
    serialized = json.dumps(caps)
    assert "mcp-super-secret" not in serialized
    assert "demo-server" not in serialized
    assert any(cap["id"] == "mcp.project.demo" for cap in caps)


def test_playwright_browser_inventory(tmp_path: Path) -> None:
    build = tmp_path / "home" / "AppData" / "Local" / "ms-playwright" / "chromium-123"
    build.mkdir(parents=True)
    caps = probe.probe_playwright_browsers(home=tmp_path / "home")
    assert caps[0]["status"] == "available"
    assert str(tmp_path) not in json.dumps(caps)


def test_policy_defaults_and_rules() -> None:
    policy = model.default_policy()
    policy["reviewed"] = ["x"]
    assert model.effective_decision(
        {"id": "x", "risk": "local_read"}, policy
    ) == "allow"
    assert model.effective_decision(
        {"id": "x", "risk": "local_write"}, policy
    ) == "ask"
    policy["rules"]["x"] = {"decision": "allow"}
    assert model.effective_decision(
        {"id": "x", "risk": "local_write"}, policy
    ) == "allow"
    assert model.effective_decision(
        {"id": "y", "risk": "unknown"}, policy
    ) == "ask"


def test_new_capabilities_default_to_ask() -> None:
    policy = model.policy_for_observed(
        {"capabilities": [{"id": "known", "risk": "local_read"}]}
    )
    assert model.effective_decision(
        {"id": "known", "risk": "local_read"}, policy
    ) == "allow"
    assert model.effective_decision(
        {"id": "new-local-read", "risk": "local_read"}, policy
    ) == "ask"
    policy["rules"]["new-local-read"] = {"decision": "allow"}
    assert model.effective_decision(
        {"id": "new-local-read", "risk": "local_read"}, policy
    ) == "allow"


def test_policy_validation() -> None:
    assert model.validate_policy(model.default_policy()) == []
    errors = model.validate_policy(
        {"schema_version": 99, "defaults": {"bogus": "allow"}, "rules": {}}
    )
    assert errors


def test_diff_reports_added_removed_and_changed() -> None:
    old = {
        "capabilities": [
            {"id": "a", "status": "available", "version": "1"},
            {"id": "b", "status": "available", "version": "1"},
        ]
    }
    new = {
        "capabilities": [
            {"id": "a", "status": "available", "version": "2"},
            {"id": "c", "status": "available", "version": "1"},
        ]
    }
    diff = model.diff_observed(old, new)
    assert [item["id"] for item in diff["added"]] == ["c"]
    assert [item["id"] for item in diff["removed"]] == ["b"]
    assert diff["changed"][0]["id"] == "a"
    assert model.has_changes(diff)


def test_report_is_inventory_not_authorization(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_WORKFLOW_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    observed = {
        "schema_version": 1,
        "generated_at": model.now_iso(),
        "probe": {"mode": "quick"},
        "capabilities": [
            {
                "id": "cli.demo",
                "kind": "cli",
                "display": "Demo",
                "status": "available",
                "risk": "local_read",
                "version": "1.0",
                "fingerprint": None,
            },
            {
                "id": "skill.user.demo",
                "kind": "skill",
                "display": "demo",
                "status": "available",
                "risk": "unknown",
                "version": None,
                "fingerprint": "abc",
                "details": {"session_loaded": "unknown"},
            },
        ],
    }
    policy = model.default_policy()
    text = report.build_report(observed, policy)
    assert "环境盘点，不是授权" in text
    assert "会话是否加载 = unknown" in text
    written = report.write_reports(observed, policy, project)
    assert written["global"].exists()
    assert written["project"].exists()
    assert (project / ".agent-workflow" / ".gitignore").exists()


def test_cli_status_json(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AGENT_WORKFLOW_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    observed = {
        "schema_version": 1,
        "generated_at": model.now_iso(),
        "probe": {"mode": "quick"},
        "capabilities": [
            {
                "id": "cli.demo",
                "kind": "cli",
                "display": "Demo",
                "status": "available",
                "risk": "local_read",
                "version": "1.0",
                "fingerprint": None,
            }
        ],
    }
    model.write_observed(observed)
    assert cli.main(["status", "--json", "--project_path", str(project)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["total"] == 1
    assert payload["stale"] is False
