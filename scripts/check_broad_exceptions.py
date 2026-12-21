#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""未声明宽泛异常门禁（``except Exception`` 只减不增）。

口径：

- 扫描面：框架内核 + 全部主干业务 app（含审批流 approval），排除 migrations/tests；
- 计数对象：``except Exception`` / ``except (..., Exception, ...)`` / 裸 ``except:``，
  且 ``except`` 行（多行元组取类型收尾行）没有 ``# noqa`` 或 ``# noqa: BLE001`` 声明；
- 已声明的降级边界（``# noqa: BLE001 <理由>``）不计入——它们是有意为之的容错点；
  仅带其他规则码的 ``# noqa: E501`` 不算声明（那是行宽豁免，不是容错理由）；
- 存量按文件登记基线（``scripts/broad-exceptions-baseline.json``），只允许减少；
- 未登记文件出现未声明宽泛异常、或既有文件计数增长即失败。

用法::

    python scripts/check_broad_exceptions.py            # 门禁（CI 用）
    python scripts/check_broad_exceptions.py --report   # 仅报告分布，恒不失败
    python scripts/check_broad_exceptions.py --update   # 重写基线（只允许持平或下降）

新增违例时退出码 1（CI 阻断）；``--update`` 试图抬高基线同样退出码 1。
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = Path(__file__).resolve().parent / "broad-exceptions-baseline.json"

# 与 check_function_length.py 同源扫描面，另含审批流 approval（主干业务 app）
SCAN_DIRS = sorted(
    {
        "packages/xadmin-common/common",
        "packages/xadmin-demo/demo",
        "packages/xadmin-devtools/devtools",
        "packages/xadmin-chat/message",
        "packages/xadmin-dataset/dataset",
        "packages/xadmin-ai/ai",
        "packages/xadmin-approval/approval",
        "packages/xadmin-open-platform/open_platform",
        "packages/xadmin-market/plugin_market",
        "packages/xadmin-ldap/ldap",
        "packages/xadmin-ops/ops_monitor",
        "packages/xadmin-datamask/datamask",
        "packages/xadmin-auth-extras/mfa",
        "packages/xadmin-auth-extras/captcha",
        "system",
        "notifications",
        "settings",
        "identity",
        "file",
        "audit",
        "task",
    }
) + [
    "ops",
    "server",
    "packages/xadmin-integrations/integrations",
    "packages/xadmin-demo-seed/demo_seed",
    "examples",
    "scripts",
]

EXCLUDED_SEGMENTS = {"migrations", "tests", "__pycache__", ".venv", "node_modules"}


def iter_python_files(root: Path) -> list[Path]:
    """按扫描面枚举 Python 源文件（排除迁移 / 测试 / 缓存目录）。"""
    files: list[Path] = []
    for dirname in SCAN_DIRS:
        base = root / dirname
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            if set(path.parts) & EXCLUDED_SEGMENTS:
                continue
            files.append(path)
    return files


def _is_broad_except(handler: ast.ExceptHandler) -> bool:
    """是否为宽泛异常处理器（裸 except / Exception / 含 Exception 的元组）。"""
    if handler.type is None:
        return True
    if isinstance(handler.type, ast.Name):
        return handler.type.id == "Exception"
    if isinstance(handler.type, ast.Tuple):
        return any(isinstance(item, ast.Name) and item.id == "Exception" for item in handler.type.elts)
    return False


#: 容错声明：裸 noqa / noqa: BLE001 / noqa: BLE001 <理由>
NOQA_RE = re.compile(r"#\s*noqa(?::\s*(?P<codes>[A-Za-z0-9,\s]+))?", re.IGNORECASE)
#: 宽泛异常的唯一认可声明码（flake8-blind-except）；其他码（如 E501）不算容错声明
DECLARED_CODE = "BLE001"


def _declared(source_lines: list[str], handler: ast.ExceptHandler) -> bool:
    """处理器是否带容错声明（约定写在 except 行尾；多行元组写在类型收尾行）。"""
    end_lineno = getattr(handler.type, "end_lineno", None) or handler.lineno
    for lineno in {handler.lineno, end_lineno}:
        if not 1 <= lineno <= len(source_lines):
            continue
        match = NOQA_RE.search(source_lines[lineno - 1])
        if match is None:
            continue
        codes = (match.group("codes") or "").upper()
        tokens = [token for token in re.split(r"[,\s]+", codes) if token]
        # 裸 noqa 视为显式声明；带代码时必须含 BLE001
        if not tokens or DECLARED_CODE in tokens:
            return True
    return False


