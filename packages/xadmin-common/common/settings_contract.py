"""内核 settings 契约清单（宿主对接面）。

框架内核（``common``）读取的每一个 Django settings 键都在契约面登记（条目表见
``common/settings_contract_entries.py``），**并且内核源码一律经本模块的读取助手访问**
（``kernel_setting`` / ``kernel_required_setting``）——契约面是内核读取 settings 的唯一
事实源，由 ``tests/unit/common/test_settings_contract.py`` 静态守护（未登记读取即红 /
登记腐化即红 / 访问器形态与缺省状态错配即红）。

宿主（xadmin-server 或二开项目）按本清单提供配置：

- **缺省列「必给」（``REQUIRED``）**：内核没有可靠的兜底语义，宿主必须提供；缺失时
  访问器抛 ``ImproperlyConfigured`` 并带上本清单登记的用途提示（fail-fast，不静默降级）。
- **缺省列为具体值**：宿主可省略；省略时内核按该值工作（**零配置可用**），显式配置即覆盖。

条目字段（``KernelSetting``；键名即清单字典的 key）::

    kind          期望类型（文档 / 评审用，不作为运行期校验）
    purpose       一句话用途
    default       解析后的缺省值（``REQUIRED`` = 宿主必给）
    consumers     读取该键的内核模块（相对 ``common`` 包路径，守护测试锁步）
    framework     True = Django 内置键（``django.conf.global_settings`` 恒有值）

读取约定（新增读取必须同步登记）::

    from common.settings_contract import kernel_required_setting, kernel_setting

    value = kernel_setting("MODULE_PRESET")          # 有缺省的键：缺失回落契约缺省值
    value = kernel_required_setting("SECRET_KEY")    # 必给键：缺失报 ImproperlyConfigured

**缺省值收敛策略**（评审口径，新增缺省须同时满足三条）：

1. **正确可用**：缺省值下内核行为正确——不允许出现「有默认值但默认值下静默产出错误
   结果」的键（例：三层权限的两个总开关没有安全缺省，故保持 ``REQUIRED``）；
2. **不静默削弱安全能力**：缺省值不得比「宿主什么都不配」关闭更多安全面——该场景宁可
   走 ``REQUIRED`` fail-fast（例：``PERMISSION_WHITE_URL`` 缺省空表是 fail-closed 的
   收紧方向，可给缺省；权限开关放松方向，不给缺省）；
3. **与宿主出厂口径一致**：缺省值对齐 xadmin-server 的出厂默认（``server/conf/defaults.py``
   / ``server/conf/settings_defaults.py``），避免同一能力两套口径。

**宿主最小对接面**：``REQUIRED`` 键中除去 Django 内置键（``framework=True``，常规工程
装配恒有值）后的部分，是本契约真正的必配清单，见
``docs/architecture/kernel-package.md`` §三「宿主最小对接面」（守护测试锁步）。

**模块拆分**：``KernelSetting`` / ``REQUIRED`` / ``KERNEL_SETTINGS`` 条目表等**声明数据**
移入 ``common/settings_contract_entries.py``（本模块再导出，公开 API 与导入路径不变）；
本模块保留读取实现（``render_default`` / ``required_kernel_settings`` /
``kernel_setting`` / ``kernel_required_setting``）。
"""

from __future__ import annotations

import copy
from typing import Any

from .settings_contract_entries import KERNEL_SETTINGS, REQUIRED, KernelSetting, _Required

__all__ = [
    "KERNEL_SETTINGS",
    "REQUIRED",
    "KernelSetting",
    "_Required",
    "kernel_required_setting",
    "kernel_setting",
    "render_default",
    "required_kernel_settings",
]

# 读取端「键不存在」探针：与 settings 里合法值（含 None）区分
_MISSING = object()


def render_default(entry: KernelSetting) -> str:
    """契约缺省值的文档渲染（文档表与守护测试同源，防两处口径漂移）。"""
    if entry.default is REQUIRED:
        return "必给"
    return repr(entry.default)


def required_kernel_settings() -> tuple[str, ...]:
    """必给键清单（宿主最小对接面；文档与守护同源）。"""
    return tuple(sorted(name for name, entry in KERNEL_SETTINGS.items() if entry.default is REQUIRED))


def django_settings_module() -> str:
    """返回当前生效的 Django 配置模块名（无法判定返回空串；仅暴露模块名，不暴露配置值）。"""
    try:
        from django.conf import settings
    except Exception:  # noqa: BLE001 Django 未安装 / 配置不可用时按未知处理
        return ""
    try:
        return str(getattr(settings, "SETTINGS_MODULE", "") or "").strip()
    except Exception:  # noqa: BLE001 配置未初始化时按未知处理
        return ""


def _entry(name: str) -> KernelSetting:
    entry = KERNEL_SETTINGS.get(name)
    if entry is None:
        raise KeyError(f"{name} 未登记在 common/settings_contract_entries.py（内核新增读取必须同步登记契约）")
    return entry


def kernel_setting(name: str) -> Any:
    """按契约读取内核 settings 键（缺失回落契约缺省值；``REQUIRED`` 键缺失即报错）。

    回落缺省值时返回**可变容器的副本**（dict / list / set），避免调用方把契约面登记的
    缺省对象当作可变状态原地改写；命中宿主配置时原样返回，保持「就地改写 settings 生效」
    的既有语义（如 auto_register_app_url 追加许可前缀）。
    """
    from django.conf import settings

    entry = _entry(name)
    if entry.default is REQUIRED:
        return kernel_required_setting(name)
    value = getattr(settings, name, _MISSING)
    if value is _MISSING:
        return copy.deepcopy(entry.default) if isinstance(entry.default, (dict, list, set)) else entry.default
    return value


def kernel_required_setting(name: str) -> Any:
    """按契约直读内核 settings 键（未登记或缺失均报 ImproperlyConfigured）。"""
    from django.conf import settings
    from django.core.exceptions import ImproperlyConfigured

    entry = _entry(name)
    try:
        return getattr(settings, name)
    except AttributeError as exc:
        raise ImproperlyConfigured(
            f"settings.{name} 缺失：内核 settings 契约标记为必给键（用途：{entry.purpose}）"
        ) from exc
