#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI 编程技能目录的一致性与可移植性门禁。

规范源在 ``xadmin-server/.agents/skills/``（随服务端仓库版本化）；
多仓工作区根 ``.agents/skills/`` 是由本脚本生成的只读镜像，供从工作区根启动的
各类 AI agent 自动发现。镜像写入只允许发生在带归属清单的目录内，不触碰其它文件。

用法::

    python scripts/check_ai_skills.py            # 校验规范源与工作区镜像
    python xadmin-server/scripts/check_ai_skills.py --sync   # 从规范源重建工作区镜像
    python scripts/check_ai_skills.py --root PATH  # 定向校验另一套目录（测试/演练）
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_REL = Path(".agents/skills")
MANIFEST_REL = Path(".agents/.xadmin-skills-manifest.json")
MANIFEST_SOURCE = "xadmin-server/.agents/skills"
MAX_DOC_LINES = 500
MAX_DESCRIPTION = 1024

#: 核心 skill 不可在无替代时静默删除；调整集合须同步 README、AGENTS 与守护脚本。
CORE_SKILLS = (
    "xadmin-backend-dev",
    "xadmin-code-review-startup",
    "xadmin-deploy",
    "xadmin-dev",
    "xadmin-frontend-dev",
    "xadmin-installer-release",
    "xadmin-npm-release",
    "xadmin-plugin-dev",
    "xadmin-pypi-release",
    "xadmin-release",
    "xadmin-troubleshoot",
)

#: 仓库/包/命令名也可出现在反引号里，不属于 skill 交叉引用。
NON_SKILL_XADMIN_NAMES = {
    "xadmin-celery-beat",
    "xadmin-celery-heavy",
    "xadmin-celery-worker",
    "xadmin-cli",
    "xadmin-client",
    "xadmin-common",
    "xadmin-db-backups",
    "xadmin-devtools",
    "xadmin-demo",
    "xadmin-demo-seed",
    "xadmin-chat",
    "xadmin-dataset",
    "xadmin-ai",
    "xadmin-approval",
    "xadmin-auth-extras",
    "xadmin-open-platform",
    "xadmin-integrations",
    "xadmin-docs",
    "xadmin-ext",
    "xadmin-installer",
    "xadmin-io",
    "xadmin-postgresql",
    "xadmin-redis",
    "xadmin-server",
    "xadmin-web",
}

FORBIDDEN_TOKENS = (".qoder", "qoder", "xadmin-dev-playbook")
USER_PATH_RE = re.compile(r"/(?:Users|home)/[A-Za-z0-9_.-]+")
SKILL_NAME_RE = re.compile(r"^xadmin-[a-z0-9-]+$")
BACKTICK_SKILL_RE = re.compile(r"`(xadmin-[a-z0-9-]+)`")
REFERENCE_RE = re.compile(r"references/[A-Za-z0-9._/-]+")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def _iter_files(root: Path) -> tuple[list[Path], list[Path]]:
    """返回普通文件与符号链接（不跟随链接）。"""
    files: list[Path] = []
    links: list[Path] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        parent = Path(current)
        for name in list(dirnames):
            candidate = parent / name
            if candidate.is_symlink():
                links.append(candidate)
                dirnames.remove(name)
        for name in filenames:
            candidate = parent / name
            if candidate.is_symlink():
                links.append(candidate)
            else:
                files.append(candidate)
    return sorted(files), sorted(links)


def _relative_files(root: Path) -> list[str]:
    files, links = _iter_files(root)
    if links:
        raise ValueError(f"技能目录不允许符号链接：{links[0].relative_to(root).as_posix()}")
    return [path.relative_to(root).as_posix() for path in files]


def _parse_frontmatter(text: str, label: str, errors: list[str]) -> tuple[dict[str, str], int]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        errors.append(f"{label}: 缺少 YAML frontmatter 起始行 ---")
        return {}, 0
    try:
        end = lines.index("---", 1)
    except ValueError:
        errors.append(f"{label}: YAML frontmatter 缺少结束行 ---")
        return {}, 0
    values: dict[str, str] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        if ":" not in line:
            errors.append(f"{label}: frontmatter 行不是 key: value 形态：{line[:60]}")
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key not in {"name", "description"}:
            errors.append(f"{label}: frontmatter 只允许 name / description，发现 {key!r}")
            continue
        if key in values:
            errors.append(f"{label}: frontmatter 重复键 {key}")
        values[key] = value.strip()
    return values, end + 1


