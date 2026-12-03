"""能力清单与授权策略的数据模型。

设计原则：
- observed 是机器生成的环境快照，不是授权；
- policy 是人维护的授权白名单，refresh 永远不改它；
- 新能力默认 ask，只有人显式修改 policy 才会变成 allow。
"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from project_registry import workflow_home

SCHEMA_VERSION = 1
OBSERVED_FILENAME = "observed.json"
POLICY_FILENAME = "policy.json"
REPORT_FILENAME = "REPORT.md"
PROJECT_REPORT_NAME = "CAPABILITIES.md"

RISK_LEVELS = (
    "local_read",
    "local_write",
    "external_read",
    "external_write",
    "install",
    "credential",
    "system",
    "outbound",
    "unknown",
)
DECISIONS = ("allow", "ask", "deny")
DEFAULT_DECISION_BY_RISK = {
    "local_read": "allow",
    "local_write": "ask",
    "external_read": "ask",
    "external_write": "ask",
    "install": "ask",
    "credential": "ask",
    "system": "ask",
    "outbound": "ask",
    "unknown": "ask",
}


class CapabilityError(RuntimeError):
    """能力清单或策略相关错误。"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def capability_home() -> Path:
    """机器级能力目录：`~/.agent-workflow/capabilities`。"""
    return workflow_home() / "capabilities"


def observed_path() -> Path:
    return capability_home() / OBSERVED_FILENAME


def policy_path() -> Path:
    return capability_home() / POLICY_FILENAME


def report_path() -> Path:
    return capability_home() / REPORT_FILENAME


def project_report_path(project_root: str | Path) -> Path:
    root = Path(project_root).expanduser().resolve()
    return root / ".agent-workflow" / PROJECT_REPORT_NAME


def state_paths() -> dict[str, Path]:
    return {
        "home": capability_home(),
        "observed": observed_path(),
        "policy": policy_path(),
        "report": report_path(),
    }


def default_policy() -> dict[str, Any]:
    timestamp = now_iso()
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": timestamp,
        "updated_at": timestamp,
        "defaults": dict(DEFAULT_DECISION_BY_RISK),
        "reviewed": [],
        "rules": {},
    }


def policy_for_observed(observed: dict[str, Any]) -> dict[str, Any]:
    """首次初始化：把当前观察到的 id 记入 reviewed。

    之后新出现的 id 不在 reviewed 中，会按 ask 处理；
    refresh 不会自动把它们加入 reviewed。
    """
    policy = default_policy()
    policy["reviewed"] = sorted(
        str(cap.get("id"))
        for cap in observed.get("capabilities", [])
        if isinstance(cap, dict) and cap.get("id")
    )
    return policy


def validate_policy(policy: Any) -> list[str]:
    """返回错误列表；空列表表示结构有效。"""
    errors: list[str] = []
    if not isinstance(policy, dict):
        return ["policy 必须是 JSON 对象"]
    if policy.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version 必须是 {SCHEMA_VERSION}")
    defaults = policy.get("defaults")
    if not isinstance(defaults, dict):
        errors.append("defaults 必须是对象")
    else:
        for risk, decision in defaults.items():
            if risk not in RISK_LEVELS:
                errors.append(f"defaults 中有未知风险级别：{risk}")
            if decision not in DECISIONS:
                errors.append(f"defaults.{risk} 的授权值无效：{decision}")
    reviewed = policy.get("reviewed")
    if reviewed is not None:
        if not isinstance(reviewed, list):
            errors.append("reviewed 必须是字符串数组")
        else:
            for item in reviewed:
                if not isinstance(item, str) or not item.strip():
                    errors.append("reviewed 中存在空或非字符串 id")
    rules = policy.get("rules")
    if not isinstance(rules, dict):
        errors.append("rules 必须是对象")
    else:
        for rule_id, rule in rules.items():
            if not isinstance(rule_id, str) or not rule_id.strip():
                errors.append("rules 中存在空 id")
                continue
            if not isinstance(rule, dict):
                errors.append(f"rules.{rule_id} 必须是对象")
                continue
            decision = rule.get("decision")
            if decision not in DECISIONS:
                errors.append(f"rules.{rule_id}.decision 无效：{decision}")
            reason = rule.get("reason")
            if reason is not None and not isinstance(reason, str):
                errors.append(f"rules.{rule_id}.reason 必须是字符串")
    return errors