def scan(root: Path | None = None) -> dict[str, int]:
    """返回 {相对路径: 未声明宽泛异常数}，仅保留计数 > 0 的文件。"""
    root = REPO_ROOT if root is None else root
    counts: dict[str, int] = {}
    for path in iter_python_files(root):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, SyntaxError):
            continue
        lines = source.splitlines()
        count = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and _is_broad_except(node) and not _declared(lines, node):
                count += 1
        if count:
            counts[path.relative_to(root).as_posix()] = count
    return counts


def load_baseline(path: Path = BASELINE_PATH) -> dict[str, int]:
    """读取基线文件；缺失时返回空基线（首次 --update 场景）。"""
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    files = payload.get("files") or {}
    return {str(key): int(value) for key, value in files.items()}


def find_violations(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    """基线增长 / 新增未声明文件 → 违例描述列表。"""
    violations: list[str] = []
    for rel, count in sorted(current.items()):
        allowed = baseline.get(rel, 0)
        if count > allowed:
            kind = "新增文件" if rel not in baseline else f"基线 {allowed}"
            violations.append(f"{rel}: 未声明宽泛异常 {count} 处（{kind}）")
    return violations


def build_baseline(current: dict[str, int], previous: dict[str, int] | None = None) -> dict[str, int]:
    """生成新基线；传入旧基线时只允许持平或下降（防顺手抬高）。

    ``previous`` 传 ``{}`` 与传 ``None`` 语义不同：前者表示「基线文件存在但为空」
    （存量已清零），任何未声明宽泛异常都算增长；后者才是首次建立基线的场景。
    """
    if previous is not None:
        raised = sorted(rel for rel, count in current.items() if count > previous.get(rel, 0))
        if raised:
            raise ValueError(f"基线只允许下降，以下文件计数增长：{', '.join(raised)}")
    return dict(sorted(current.items()))


def write_baseline(path: Path, files: dict[str, int]) -> None:
    payload = {"version": 1, "total": sum(files.values()), "files": dict(sorted(files.items()))}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="未声明宽泛异常门禁（只减不增）")
    parser.add_argument("--report", action="store_true", help="仅报告分布，不判定失败")
    parser.add_argument("--update", action="store_true", help="重写基线（只允许持平或下降）")
    args = parser.parse_args(argv)

    current = scan()
    total = sum(current.values())

    if args.report:
        print(f"宽泛异常分布：未声明 {total} 处 / {len(current)} 个文件")
        for rel, count in sorted(current.items(), key=lambda item: (-item[1], item[0])):
            print(f"  {count:>2}  {rel}")
        return 0

    if args.update:
        # 基线文件存在即按「只减不增」判定（空基线 = 存量已清零，任何新增都拒绝）；
        # 文件缺失才视为首次建立基线
        previous = load_baseline() if BASELINE_PATH.exists() else None
        try:
            updated = build_baseline(current, previous)
        except ValueError as exc:
            print(f"宽泛异常基线更新失败：{exc}")
            return 1
        write_baseline(BASELINE_PATH, updated)
        print(f"宽泛异常基线已更新：未声明 {sum(updated.values())} 处 / {len(updated)} 个文件")
        return 0

    baseline = load_baseline()
    allowed_total = sum(baseline.values())
    print(
        f"宽泛异常门禁：未声明 {total} 处 / {len(current)} 个文件（基线 {allowed_total} 处 / {len(baseline)} 个文件）"
    )
    violations = find_violations(current, baseline)
    if violations:
        print("\n以下文件的未声明宽泛异常超出基线：")
        for item in violations:
            print(f"  违规 {item}")
        print("处理：收窄为具体异常类型，或补 `# noqa: BLE001 <降级理由>` 后跑 --update。")
        return 1

    resolved = sorted(rel for rel in baseline if rel not in current)
    if resolved:
        print(f"提示：{len(resolved)} 个文件已清零，可跑 --update 收缩基线：{', '.join(resolved[:5])}")
    print("宽泛异常门禁通过（未声明面只减不增）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
