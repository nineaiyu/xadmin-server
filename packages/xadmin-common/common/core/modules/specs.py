#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""功能模块注册表：模块声明、解析结果的数据结构与不依赖 I/O 的解析步骤。

``registry`` 负责读配置 / 加载清单 / 缓存，本模块只做纯计算：预设与显式增删 →
生效模块集合（含被摘包模块的恒停用与依赖级联），便于单测直接验证解析口径。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from common.core.package.assembly import ASSEMBLY_OPTIONAL
from common.core.package.models import PackageManifest

# 模块等级
CORE = "core"
STANDARD = "standard"
OPTIONAL = "optional"

# 发行预设：等级 → 预设包含关系（core ⊂ standard ⊂ full）
PRESETS = ("core", "standard", "full")
_PRESET_LEVELS = {
    "core": (CORE,),
    "standard": (CORE, STANDARD),
    "full": (CORE, STANDARD, OPTIONAL),
}
DEFAULT_PRESET = "full"

# 菜单行类型（与 system.models.menu.Menu.MenuChoices 一致；此处只按数值判定，
# 避免 common 层在导入期依赖 system 模型）
MENU_TYPE_DIRECTORY = 0
MENU_TYPE_MENU = 1
MENU_TYPE_PERMISSION = 2


@dataclass(frozen=True)
class ModuleSpec:
    """一个功能模块的声明。

    :param id: 模块标识（config.yml 中 MODULE_ENABLE/MODULE_DISABLE 使用的名字）
    :param label: 中文名（模块清单文档与后续「模块管理页」展示用）
    :param level: core / standard / optional，决定各预设下是否默认开启
    :param depends: 依赖的模块 id（被依赖模块被关闭而自身开启 → 启动期报错）
    :param menus: 本模块的菜单根 name（含其全部后代菜单与权限点）
    :param permissions: 菜单树覆盖不到的权限点 path 前缀（形如 ``api/system/global-search``）
    :param routes: 请求路径正则前缀，用于路由级 404 拦截
    :param ws_routes: WebSocket 路径正则前缀（含前导斜杠，匹配 ASGI ``scope["path"]``），
        用于 WS 通道准入拦截；未声明即不拦截（内核通道的自然形态）
    :param owner: 归属 app label（模块清单/文档展示用；手写可省略）
    """

    id: str
    label: str
    level: str = STANDARD
    depends: tuple[str, ...] = ()
    menus: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()
    ws_routes: tuple[str, ...] = ()
    note: str = ""
    owner: str = ""
    label_key: str = ""
    #: 业务域表名匹配 hint（模块影响面预览；缺省回退内核内置清单）
    impact_tables: tuple[str, ...] = ()

    @property
    def resolved_label_key(self) -> str:
        """词条键：显式 ``labelKey`` 或默认 ``modules.<id>.label``。"""

        return self.label_key or f"modules.{self.id}.label"


@dataclass(frozen=True)
class ModuleResolution:
    """一次模块解析的结果（预设 + 显式覆盖 + 依赖校验后）。"""

    preset: str
    enabled: frozenset[Any]
    disabled: frozenset[Any]
    overrides: tuple[Any, ...] = field(default=())
    #: 所属官方包被 ``PACKAGE_DISABLE`` 摘除而恒停用的模块（``disabled`` 的子集）
    package_disabled: frozenset[Any] = field(default=frozenset())
    #: 因依赖被摘包模块（直接或经其他模块间接）而级联停用的模块（``disabled`` 的子集）
    cascaded: frozenset[Any] = field(default=frozenset())

    @property
    def is_full(self) -> bool:
        """是否为「全部开启」：为真时所有裁剪动作走零开销旁路。"""

        return not self.disabled


def detached_manifests(on_disk: Iterable[PackageManifest], disabled: Collection[str]) -> tuple[PackageManifest, ...]:
    """被 ``PACKAGE_DISABLE`` 实际摘除的官方包清单：id 在名单内且 ``backend.assembly=optional``。

    非 optional 的包过不了 settings 导入期的名单校验；这里再筛一次是纵深防御——
    测试或宿主就地改写 settings 时，注册表不会把核心段 / 条件装配的包当成已摘除。
    """

    return tuple(
        package for package in on_disk if package.id in disabled and package.backend.assembly == ASSEMBLY_OPTIONAL
    )


def module_owner_packages(manifests: Iterable[PackageManifest]) -> dict[str, str]:
    """模块 id → 所属官方包 id（按清单 ``modules[].id`` 归属；第三方模块不在其中）。

    不取 ``ModuleSpec.owner``：手写声明可以省略 owner（如官方示例模块），清单归属则是确定的。
    """

    owners: dict[str, str] = {}
    for package in manifests:
        owners.update(dict.fromkeys((declaration.id for declaration in package.modules), package.id))
    return owners


