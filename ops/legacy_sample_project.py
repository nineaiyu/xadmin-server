#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""旧结构样本工程的「临时工程」生成：按历史 tag 导出迁移、生成模型存根与导入垫片。

拆自 ``legacy_sample_db.py``（文件行数门禁）：本模块只做**离线工程装配**（git 读取 +
文件写入），不连接数据库；建库 / 灌数据 / 删库留在 ``legacy_sample_db.py``。
"""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LEGACY_APPS = ("system", "notifications", "settings", "captcha", "common")


_STUB_HEADER = '''"""旧结构样本工程的最小模型存根。

真实旧库的 content type / 权限行是按当时的模型建出来的；样本工程只有迁移，若不给存根，
``post_migrate`` 就没有模型可登记，样本会比真库「缺一半」——结构对齐后的内容类型重指与权限
一致性也就无从验证。这里按历史迁移里的模型名生成最小存根：**不参与建表**（结构只由迁移产生），
只让 app registry 与 content type / 权限的行数与真库同构。
"""

from django.contrib.auth.models import AbstractUser
from django.db import models
'''

_USER_STUB = '''

class UserInfo(AbstractUser):
    """`AUTH_USER_MODEL` 目标：``django.contrib.auth`` 启动即需要它。"""

    class Meta:
        app_label = "{app}"
        db_table = "{table}"
'''

#: 切分后 `identity.0001_initial` 直接 import 该管理器（迁移里作为 objects 管理器声明）
_USER_MANAGER_STUB = '''
from django.contrib.auth.models import UserManager


class SoftDeleteUserManager(UserManager):
    """只满足迁移反序列化的最小实现。"""
'''


def _model_stub(name: str, app: str, table: str) -> str:
    return f'''

class {name}(models.Model):
    class Meta:
        app_label = "{app}"
        db_table = "{table}"
'''


def _git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} 失败：{result.stderr.strip()}")
    return result.stdout


def tag_apps(tag: str) -> tuple[str, ...]:
    """样本工程要装载的 app 列表：切分前保持既有五 app 口径，切分后按 tag 树自动发现。

    切分前（无 identity）沿用 ``LEGACY_APPS``：既有 4.2.5 样本的结构与断言保持稳定；
    切分后（有 identity）按 ``discover_tag_apps`` 全量导出——identity / ai / dataset 等
    都是真实库结构的一部分，漏一个就会把「结构差异」误报成对齐缺口。
    """
    if str(REPO_ROOT) not in sys.path:  # 独立脚本自举：保证能导入仓库内的解析器
        sys.path.insert(0, str(REPO_ROOT))
    from ops.legacy import schema as legacy_schema

    discovered = legacy_schema.discover_tag_apps(tag)
    if "identity" not in discovered:
        return legacy_schema.LEGACY_APPS
    return tuple(discovered)


def auth_user_model(tag: str) -> tuple[str, str, str]:
    """从 tag 的 settings 里解析 ``AUTH_USER_MODEL``：返回 ``(app, model, db_table)``。

    解析失败时按切分前口径回退 ``system.UserInfo``（4.2.5 及更早）。
    """
    import re

    fallback = ("system", "UserInfo", "system_userinfo")
    try:
        source = _git("show", f"{tag}:server/settings/base.py")
    except SystemExit:
        return fallback
    match = re.search(r'^AUTH_USER_MODEL\s*=\s*["\']([\w.]+)["\']', source, re.MULTILINE)
    if not match:
        return fallback
    app, model = match.group(1).split(".", 1)
    return app, model, f"{app}_{model.lower()}"


def export_migrations(tag: str, workdir: Path) -> int:
    """把 tag 里样本 app 的迁移文件导出到临时工程（保持 `<app>/migrations/` 布局）。"""
    listing = _git("ls-tree", "-r", "--name-only", tag).split()
    apps = tag_apps(tag)
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from ops.legacy import schema as legacy_schema

    prefixes = legacy_schema.discover_tag_apps(tag) if apps != legacy_schema.LEGACY_APPS else {}
    prefixes = {app: prefixes.get(app, f"{app}/migrations/") for app in apps}
    count = 0
    for path in listing:
        if not path.endswith(".py"):
            continue
        app = next((name for name, prefix in prefixes.items() if path.startswith(prefix)), None)
        if app is None:
            continue
        target = workdir / "legacy" / app / "migrations" / Path(path).name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_git("show", f"{tag}:{path}"), encoding="utf-8")
        count += 1
    if not count:
        raise SystemExit(f"tag {tag} 下没有匹配 {apps} 的迁移文件")
    for app in apps:
        package = workdir / "legacy" / app
        if not package.is_dir():
            continue
        (package / "__init__.py").touch()
        migrations = package / "migrations"
        if migrations.is_dir():
            init = migrations / "__init__.py"
            if not init.exists():
                init.touch()
    (workdir / "legacy").joinpath("__init__.py").touch()
    write_stub_models(workdir, tag, apps)
    return count


def write_stub_models(workdir: Path, tag: str, apps: tuple[str, ...]) -> int:
    """按历史迁移里的模型名生成最小存根（只为让 content type / 权限与真库同构）。"""
    if str(REPO_ROOT) not in sys.path:  # 独立脚本自举：保证能导入仓库内的解析器
        sys.path.insert(0, str(REPO_ROOT))
    from ops.legacy import schema as legacy_schema

    models = legacy_schema.load_tag_models(tag, apps=apps)
    user_app, user_model, user_table = auth_user_model(tag)
    grouped: dict[str, list[tuple[str, str]]] = {}
    for table, meta in models.items():
        grouped.setdefault(meta["app"], []).append((meta["model"], table))
    for app, entries in grouped.items():
        source = [_STUB_HEADER]
        for name, table in sorted(entries):
            if app == user_app and name == user_model:
                continue
            source.append(_model_stub(name, app, table))
        if app == user_app:
            source.append(_USER_STUB.format(app=app, table=user_table))
        package = workdir / "legacy" / app
        package.mkdir(parents=True, exist_ok=True)
        (package / "models.py").write_text("\n".join(source), encoding="utf-8")
    _write_migration_import_shims(workdir, tag, apps)
    return len(models)


def _write_migration_import_shims(workdir: Path, tag: str, apps: tuple[str, ...]) -> None:
    """为迁移里「直接 import 业务代码」的语句生成最小存根 / 导出对应模块。

    切分后的迁移会 ``import identity.models.user`` 取管理器类（``SoftDeleteUserManager``），
    或在 ``RunPython`` 里 ``from system.search_indexes import TRGM_EXTENSION_SQL``。样本工程
    把 app 装在 ``legacy.<app>`` 下，这些绝对导入解析不到；这里在 workdir 顶层补齐：

    - ``<app>.models.<module>``：只含管理器、不含模型（顶层包不在 INSTALLED_APPS 里，
      含模型会触发「无 app_label」错误）；
    - 其余 ``<app>.<module>``：从 tag 原样导出该文件（要求模块自包含，如
      ``system/search_indexes.py`` 只依赖标准库）。
    """
    import re

    model_modules: set[tuple[str, str]] = set()
    plain_modules: set[tuple[str, str]] = set()
    for path in (workdir / "legacy").glob("*/migrations/*.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            # 迁移里的绝对导入可能跨 app（identity 迁移里 import system.search_indexes），
            # 因此按「导入的 app 名」归集，而不是按迁移所在 app
            match = re.match(r"^import (\w+)\.models\.(\w+)$", stripped)
            if match and match.group(1) in apps:
                model_modules.add((match.group(1), match.group(2)))
            match = re.match(r"^from (\w+)\.(\w+) import ", stripped)
            if match and match.group(1) in apps and match.group(2) != "models":
                plain_modules.add((match.group(1), match.group(2)))
    for app, module in sorted(model_modules):
        package = workdir / app
        models_dir = package / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").touch()
        (models_dir / "__init__.py").touch()
        target = models_dir / f"{module}.py"
        if not target.exists():
            target.write_text(_USER_MANAGER_STUB, encoding="utf-8")
    for app, module in sorted(plain_modules):
        package = workdir / app
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").touch()
        target = package / f"{module}.py"
        if target.exists():
            continue
        source = _git("show", f"{tag}:{app}/{module}.py")
        target.write_text(source, encoding="utf-8")