def effective_decision(capability: dict[str, Any], policy: dict[str, Any]) -> str:
    """显式规则优先；未 review 的新 id 一律 ask；否则按风险默认值。"""
    rules = policy.get("rules") if isinstance(policy, dict) else None
    if isinstance(rules, dict):
        rule = rules.get(capability.get("id"))
        if isinstance(rule, dict) and rule.get("decision") in DECISIONS:
            return str(rule["decision"])
    reviewed = policy.get("reviewed") if isinstance(policy, dict) else None
    if isinstance(reviewed, list) and capability.get("id") not in reviewed:
        return "ask"
    risk = capability.get("risk", "unknown")
    defaults = policy.get("defaults") if isinstance(policy, dict) else None
    if isinstance(defaults, dict) and defaults.get(risk) in DECISIONS:
        return str(defaults[risk])
    return "ask"


def summarize(
    observed: dict[str, Any], policy: dict[str, Any] | None
) -> dict[str, Any]:
    capabilities = observed.get("capabilities", [])
    active_policy = policy or default_policy()
    statuses = Counter(str(cap.get("status", "unknown")) for cap in capabilities)
    decisions = Counter(
        effective_decision(cap, active_policy) for cap in capabilities
    )
    skills = [cap for cap in capabilities if cap.get("kind") == "skill"]
    return {
        "total": len(capabilities),
        "statuses": dict(sorted(statuses.items())),
        "decisions": dict(sorted(decisions.items())),
        "skills": len(skills),
        "generated_at": observed.get("generated_at"),
        "probe": observed.get("probe", {}),
    }


def diff_observed(
    old: dict[str, Any], new: dict[str, Any]
) -> dict[str, list[dict[str, Any]]]:
    """比较两份 observed；只比较能力字段，不涉及 policy。"""
    old_caps = {
        str(cap.get("id")): cap
        for cap in old.get("capabilities", [])
        if isinstance(cap, dict) and cap.get("id")
    }
    new_caps = {
        str(cap.get("id")): cap
        for cap in new.get("capabilities", [])
        if isinstance(cap, dict) and cap.get("id")
    }
    added = [
        {"id": cap_id, "capability": new_caps[cap_id]}
        for cap_id in sorted(set(new_caps) - set(old_caps))
    ]
    removed = [
        {"id": cap_id, "capability": old_caps[cap_id]}
        for cap_id in sorted(set(old_caps) - set(new_caps))
    ]
    changed: list[dict[str, Any]] = []
    for cap_id in sorted(set(old_caps) & set(new_caps)):
        before = old_caps[cap_id]
        after = new_caps[cap_id]
        fields: dict[str, dict[str, Any]] = {}
        for field in ("status", "version", "fingerprint", "risk", "kind"):
            if before.get(field) != after.get(field):
                fields[field] = {"before": before.get(field), "after": after.get(field)}
        if fields:
            changed.append({"id": cap_id, "fields": fields})
    return {"added": added, "removed": removed, "changed": changed}


def has_changes(diff: dict[str, list[dict[str, Any]]]) -> bool:
    return any(diff.get(key) for key in ("added", "removed", "changed"))


def _read_json(target: Path) -> Any:
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CapabilityError(f"无法读取 {target}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise CapabilityError(f"JSON 格式错误：{target}（{exc}）") from exc


def load_observed(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else observed_path()
    if not target.exists():
        raise CapabilityError("能力清单尚未初始化；先运行 agent-capabilities init")
    data = _read_json(target)
    if not isinstance(data, dict) or not isinstance(data.get("capabilities"), list):
        raise CapabilityError(f"观察文件格式不正确：{target}")
    return data


def load_policy(path: str | Path | None = None) -> dict[str, Any]:
    target = Path(path) if path else policy_path()
    if not target.exists():
        raise CapabilityError("授权策略不存在；先运行 agent-capabilities init")
    data = _read_json(target)
    errors = validate_policy(data)
    if errors:
        raise CapabilityError("授权策略无效：" + "；".join(errors))
    return data


def write_text_atomic(target: str | Path, text: str) -> Path:
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def write_json_atomic(target: str | Path, data: Any) -> Path:
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    return write_text_atomic(target, payload)


def write_observed(observed: dict[str, Any], path: str | Path | None = None) -> Path:
    return write_json_atomic(Path(path) if path else observed_path(), observed)


def write_policy(policy: dict[str, Any], path: str | Path | None = None) -> Path:
    payload = dict(policy)
    payload["updated_at"] = now_iso()
    return write_json_atomic(Path(path) if path else policy_path(), payload)


def ensure_project_ignore(project_root: str | Path) -> Path:
    """在项目视图目录放一个局部 .gitignore，避免报告误入版本库。"""
    directory = Path(project_root).expanduser().resolve() / ".agent-workflow"
    target = directory / ".gitignore"
    if not target.exists():
        write_text_atomic(target, f"{PROJECT_REPORT_NAME}\n")
    return target
