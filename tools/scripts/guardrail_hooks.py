#!/usr/bin/env python3
"""
风控护栏 Hook — 风险参数修改审批

工作流:
  1. 在编辑 RiskManager 或修改风险参数前, 由 Pi 调用此脚本
  2. 此脚本输出拟修改的内容, 并要求人工输入 "CONFIRM"
  3. 只有在收到确认后才允许继续

机制:
  - 通过 git diff 检测哪些文件被修改
  - 扫描修改中的风险参数名
  - 交互式要求确认

用法:
  python guardrail_hooks.py --check-diff       # 检查当前 git diff 是否有风控修改
  python guardrail_hooks.py --confirm-params    # 直接要求确认风险参数
"""

import os
import sys
import re
import subprocess
import json
import hashlib
from pathlib import Path
from typing import List, Optional

# ============================================================
# 风险参数黑名单 — 修改这些需要审批
# ============================================================

RISK_PARAM_PATTERNS = [
    # 仓位限制
    r"max_position_size",
    r"max_notional",
    r"max_leverage",
    r"min_position_size",

    # 风控阈值
    r"max_drawdown",
    r"max_daily_loss",
    r"max_slippage",
    r"max_spread",
    r"stop_loss_pct",
    r"take_profit_pct",

    # 资金管理
    r"risk_per_trade",
    r"capital_allocation",
    r"max_capital_usage",

    # 清算相关
    r"liquidation_buffer",
    r"margin_call_threshold",
    r"min_margin_ratio",

    # 频率限制
    r"max_orders_per_second",
    r"min_order_interval_ms",

    # Kill Switch
    r"kill_switch",
    r"circuit_breaker",
    r"emergency_shutdown",
]

RISK_FILE_PATTERNS = [
    r"risk_manager",
    r"risk_manager\.py",
    r"risk_manager\.rs",
    r"risk_manager\.go",
    r"risk/",
    r"configs/risk",
    r"configs/trading",
    r"risk_config",
]

# ============================================================
# 检测逻辑
# ============================================================

RISK_MODIFICATION_LOG = Path.home() / "trading-bot" / "data" / "risk_modifications.json"


def get_current_diff() -> str:
    """获取当前 git diff"""
    try:
        result = subprocess.run(
            ["git", "diff", "--cached"],
            capture_output=True, text=True, cwd=Path.home() / "trading-bot",
        )
        if result.returncode == 0 and result.stdout:
            return result.stdout

        # 如果没有 staged changes, 取 unstaged
        result = subprocess.run(
            ["git", "diff"],
            capture_output=True, text=True, cwd=Path.home() / "trading-bot",
        )
        return result.stdout
    except FileNotFoundError:
        # 不是 git repo
        return ""


def detect_risk_file_changes(diff: str) -> List[str]:
    """检测 diff 中涉及风控文件的修改"""
    affected_files = set()
    for line in diff.split("\n"):
        if line.startswith("---") or line.startswith("+++"):
            filepath = line[6:].strip()
            for pattern in RISK_FILE_PATTERNS:
                if re.search(pattern, filepath, re.IGNORECASE):
                    affected_files.add(filepath)
    return sorted(affected_files)


def detect_risk_param_changes(diff: str) -> List[dict]:
    """检测 diff 中涉及风险参数的修改"""
    changes = []
    current_file = ""
    for line in diff.split("\n"):
        if line.startswith("+++"):
            current_file = line[6:].strip()
        if line.startswith("+") and not line.startswith("+++"):
            for pattern in RISK_PARAM_PATTERNS:
                m = re.search(pattern, line, re.IGNORECASE)
                if m:
                    changes.append({
                        "file": current_file,
                        "param": m.group(),
                        "line": line[1:].strip(),
                    })
                    break
    return changes


def hash_change(change: dict) -> str:
    return hashlib.sha256(json.dumps(change, sort_keys=True).encode()).hexdigest()[:12]


def log_modification(changes: List[dict], approved: bool):
    """记录风控修改日志"""
    log_entry = {
        "timestamp": __import__("time").time(),
        "changes": changes,
        "approved": approved,
    }
    RISK_MODIFICATION_LOG.parent.mkdir(parents=True, exist_ok=True)

    history = []
    if RISK_MODIFICATION_LOG.exists():
        with open(RISK_MODIFICATION_LOG) as f:
            try:
                history = json.load(f)
            except json.JSONDecodeError:
                history = []

    history.append(log_entry)
    with open(RISK_MODIFICATION_LOG, "w") as f:
        json.dump(history, f, indent=2, default=str)


def request_confirmation(changes: List[dict]) -> bool:
    """要求人工确认风险参数修改"""

    print("\n" + "=" * 60)
    print("🚨 风控参数修改需要审批 🚨")
    print("=" * 60)
    print(f"\n检测到 {len(changes)} 处风险参数/文件的修改:\n")

    for i, change in enumerate(changes, 1):
        print(f"  [{i}] {change['param']}")
        print(f"      文件: {change['file']}")
        print(f"      内容: {change['line']}")
        print()

    print("=" * 60)
    print("⚠️  修改风控参数可能导致资金损失!")
    print("   请确认您知道自己在做什么。")
    print()
    print("   > 输入 CONFIRM 批准修改")
    print("   > 输入其他任何内容取消修改")
    print()

    try:
        # 尝试交互式输入
        response = input("确认: ").strip()
    except (EOFError, KeyboardInterrupt):
        response = ""

    if response == "CONFIRM":
        print("✅ 已确认 — 允许修改")
        return True
    else:
        print("❌ 已取消 — 修改被阻止")
        return False


# ============================================================
# CLI 入口
# ============================================================

def main():
    import argparse

    parser = argparse.ArgumentParser(description="风控修改审批工具")
    parser.add_argument("--check-diff", action="store_true", help="检查当前 diff 中是否有风控修改")
    parser.add_argument("--confirm-params", nargs="*", help="直接指定要确认的参数名")

    args = parser.parse_args()

    if args.check_diff:
        diff = get_current_diff()
        if not diff:
            print("ℹ️  没有检测到代码修改")
            return

        file_changes = detect_risk_file_changes(diff)
        param_changes = detect_risk_param_changes(diff)

        if not file_changes and not param_changes:
            print("✅ 当前修改不涉及风控模块，无需审批")
            return

        if file_changes:
            print(f"\n📁 涉及风控的文件 ({len(file_changes)}):")
            for f in file_changes:
                print(f"   - {f}")

        all_changes = []
        if param_changes:
            all_changes.extend(param_changes)

        if all_changes:
            approved = request_confirmation(all_changes)
            log_modification(all_changes, approved)
            if not approved:
                print("\n❌ 修改被拒绝。请撤销对风控参数的修改:")
                print("   git checkout -- <file>")
                sys.exit(1)
        else:
            approved = request_confirmation([{
                "file": f,
                "param": "文件级修改",
                "line": "涉及风控文件",
            } for f in file_changes])
            log_modification([{"file": f} for f in file_changes], approved)
            if not approved:
                sys.exit(1)

        print("✅ 审批通过")

    elif args.confirm_params is not None:
        params = args.confirm_params or ["全部风险参数"]
        changes = [{"file": "手动指定", "param": p, "line": ""} for p in params]
        approved = request_confirmation(changes)
        sys.exit(0 if approved else 1)

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