def _check_skill_docs(
    skill_dir: Path,
    label: str,
    text: str,
    skill_names: set[str],
    errors: list[str],
    *,
    check_references: bool = True,
) -> None:
    for lineno, line in enumerate(text.splitlines(), start=1):
        lowered = line.casefold()
        for token in FORBIDDEN_TOKENS:
            if token in lowered:
                errors.append(f"{label}:{lineno}: 出现工具专属/已退役标识 {token!r}")
        if USER_PATH_RE.search(line):
            errors.append(f"{label}:{lineno}: 出现绝对用户目录路径，请改用工作区相对路径")
        for match in BACKTICK_SKILL_RE.finditer(line):
            name = match.group(1)
            if name not in NON_SKILL_XADMIN_NAMES and name not in skill_names:
                errors.append(f"{label}:{lineno}: 引用了不存在的 skill {name!r}")
        for match in LINK_RE.finditer(line):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0]
            if path_part and not (skill_dir / path_part).exists():
                errors.append(f"{label}:{lineno}: Markdown 相对链接不可达：{target}")
        if check_references:
            for match in REFERENCE_RE.finditer(line):
                rel = match.group(0).rstrip("。，、；：.,;:")
                if not (skill_dir / rel).is_file():
                    errors.append(f"{label}:{lineno}: 引用的随附文件不存在：{rel}")


def _check_skill_file(skill_dir: Path, skill_names: set[str], errors: list[str]) -> None:
    name = skill_dir.name
    label = f".agents/skills/{name}/SKILL.md"
    skill_file = skill_dir / "SKILL.md"
    if not skill_file.is_file():
        errors.append(f".agents/skills/{name}: 缺少 SKILL.md")
        return
    try:
        text = skill_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{label}: 无法读取 UTF-8 文本：{exc}")
        return
    if len(text.splitlines()) > MAX_DOC_LINES:
        errors.append(f"{label}: 行数 {len(text.splitlines())} 超过 {MAX_DOC_LINES}，请拆分 references")
    values, body_start = _parse_frontmatter(text, label, errors)
    fm_name = values.get("name", "")
    description = values.get("description", "")
    if fm_name != name:
        errors.append(f"{label}: name={fm_name!r} 与目录名 {name!r} 不一致")
    if not SKILL_NAME_RE.fullmatch(name):
        errors.append(f".agents/skills/{name}: 目录名不是 xadmin- 前缀的小写 kebab-case")
    if not description:
        errors.append(f"{label}: description 为空（须单行声明触发场景与边界）")
    else:
        if len(description) > MAX_DESCRIPTION:
            errors.append(f"{label}: description 长度 {len(description)} 超过 {MAX_DESCRIPTION}")
        if len(description) < 40:
            errors.append(f"{label}: description 过短，无法稳定触发 skill")
        if "Use " not in description:
            errors.append(f"{label}: description 缺少 Use when / Use for 触发语")
        if "边界" not in description and "不适用" not in description:
            errors.append(f"{label}: description 缺少适用边界")
    body = "\n".join(text.splitlines()[body_start:]).strip()
    if not body.startswith("# "):
        errors.append(f"{label}: 正文须以一级标题开头")
    _check_skill_docs(skill_dir, label, text, skill_names, errors)
    for extra in sorted(skill_dir.rglob("*")):
        if extra.is_dir() or extra.name == "SKILL.md" and extra.parent == skill_dir:
            continue
        if extra.suffix == ".md":
            try:
                extra_text = extra.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"{label}: {extra.name} 无法读取：{exc}")
                continue
            if len(extra_text.splitlines()) > MAX_DOC_LINES:
                errors.append(f"{extra.relative_to(skill_dir)}: 行数超过 {MAX_DOC_LINES}")
            extra_label = f".agents/skills/{name}/{extra.relative_to(skill_dir).as_posix()}"
            _check_skill_docs(skill_dir, extra_label, extra_text, skill_names, errors)


