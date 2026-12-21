from django.apps import AppConfig


class PluginMarketConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "plugin_market"
    verbose_name = "插件市场"

    def ready(self) -> None:
        # 插件源周期刷新任务经 register_as_period_task 装饰器注册到 django_celery_beat：
        # 必须显式 import 任务模块才会执行装饰器完成注册
        from . import tasks  # noqa: F401
