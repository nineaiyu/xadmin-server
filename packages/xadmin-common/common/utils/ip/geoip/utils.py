# -*- coding: utf-8 -*-
#
import ipaddress
import os
from typing import Any

import geoip2.database
from django.utils.translation import gettext_lazy as _
from geoip2.errors import GeoIP2Error

from common.settings_contract import kernel_required_setting

__all__ = ["get_ip_city_by_geoip"]
reader = None


def init_ip_reader() -> None:
    global reader
    if reader:
        return

    path = os.path.join(kernel_required_setting("DATA_DIR"), "system", "GeoLite2-City.mmdb")
    if not os.path.exists(path):
        path = os.path.join(os.path.dirname(__file__), "GeoLite2-City.mmdb")
    if not os.path.exists(path):
        raise FileNotFoundError("IP Database not found, please run `python manage.py download_ip_db`")

    reader = geoip2.database.Reader(path)


def get_ip_city_by_geoip(ip: Any) -> Any:
    try:
        init_ip_reader()
    except Exception:  # noqa: BLE001 IP 库初始化失败按未知降级
        # IP 库初始化失败：返回「未知」文案（归属信息为增强项，不阻断链路）
        return _("Unknown")

    try:
        is_private = ipaddress.ip_address(ip.strip()).is_private
        if is_private:
            return _("LAN")
    except ValueError:
        return _("Invalid ip")

    if reader is None:  # 初始化失败时保持原有「查不到返回 Unknown」语义
        return _("Unknown")
    try:
        response = reader.city(ip)
    except GeoIP2Error:
        return _("Unknown")

    city_names = response.city.names or {}
    lang = kernel_required_setting("LANGUAGE_CODE")[:2]
    if lang == "zh":
        lang = "zh-CN"
    city = city_names.get(lang, _("Unknown"))
    return city