def check_canonical(repo_root: Path) -> tuple[list[str], int, int]:
    errors: list[str] = []
    skills_dir = repo_root / SKILLS_REL
    if not skills_dir.is_dir():
        return [f"规范 skill 目录不存在：{skills_dir}"], 0, 0
    files, links = _iter_files(skills_dir)
    for link in links:
        errors.append(f".agents/skills: 不允许符号链接：{link.relative_to(skills_dir).as_posix()}")
    for path in files:
        rel = path.relative_to(skills_dir)
        if path.name == ".DS_Store" or path.suffix in {".pyc", ".pyo"} or "__pycache__" in rel.parts:
            errors.append(f".agents/skills: 发现生成/系统垃圾文件 {rel.as_posix()}")
    skill_dirs = sorted(path for path in skills_dir.iterdir() if path.is_dir() and not path.is_symlink())
    skill_names = {path.name for path in skill_dirs}
    loose = sorted(path.name for path in skills_dir.iterdir() if path.is_file() and path.name != "README.md")
    if loose:
        errors.append(f".agents/skills: 顶层只允许 README.md 与 skill 目录，发现 {', '.join(loose)}")
    for name in CORE_SKILLS:
        if name not in skill_names:
            errors.append(f".agents/skills: 缺少核心 skill {name}")
    readme = skills_dir / "README.md"
    readme_text = ""
    if not readme.is_file():
        errors.append(".agents/skills: 缺少 README.md 技能目录")
    else:
        try:
            readme_text = readme.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f".agents/skills/README.md: 无法读取：{exc}")
        if len(readme_text.splitlines()) > MAX_DOC_LINES:
            errors.append(f".agents/skills/README.md: 行数超过 {MAX_DOC_LINES}")
        _check_skill_docs(
            skills_dir,
            ".agents/skills/README.md",
            readme_text,
            skill_names,
            errors,
            check_references=False,
        )
        for name in sorted(skill_names):
            if name not in readme_text:
                errors.append(f".agents/skills/README.md: 未登记 skill {name}")
    for skill_dir in skill_dirs:
        _check_skill_file(skill_dir, skill_names, errors)
    return errors, len(skill_dirs), len(files)


def workspace_root_for(repo_root: Path) -> Path:
    return repo_root.resolve().parent


def is_workspace_repo(repo_root: Path) -> bool:
    """父目录确实呈现 xadmin 工作区形态时才要求并校验根镜像。"""
    workspace = workspace_root_for(repo_root)
    if workspace == repo_root.resolve():
        return False
    if (workspace / "AGENTS.md").is_file():
        return True
    siblings = ("xadmin-client", "xadmin-installer", "xadmin-web", "xadmin-docs")
    return sum((workspace / name).is_dir() for name in siblings) >= 2


def _manifest_payload(files: list[str]) -> dict[str, object]:
    return {
        "generated_by": "xadmin-server/scripts/check_ai_skills.py --sync",
        "source": MANIFEST_SOURCE,
        "files": files,
    }


def _load_manifest(repo_root: Path, errors: list[str]) -> list[str] | None:
    workspace = workspace_root_for(repo_root)
    manifest = workspace / MANIFEST_REL
    if not manifest.is_file():
        errors.append(
            "工作区根 .agents/skills 缺少生成清单（可能不是本脚本生成）；"
            "请先确认归属并移到 _delete，再运行 python xadmin-server/scripts/check_ai_skills.py --sync"
        )
        return None
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"工作区 skill 镜像清单损坏：{exc}")
        return None
    if not isinstance(payload, dict) or payload.get("source") != MANIFEST_SOURCE:
        errors.append("工作区 skill 镜像清单的 source 与规范源不一致")
        return None
    files = payload.get("files")
    if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
        errors.append("工作区 skill 镜像清单 files 字段非法")
        return None
    for item in files:
        candidate = Path(item)
        if candidate.is_absolute() or ".." in candidate.parts:
            errors.append(f"工作区 skill 镜像清单含越界路径：{item}")
            return None
    if files != sorted(files) or len(files) != len(set(files)):
        errors.append("工作区 skill 镜像清单 files 须排序且无重复")
        return None
    return files


