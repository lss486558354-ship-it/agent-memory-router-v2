"""生成人读的能力清单摘要。"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .model import (
    effective_decision,
    ensure_project_ignore,
    project_report_path,
    report_path,
    summarize,
    write_text_atomic,
)


def _cap_line(capability: dict[str, Any], decision: str) -> str:
    cap_id = capability.get("id", "?")
    display = capability.get("display") or cap_id
    version = capability.get("version")
    suffix = f" ({version})" if version else ""
    return f"- `{cap_id}` — {display}{suffix} [{capability.get('status')}/{decision}]"


def _section(
    title: str,
    capabilities: list[dict[str, Any]],
    policy: dict[str, Any],
    *,
    limit: int = 80,
) -> list[str]:
    lines = [f"## {title}", ""]
    if not capabilities:
        return [*lines, "_无_", ""]
    for capability in capabilities[:limit]:
        lines.append(_cap_line(capability, effective_decision(capability, policy)))
    if len(capabilities) > limit:
        lines.append(f"- …还有 {len(capabilities) - limit} 项，见 observed.json")
    lines.append("")
    return lines


def _diff_lines(diff: dict[str, list[dict[str, Any]]] | None) -> list[str]:
    lines = ["## 变更", ""]
    if not diff:
        return [*lines, "_本次没有提供 diff。_", ""]
    added = diff.get("added", [])
    removed = diff.get("removed", [])
    changed = diff.get("changed", [])
    if not (added or removed or changed):
        return [*lines, "_没有变化。_", ""]
    if added:
        lines.append(f"### 新增（{len(added)}）")
        for item in added[:50]:
            cap = item.get("capability", {})
            lines.append(
                f"- `{item.get('id')}` — {cap.get('display', '')} "
                f"[{cap.get('risk', 'unknown')}]"
            )
        if len(added) > 50:
            lines.append(f"- …还有 {len(added) - 50} 项")
        lines.append("")
    if removed:
        lines.append(f"### 消失（{len(removed)}）")
        for item in removed[:50]:
            lines.append(f"- `{item.get('id')}`")
        lines.append("")
    if changed:
        lines.append(f"### 变化（{len(changed)}）")
        for item in changed[:50]:
            fields = item.get("fields", {})
            field_text = ", ".join(
                f"{name}: {values.get('before')} → {values.get('after')}"
                for name, values in fields.items()
            )
            lines.append(f"- `{item.get('id')}` — {field_text}")
        if len(changed) > 50:
            lines.append(f"- …还有 {len(changed) - 50} 项")
        lines.append("")
    return lines


def build_report(
    observed: dict[str, Any],
    policy: dict[str, Any],
    diff: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    capabilities = [
        cap for cap in observed.get("capabilities", []) if isinstance(cap, dict)
    ]
    summary = summarize(observed, policy)
    status_counts = Counter(str(cap.get("status", "unknown")) for cap in capabilities)
    skill_aggregates = [cap for cap in capabilities if cap.get("kind") == "skills"]
    skill_entries = [cap for cap in capabilities if cap.get("kind") == "skill"]
    visible = [
        cap for cap in capabilities if cap.get("kind") not in ("skill", "skills")
    ]
    direct = [
        cap
        for cap in visible
        if cap.get("status") != "missing"
        and effective_decision(cap, policy) == "allow"
    ]
    ask = [
        cap
        for cap in visible
        if cap.get("status") != "missing"
        and effective_decision(cap, policy) == "ask"
    ]
    denied = [
        cap
        for cap in visible
        if cap.get("status") != "missing"
        and effective_decision(cap, policy) == "deny"
    ]
    missing = [cap for cap in capabilities if cap.get("status") == "missing"]
    errors = [cap for cap in capabilities if cap.get("status") == "error"]

    lines = [
        "# Agent 能力清单",
        "",
        "> 这是环境盘点，不是授权。实际使用仍以 policy.json 和人类确认为准。",
        "",
        "## 概览",
        "",
        f"- 生成时间：{observed.get('generated_at')}",
        f"- 探测模式：{observed.get('probe', {}).get('mode', 'unknown')}",
        f"- 能力总数：{summary['total']}",
        f"- 状态：{dict(sorted(status_counts.items()))}",
        f"- 授权分布：{summary['decisions']}",
        f"- 已 review id：{len(policy.get('reviewed', []))}",
        f"- skill 条目：{summary['skills']}（会话是否加载 = unknown）",
        "",
    ]
    lines.extend(_section("直接可用（policy=allow）", direct, policy))
    lines.extend(_section("使用前询问（policy=ask）", ask, policy))
    lines.extend(_section("拒绝（policy=deny）", denied, policy))
    lines.extend(_section("缺失或未安装", missing, policy))
    if errors:
        lines.extend(_section("探测错误", errors, policy))

    lines.extend(["## Skills", ""])
    if not skill_aggregates:
        lines.append("- 未发现 skill 根目录。")
    else:
        for aggregate in skill_aggregates:
            details = aggregate.get("details", {})
            lines.append(
                f"- `{aggregate.get('id')}`：{details.get('count', 0)} 个；"
                "会话是否加载 = unknown"
            )
    if skill_entries:
        lines.append(
            "- 单个 skill 的 id、哈希和状态在 observed.json；"
            "用 `agent-capabilities explain skill.user.<name>` 查看。"
        )
    lines.append("")

    lines.extend(_diff_lines(diff))
    lines.extend(
        [
            "## 更新与策略",
            "",
            "- 重新观察：`agent-capabilities refresh`",
            "- 只比较、不写入：`agent-capabilities diff`",
            "- 修改授权：编辑 `~/.agent-workflow/capabilities/policy.json`",
            "- 校验策略：`agent-capabilities policy validate`",
            "",
            "新发现能力默认 `ask`；`refresh` 永远不会修改 policy。",
            "",
        ]
    )
    return "\n".join(lines)


def write_reports(
    observed: dict[str, Any],
    policy: dict[str, Any],
    project_root: str | Path,
    diff: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Path]:
    """写机器级和项目级报告；项目目录下不放绝对路径和凭证。"""
    content = build_report(observed, policy, diff)
    global_path = write_text_atomic(report_path(), content)
    project_path = write_text_atomic(project_report_path(project_root), content)
    ensure_project_ignore(project_root)
    return {"global": global_path, "project": project_path}
