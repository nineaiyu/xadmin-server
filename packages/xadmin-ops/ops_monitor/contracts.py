#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ops_monitor 运维监控域对外契约门面（PEP 562 惰性再导出）。"""

from typing import TYPE_CHECKING, Any

__all__ = [
    "Monitor",  # noqa: F822
    "MonitorAlert",  # noqa: F822
    "MonitorSerializer",  # noqa: F822
    "alert_counts",  # noqa: F822
    "alert_export_columns",  # noqa: F822
    "collect_error_events",  # noqa: F822
    "collect_events",  # noqa: F822
    "collect_task_events",  # noqa: F822
    "iter_alert_export_rows",  # noqa: F822
]

_LAZY_EXPORTS = {
    "Monitor": "ops_monitor.models",
    "MonitorAlert": "ops_monitor.models",
    "MonitorSerializer": "ops_monitor.serializers",
    "alert_counts": "ops_monitor.services.monitor.events",
    "alert_export_columns": "ops_monitor.services.monitor.events",
    "collect_error_events": "ops_monitor.services.monitor.events",
    "collect_events": "ops_monitor.services.monitor.events",
    "collect_task_events": "ops_monitor.services.monitor.events",
    "iter_alert_export_rows": "ops_monitor.services.monitor.events",
}

if TYPE_CHECKING:
    from ops_monitor.models import Monitor as Monitor  # noqa: F401
    from ops_monitor.models import MonitorAlert as MonitorAlert  # noqa: F401
    from ops_monitor.serializers import MonitorSerializer as MonitorSerializer  # noqa: F401
    from ops_monitor.services.monitor.events import alert_counts as alert_counts  # noqa: F401
    from ops_monitor.services.monitor.events import alert_export_columns as alert_export_columns  # noqa: F401
    from ops_monitor.services.monitor.events import collect_error_events as collect_error_events  # noqa: F401
    from ops_monitor.services.monitor.events import collect_events as collect_events  # noqa: F401
    from ops_monitor.services.monitor.events import collect_task_events as collect_task_events  # noqa: F401
    from ops_monitor.services.monitor.events import iter_alert_export_rows as iter_alert_export_rows  # noqa: F401


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is not None:
        from importlib import import_module

        value = getattr(import_module(module_path), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