def sync_mirror(repo_root: Path) -> tuple[list[str], int]:
    """从规范源更新工作区根镜像，返回（错误，写入文件数）。"""
    errors: list[str] = []
    if not is_workspace_repo(repo_root):
        return ["当前不是多仓工作区布局（父目录缺 AGENTS.md 与兄弟仓），不生成根镜像"], 0
    canonical = repo_root.resolve() / SKILLS_REL
    if not canonical.is_dir():
        return [f"规范 skill 目录不存在：{canonical}"], 0
    try:
        canonical_files = _relative_files(canonical)
    except ValueError as exc:
        return [str(exc)], 0
    workspace = workspace_root_for(repo_root)
    target = workspace / SKILLS_REL
    marker = workspace / MANIFEST_REL
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        return [f"{target} 不是普通目录，拒绝覆盖"], 0
    old_files: list[str] = []
    if target.exists():
        loaded = _load_manifest(repo_root, errors)
        if loaded is None:
            return errors, 0
        old_files = loaded
        existing, links = _iter_files(target)
        if links:
            errors.append(f"工作区 skill 镜像含符号链接，拒绝改写：{links[0]}")
            return errors, 0
        existing_rel = {path.relative_to(target).as_posix() for path in existing}
        unexpected = sorted(existing_rel - set(old_files))
        if unexpected:
            errors.append(f"工作区 skill 镜像含清单外文件，拒绝覆盖：{unexpected[0]}")
            return errors, 0
    elif marker.exists():
        return ["存在孤立的 skill 镜像清单但缺少镜像目录，请确认后手工处理"], 0
    target.mkdir(parents=True, exist_ok=True)
    stale = sorted(set(old_files) - set(canonical_files))
    for rel in stale:
        path = target / rel
        if path.is_file() and not path.is_symlink():
            path.unlink()
            parent = path.parent
            while parent != target:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
    for rel in canonical_files:
        source = canonical / rel
        destination = target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        temp = destination.with_name(f".{destination.name}.sync-tmp")
        shutil.copy2(source, temp)
        temp.replace(destination)
    marker.write_text(
        json.dumps(_manifest_payload(canonical_files), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return [], len(canonical_files)


def check_mirror(repo_root: Path, canonical_files: list[str]) -> list[str]:
    errors: list[str] = []
    workspace = workspace_root_for(repo_root)
    target = workspace / SKILLS_REL
    if not target.is_dir():
        return ["工作区根 .agents/skills 尚未生成；运行 python xadmin-server/scripts/check_ai_skills.py --sync"]
    listed = _load_manifest(repo_root, errors)
    if listed is None:
        return errors
    if listed != canonical_files:
        errors.append("工作区 skill 镜像与规范源文件清单不一致（可能新增/删除文件未同步）")
    files, links = _iter_files(target)
    for link in links:
        errors.append(f"工作区 skill 镜像含符号链接：{link.relative_to(target).as_posix()}")
    existing_rel = {path.relative_to(target).as_posix() for path in files}
    canonical_set = set(canonical_files)
    for rel in sorted(existing_rel - canonical_set):
        errors.append(f"工作区 skill 镜像含规范源外文件：{rel}")
    for rel in canonical_files:
        mirrored = target / rel
        source = repo_root / SKILLS_REL / rel
        if not mirrored.is_file() or mirrored.is_symlink():
            errors.append(f"工作区 skill 镜像缺文件：{rel}")
            continue
        if source.is_file() and mirrored.read_bytes() != source.read_bytes():
            errors.append(f"工作区 skill 镜像内容漂移：{rel}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验/同步 xadmin AI 编程 skills 目录")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="xadmin-server 仓库根")
    parser.add_argument("--sync", action="store_true", help="从规范源重建工作区根 .agents/skills 镜像")
    args = parser.parse_args(argv)
    repo_root = args.root.resolve()
    if args.sync:
        sync_errors, written = sync_mirror(repo_root)
        if sync_errors:
            for error in sync_errors:
                print(f"[ai-skills] {error}", file=sys.stderr)
            return 1
        print(f"[ai-skills] 已同步 {written} 个文件到工作区根 .agents/skills")
    errors, skill_count, file_count = check_canonical(repo_root)
    mirror_checked = False
    if not errors and is_workspace_repo(repo_root):
        canonical_rel = _relative_files(repo_root / SKILLS_REL)
        errors.extend(check_mirror(repo_root, canonical_rel))
        mirror_checked = True
    if errors:
        print(f"[ai-skills] 发现 {len(errors)} 个问题：", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    mirror_note = "包含工作区根镜像" if mirror_checked else "单仓检出，跳过工作区根镜像检查"
    print(f"[ai-skills] ok: {skill_count} 个 skill / {file_count} 个文件（{mirror_note}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
