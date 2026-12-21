"""运维监控服务层（指标采集 / 健康评分 / 历史趋势 / 导出）。

事件查询（alert_counts / collect_error_events / collect_task_events）在本包
``ops_monitor.services.monitor.events``，经 ``ops_monitor.contracts`` 对外共享。
"""
