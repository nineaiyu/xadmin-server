#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""插件脚手架：命名归一与请求数据结构（模板渲染与落盘共用的最小依赖面）。

放在独立模块是为了让 :mod:`.rendering`（占位符上下文）与 :mod:`.scaffold`
（产物清单 / 落盘）都能引用同一份类型，而不产生循环导入。

命名口径（三处必须一致，统一由本模块派生）：

- **包名 / 插件 id / 分发名**：``my_plugin``（Django app label 与 ``xadmin.json`` 的
  ``id`` 同一形态 ``^[a-z][a-z0-9_]*$``，也是入口点条目名）；
- **组件名**：``MyPlugin``（前端 ``defineOptions({ name })``、菜单种子 ``name``、
  权限点后缀）；
- **前端目录**：``my-plugin``（``src/extensions/<dir>/``，也是默认输出目录名）。
"""

import re
from dataclasses import dataclass
from pathlib import Path

# 插件版本唯一事实源（manifest / pyproject / __init__ / 前端清单 / 测试断言统一由它渲染）
PLUGIN_VERSION = "0.1.0"
# 无法读取宿主版本时的回落区间（正常由 package_adopt.default_host_range() 按宿主版本推导）
DEFAULT_HOST = ">=6.0,<7"

#: ``package create --help`` 与各模板 README 首段共用的信任模型对照表
CREATE_TRUST_TABLE = """\
| 模板 | 信任模型 | 启用命令 | 是否需要重启 |
| --- | --- | --- | --- |
| 省略（默认）/ `backend` | 宿主源码 Django app（`backend` 另含 `plugin.py`） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `fullstack` | 宿主源码 Django app + runtime 插件（两者，二选一） | 路线 A：`package install`；路线 B：`package build` + `runtime install --enable` | 路线 A 需重启；路线 B 热加载 |
| `fullstack-runtime` | runtime 插件（`--with-demo-model` 时另含 Django app） | `package build` + `runtime install --enable`（带模型时再 `package install`） | 默认否；带模型需重启 |
| `adapter` | 宿主源码 Django app（`apps.py::ready()` 登记） | `python manage.py xadmin package install <插件目录>` | 需要重启 |
| `widget` | 前端扩展（bundled，随宿主前端构建；附最小清单包） | `cd xadmin-client && pnpm dev`（或 `pnpm build`） | 重新构建宿主前端 |

说明：清单 `permissions` / `sandbox` 只约束 runtime `plugin.py` 通道；宿主源码 Django app 以宿主 app 全权限运行。
"""

_NAME_SPLIT = re.compile(r"[-_\s]+")
_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


class ScaffoldError(RuntimeError):
    """脚手架输入或目标目录不合法（命令入口转成 ``CommandError``）。"""


@dataclass(frozen=True)
class PluginNames:
    """一次归一的插件命名（贯穿全部产物）。"""

    package: str
    component: str
    display_name: str
    config_class: str
    frontend_dir: str

    @property
    def dir_name(self) -> str:
        """默认输出目录名（``plugins/<dir_name>``，取前端目录的连字符形态）。"""

        return self.frontend_dir

    @property
    def locale_name(self) -> str:
        """前端页面词条名（``defineListPage`` 的 ``localeName``，如 ``myPlugin``）。"""

        return self.component[0].lower() + self.component[1:]

    @property
    def note_prefix(self) -> str:
        """示例 CRUD 的资源前缀（``api/<包名>/note``，路由 / 种子 / 前端同源）。"""

        return f"api/{self.package}/note"


@dataclass(frozen=True)
class ScaffoldRequest:
    """一次脚手架请求：命名 + 落盘位置 + 生成开关 + 模板。"""

    names: PluginNames
    package_root: Path
    frontend_root: Path | None = None
    host: str = DEFAULT_HOST
    with_frontend: bool = True
    with_demo_model: bool = False
    #: 骨架模板（fullstack / backend / adapter / widget）；空串 = 既有默认行为
    template: str = ""
    #: 显式声明受信 inprocess（默认 False → 第三方 runtime 模板生成 subprocess 安全默认）
    trusted_inprocess: bool = False


@dataclass(frozen=True)
class Artifact:
    """一个待落盘产物：绝对路径 + 文本内容。"""

    path: Path
    content: str


def parse_names(raw: str) -> PluginNames:
    """把 ``my-plugin`` / ``my_plugin`` 归一为同一组命名。

    单词以 ``-`` / ``_`` / 空白切分，逐词首字母大写得组件名；任一词非字母开头
    （或含非 ASCII 字符）即报错——包名必须能被 Django 当作 app label 装配。
    """

    words = [item for item in _NAME_SPLIT.split(raw.strip()) if item]
    if not words or any(not _WORD_RE.match(item) for item in words):
        raise ScaffoldError(f"插件名非法：{raw!r}（用字母开头的 my-plugin / my_plugin）")
    lowered = [item.lower() for item in words]
    component = "".join(item.capitalize() for item in lowered)
    return PluginNames(
        package="_".join(lowered),
        component=component,
        display_name=" ".join(item.capitalize() for item in lowered),
        config_class=f"{component}Config",
        frontend_dir="-".join(lowered),
    )
