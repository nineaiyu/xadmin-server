#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架：模板上下文与文本渲染工具。

与 :mod:`.scaffold` 的分工：本模块只做「请求 → 占位符字典」与「模板 → 文本」，
不知道产物清单与落盘顺序（文件行数门禁拆分，与 ``_generate_crud`` 的渲染分域同源）。

模板占位符用 ``string.Template`` 的 ``$name`` / ``${name}``：产物含大量 ``{}``
（Python）与 ``{{ }}``（Vue），``str.format`` 会被误解析；占位符后紧跟标识符字符时
必须写 ``${name}`` 形态（如 ``use${component}``）。
"""

import json
from pathlib import Path
from string import Template
from typing import Any

from . import request as request_module
from .request import CREATE_TRUST_TABLE, ScaffoldRequest

# README 里「验证」段的本地服务端口（与宿主 dev 栈 nginx 一致）
DEV_SERVER_PORT = 8896


def template_context(request: ScaffoldRequest) -> dict[str, str]:
    """模板占位符：命名归一结果 + 宿主版本区间 + 唯一插件版本（全部产物共用一份）。"""

    names = request.names
    return {
        "package": names.package,
        "component": names.component,
        "display_name": names.display_name,
        "config_class": names.config_class,
        "frontend_dir": names.frontend_dir,
        "locale_name": names.locale_name,
        "module_id": names.package,
        "note_prefix": names.note_prefix,
        "host": request.host,
        "template": request.template,
        "plugin_version": request_module.PLUGIN_VERSION,
        "trust_table": CREATE_TRUST_TABLE,
    }


def with_imports(ctx: dict[str, str], third_party: list[str], first_party: list[str]) -> dict[str, str]:
    """补 ``$imports``：第三方 / 第一方分组、组内按模块名排序（isort 口径）。"""

    groups = ["\n".join(sorted(group)) for group in (third_party, first_party) if group]
    return {**ctx, "imports": "\n\n".join(groups)}


def render(template: str, ctx: dict[str, str]) -> str:
    """填充模板并保证文件以单个换行收尾。"""

    return Template(template).substitute(ctx).rstrip("\n") + "\n"


def dump_json(payload: Any) -> str:
    """种子 / 清单 JSON：保序、中文不转义、缩进 2（与仓库既有种子同口径）。"""

    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def readme_context(request: ScaffoldRequest, page_dir: Path | None) -> dict[str, str]:
    """README 上下文：安装步骤随生成开关变化（无模型 / 无前端页时给等价指引）。"""

    names = request.names
    ctx = template_context(request)
    ctx["migrate_step"] = (
        f"# 迁移已包含在 xadmin package install 中；单独执行：python manage.py migrate {names.package}"
        if request.with_demo_model
        else f"# 当前无示例模型：加模型后先 python manage.py makemigrations {names.package}，"
        f"再 python manage.py migrate {names.package}"
    )
    verify = [
        "```bash",
        "python manage.py xadmin package validate <插件目录> --deep --json",
        "python manage.py xadmin dev <插件目录> --once --json",
        f"python manage.py xadmin module list | grep {names.package}",
    ]
    if request.with_demo_model:
        verify.append(
            f"# 接口需已登录会话（Cookie 或 Authorization: Bearer <token>），未登录返回 401："
            f"curl -i -H 'Authorization: Bearer <token>' http://127.0.0.1:{DEV_SERVER_PORT}/{names.note_prefix}"
        )
    else:
        verify.append("# 当前没有示例接口：加模型与视图后在此验证")
    verify.append("```")
    ctx["verify_block"] = "\n".join(verify)
    ctx["frontend_block"] = _frontend_block(request, page_dir)
    return ctx


def _frontend_block(request: ScaffoldRequest, page_dir: Path | None) -> str:
    names = request.names
    if page_dir is None:
        return (
            "本次以 `--no-frontend` 生成，没有前端页面。需要时在 "
            f"`frontend/` 下新增页面源码，安装后位于 `xadmin-client/src/extensions/{names.frontend_dir}/`；"
            f'`defineOptions({{ name: "{names.component}" }})` 与菜单种子的 `component` 后缀保持一致。'
        )
    return "\n".join(
        [
            f"前端源码随插件包在 `{page_dir.as_posix()}/`，执行 `xadmin plugin install <插件目录> "
            f"--server-dir . --client-dir ../xadmin-client` 后复制到 `xadmin-client/src/extensions/{names.frontend_dir}/`",
            "（宿主 `pnpm dev` 即生效）：",
            "",
            f'- `index.vue` 的 `defineOptions({{ name: "{names.component}" }})` 是路由匹配键，也是权限点',
            f'  `<动作>:<组件名>` 的后缀；菜单种子 `component="extensions/{names.frontend_dir}/index"` 与它对齐，',
            "  改名即断路由（`pnpm check:menu-components` 守护）。",
            "- 列表列 / 搜索项 / 表单字段全部来自后端 `search-columns` / `search-fields` 元数据，",
            "  页面不写列定义；要自定义时参照 `src/views/demo/book/utils/hook.tsx` 逐项加回。",
            "- 页面文案词条按需登记 `locales/{zh-CN,en}.yaml`（zh/en 对称，`pnpm check:i18n` 守护）。",
        ]
    )
