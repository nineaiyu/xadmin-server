from django.apps import AppConfig


class DatamaskConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "datamask"

    def ready(self) -> None:
        from . import signal_handler  # noqa: F401  脱敏规则缓存失效接收器注册
