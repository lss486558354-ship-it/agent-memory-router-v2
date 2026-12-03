"""`agent-capabilities` 命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .model import (
    CapabilityError,
    default_policy,
    diff_observed,
    effective_decision,
    has_changes,
    load_observed,
    load_policy,
    policy_for_observed,
    policy_path,
    project_report_path,
    state_paths,
    summarize,
    validate_policy,
    write_observed,
    write_policy,
)
from .probe import probe_all
from .report import write_reports


def _configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def _root(args: argparse.Namespace) -> Path:
    root = Path(args.project_path).expanduser().resolve()
    if not root.is_dir():
        raise CapabilityError(f"项目路径不是目录：{root}")
    return root


def _ensure_policy(observed: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    target = policy_path()
    if target.exists():
        return load_policy(), False
    policy = policy_for_observed(observed)
    write_policy(policy)
    return policy, True


def _emit_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _paths_payload(project_root: Path) -> dict[str, str]:
    paths = state_paths()
    return {
        "observed": str(paths["observed"]),
        "policy": str(paths["policy"]),
        "report": str(paths["report"]),
        "project_report": str(project_report_path(project_root)),
    }


def _reports_payload(written: dict[str, Path]) -> dict[str, str]:
    return {
        "global": str(written["global"]),
        "project": str(written["project"]),
    }


def _print_counts(summary: dict[str, Any]) -> None:
    print(f"  能力：{summary['total']} 项")
    print(f"  状态：{summary.get('statuses', {})}")
    print(f"  授权：{summary.get('decisions', {})}")
    print(f"  skill：{summary.get('skills', 0)} 个（会话加载状态 unknown）")


def cmd_init(args: argparse.Namespace) -> int:
    root = _root(args)
    paths = state_paths()
    existed = paths["observed"].exists()
    old: dict[str, Any] | None = None
    if existed and not args.force:
        observed = load_observed()
        mode = "reused"
    else:
        old = load_observed() if existed else None
        observed = probe_all(
            root,
            network=args.network or args.full,
            check_auth=args.check_auth or args.full,
        )
        write_observed(observed)
        mode = "refreshed" if existed else "created"
    policy, policy_created = _ensure_policy(observed)
    diff = diff_observed(old, observed) if old else None
    written = write_reports(observed, policy, root, diff)
    summary = summarize(observed, policy)
    payload = {
        "ok": True,
        "mode": mode,
        "policy_created": policy_created,
        "summary": summary,
        "diff": diff,
        "paths": _paths_payload(root),
        "reports": _reports_payload(written),
    }
    if args.json:
        _emit_json(payload)
        return 0
    print("能力清单已初始化" if mode == "created" else "能力清单未重新探测")
    print(f"  模式：{mode}")
    if policy_created:
        print("  已创建默认 policy（新能力默认 ask）")
    else:
        print("  已有 policy 保持不变")
    _print_counts(summary)
    print(f"  报告：{written['project']}")
    if diff and has_changes(diff):
        print(
            f"  变化：+{len(diff['added'])} "
            f"~{len(diff['changed'])} -{len(diff['removed'])}"
        )
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    root = _root(args)
    old = load_observed() if state_paths()["observed"].exists() else None
    observed = probe_all(
        root,
        network=args.network or args.full,
        check_auth=args.check_auth or args.full,
    )
    write_observed(observed)
    policy, policy_created = _ensure_policy(observed)
    diff = diff_observed(old, observed) if old else None
    written = write_reports(observed, policy, root, diff)
    summary = summarize(observed, policy)
    payload = {
        "ok": True,
        "mode": "refreshed",
        "policy_created": policy_created,
        "summary": summary,
        "diff": diff,
        "paths": _paths_payload(root),
        "reports": _reports_payload(written),
    }
    if args.json:
        _emit_json(payload)
        return 0
    print("能力清单已刷新")
    print(
        "  已创建默认 policy（新能力默认 ask）"
        if policy_created
        else "  policy 未修改"
    )
    _print_counts(summary)
    if diff and has_changes(diff):
        print(
            f"  变化：+{len(diff['added'])} "
            f"~{len(diff['changed'])} -{len(diff['removed'])}"
        )
    else:
        print("  没有发现变化")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    root = _root(args)
    if not state_paths()["observed"].exists():
        raise CapabilityError("尚未初始化；先运行 agent-capabilities init")
    old = load_observed()
    new = probe_all(
        root,
        network=args.network or args.full,
        check_auth=args.check_auth or args.full,
    )
    diff = diff_observed(old, new)
    changed = has_changes(diff)
    payload = {
        "ok": True,
        "changed": changed,
        "diff": diff,
        "counts": {
            "added": len(diff["added"]),
            "removed": len(diff["removed"]),
            "changed": len(diff["changed"]),
        },
    }
    if args.json:
        _emit_json(payload)
        return 2 if changed else 0
    print("发现能力变化" if changed else "没有发现能力变化")
    for item in diff["added"][:50]:
        cap = item.get("capability", {})
        print(f"  + {item.get('id')} [{cap.get('risk', 'unknown')}]")
    for item in diff["removed"][:50]:
        print(f"  - {item.get('id')}")
    for item in diff["changed"][:50]:
        print(f"  ~ {item.get('id')} {item.get('fields', {})}")
    if changed:
        print("提示：diff 不写文件，也不修改 policy；确认后运行 refresh。")
    return 2 if changed else 0


def _age_days(generated_at: Any) -> float | None:
    if not isinstance(generated_at, str):
        return None
    try:
        timestamp = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - timestamp).total_seconds() / 86400)


def cmd_status(args: argparse.Namespace) -> int:
    observed = load_observed()
    has_policy = policy_path().exists()
    policy = load_policy() if has_policy else default_policy()
    summary = summarize(observed, policy)
    age = _age_days(observed.get("generated_at"))
    stale = age is None or age > args.max_age
    payload = {
        "ok": True,
        "summary": summary,
        "policy_present": has_policy,
        "age_days": round(age, 2) if age is not None else None,
        "stale": stale,
        "max_age_days": args.max_age,
        "paths": _paths_payload(_root(args)),
    }
    if args.json:
        _emit_json(payload)
    else:
        print("能力清单状态")
        _print_counts(summary)
        print(f"  生成时间：{observed.get('generated_at')}")
        if age is None:
            print("  年龄：未知")
        else:
            print(f"  年龄：{age:.2f} 天（阈值 {args.max_age:g}）")
        print(f"  policy：{'存在' if has_policy else '缺失'}")
        if stale:
            print("  提示：清单已过期，运行 agent-capabilities refresh。")
    return 2 if args.strict and stale else 0


def cmd_explain(args: argparse.Namespace) -> int:
    observed = load_observed()
    has_policy = policy_path().exists()
    policy = load_policy() if has_policy else default_policy()
    capability = next(
        (
            cap
            for cap in observed.get("capabilities", [])
            if isinstance(cap, dict) and cap.get("id") == args.id
        ),
        None,
    )
    if capability is None:
        raise CapabilityError(f"找不到能力：{args.id}")
    decision = effective_decision(capability, policy)
    rule = policy.get("rules", {}).get(args.id)
    payload = {
        "ok": True,
        "capability": capability,
        "decision": decision,
        "rule": rule,
        "policy_present": has_policy,
    }
    if args.json:
        _emit_json(payload)
        return 0
    print(f"能力：{capability.get('id')}")
    print(f"  名称：{capability.get('display')}")
    print(f"  状态：{capability.get('status')}  风险：{capability.get('risk')}")
    if capability.get("version"):
        print(f"  版本：{capability.get('version')}")
    if capability.get("fingerprint"):
        print(f"  指纹：{capability.get('fingerprint')}")
    print(f"  授权：{decision}")
    if rule:
        print(f"  规则：{rule}")
    else:
        print("  规则：无；未 review 的新 id 按 ask，其余按风险默认值")
    print(f"  详情：{capability.get('details', {})}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    root = _root(args)
    observed = load_observed()
    has_policy = policy_path().exists()
    policy = load_policy() if has_policy else default_policy()
    written = write_reports(observed, policy, root)
    payload = {
        "ok": True,
        "reports": _reports_payload(written),
    }
    if args.json:
        _emit_json(payload)
    else:
        print(f"报告已写入：{written['global']}")
        print(f"项目视图：{written['project']}")
    return 0


def cmd_policy_validate(args: argparse.Namespace) -> int:
    target = policy_path()
    if not target.exists():
        raise CapabilityError("policy 不存在；先运行 agent-capabilities init")
    raw = target.read_text(encoding="utf-8")
    try:
        policy = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CapabilityError(f"policy JSON 格式错误：{exc}") from exc
    errors = validate_policy(policy)
    warnings: list[str] = []
    if errors:
        payload = {"ok": False, "errors": errors, "warnings": warnings}
        if args.json:
            _emit_json(payload)
        else:
            for error in errors:
                print(f"错误：{error}")
        return 1
    if state_paths()["observed"].exists():
        observed = load_observed()
        known = {
            str(cap.get("id"))
            for cap in observed.get("capabilities", [])
            if isinstance(cap, dict)
        }
        warnings = [
            f"规则指向当前未见到的能力：{rule_id}"
            for rule_id in sorted(policy.get("rules", {}))
            if rule_id not in known
        ]
    payload = {"ok": True, "errors": [], "warnings": warnings}
    if args.json:
        _emit_json(payload)
    else:
        print("policy 有效")
        for warning in warnings:
            print(f"警告：{warning}")
    return 1 if args.strict and warnings else 0


def _add_probe_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--network",
        action="store_true",
        help="显式执行一次网络可达性检查（HEAD 请求，不下载正文）",
    )
    parser.add_argument(
        "--check-auth",
        action="store_true",
        help="显式检查 gh 是否已认证（不记录账号和输出）",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="等价于同时开启 --network 和 --check-auth",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-capabilities",
        description="只读探查本机工具/skill 能力，并维护独立的 policy 白名单。",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project_path",
        default=".",
        help="项目根目录，用于读取项目级 skills/MCP 和写项目视图（默认当前目录）",
    )
    common.add_argument("--json", action="store_true", help="输出 JSON")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init", parents=[common], help="初始化或重新探测")
    init.add_argument("--force", action="store_true", help="已有清单时强制重新探测")
    _add_probe_args(init)
    init.set_defaults(func=cmd_init)

    refresh = subparsers.add_parser("refresh", parents=[common], help="重新探测并刷新清单")
    _add_probe_args(refresh)
    refresh.set_defaults(func=cmd_refresh)

    diff = subparsers.add_parser("diff", parents=[common], help="探测并与已保存清单比较")
    _add_probe_args(diff)
    diff.set_defaults(func=cmd_diff)

    status = subparsers.add_parser("status", parents=[common], help="查看清单状态和过期情况")
    status.add_argument(
        "--max-age",
        type=float,
        default=14.0,
        metavar="DAYS",
        help="超过多少天视为过期（默认 14）",
    )
    status.add_argument("--strict", action="store_true", help="过期时返回退出码 2")
    status.set_defaults(func=cmd_status)

    explain = subparsers.add_parser("explain", parents=[common], help="解释一个能力")
    explain.add_argument("id", help="能力 id，例如 skill.user.python-testing")
    explain.set_defaults(func=cmd_explain)

    report = subparsers.add_parser("report", parents=[common], help="根据现有清单重写报告")
    report.set_defaults(func=cmd_report)

    policy = subparsers.add_parser("policy", parents=[common], help="策略操作")
    policy_sub = policy.add_subparsers(dest="policy_command", required=True)
    validate = policy_sub.add_parser(
        "validate", parents=[common], help="校验 policy.json"
    )
    validate.add_argument("--strict", action="store_true", help="有警告时返回退出码 1")
    validate.set_defaults(func=cmd_policy_validate)
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except CapabilityError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