def _cascade_blocked(
    index: Mapping[str, ModuleSpec],
    enabled: set[str],
    blocked: Collection[str],
) -> tuple[frozenset[str], tuple[str, str, str] | None]:
    """依赖闭包：非内核模块命中 ``blocked``（或已级联模块）即级联停用，迭代到不动点。

    返回 ``(级联停用集合, 内核命中)``；内核命中形如 ``(模块, 被依赖模块, 'package'|'cascade')``，
    指向直接依赖了被摘包模块（或级联停用模块）的内核模块；无命中为 ``None``。
    """

    cascaded: set[str] = set()
    core_hit: tuple[str, str, str] | None = None
    changed = True
    while changed:
        changed = False
        for module_id in sorted(enabled - cascaded):
            for dep in index[module_id].depends:
                if dep in blocked:
                    source = "package"
                elif dep in cascaded:
                    source = "cascade"
                else:
                    continue
                if index[module_id].level == CORE:
                    if core_hit is None:
                        core_hit = (module_id, dep, source)
                else:
                    cascaded.add(module_id)
                    changed = True
    return frozenset(cascaded), core_hit


def resolve_module_set(
    index: Mapping[str, ModuleSpec],
    preset: str,
    enable: Sequence[str],
    disable: Sequence[str],
    detached: Iterable[PackageManifest],
) -> ModuleResolution:
    """预设 + 显式增删 + 包级摘除 → 生效模块集合（纯函数；组合非法即 ``ImproperlyConfigured``）。

    1. ``enable`` / ``disable`` 只能写已声明模块，内核模块不可经 ``disable`` 关闭；
    2. 被摘包模块（``detached`` 各包清单声明的模块）恒停用：不得经 ``enable`` 显式启用，
       依赖它的非内核模块级联停用，内核模块依赖它则拒绝（``PACKAGE_DISABLE`` 不能摘该包）；
    3. 其余依赖未满足（普通 ``MODULE_DISABLE`` 关掉了被依赖模块）照旧报错，不做隐式连带禁用。
    """

    unknown = [mid for mid in (*enable, *disable) if mid not in index]
    if unknown:
        raise ImproperlyConfigured(
            f"MODULE_ENABLE/MODULE_DISABLE 中存在未知模块：{', '.join(unknown)}；可用模块：{', '.join(sorted(index))}"
        )

    allowed_levels = _PRESET_LEVELS[preset]
    enabled = {module_id for module_id, spec in index.items() if spec.level in allowed_levels}
    conflict = sorted(set(disable) & {module_id for module_id, spec in index.items() if spec.level == CORE})
    if conflict:
        raise ImproperlyConfigured(f"内核模块不可关闭：{', '.join(conflict)}")
    enabled.update(enable)
    enabled.difference_update(disable)

    package_disabled = frozenset(index) & {declaration.id for package in detached for declaration in package.modules}
    forced = sorted(set(enable) & package_disabled)
    if forced:
        raise ImproperlyConfigured(f"模块 {', '.join(forced)} 所属包已被 PACKAGE_DISABLE 摘除，不能显式启用")
    core_inside = sorted(module_id for module_id in package_disabled if index[module_id].level == CORE)
    if core_inside:
        raise ImproperlyConfigured(
            f"被摘除包声明了内核模块 {', '.join(core_inside)}；PACKAGE_DISABLE 不能摘除含内核模块的包"
        )
    enabled -= package_disabled
    cascaded, core_hit = _cascade_blocked(index, enabled, package_disabled)
    if core_hit is not None:
        module_id, dep, source = core_hit
        how = "已摘除包的模块" if source == "package" else "因摘包级联停用的模块"
        raise ImproperlyConfigured(f"内核模块 {module_id} 依赖{how} {dep}；PACKAGE_DISABLE 不能摘除该包")
    enabled -= cascaded

    missing = sorted(f"{mid}→{dep}" for mid in enabled for dep in index[mid].depends if dep not in enabled)
    if missing:
        raise ImproperlyConfigured("模块依赖未满足（请同时开启被依赖模块，或关闭依赖方）：" + "；".join(missing))

    return ModuleResolution(
        preset=preset,
        enabled=frozenset(enabled),
        disabled=frozenset(index) - frozenset(enabled),
        overrides=tuple(f"{mid}={'+' if mid in enable else '-'}" for mid in (*enable, *disable)),
        package_disabled=package_disabled,
        cascaded=cascaded,
    )
