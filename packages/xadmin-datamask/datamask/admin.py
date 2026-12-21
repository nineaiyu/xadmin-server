#!/usr/bin/env python
# -*- coding:utf-8 -*-
"""datamask Django admin 注册（仅 ENABLE_DJANGO_ADMIN 时生效）。"""

from django.contrib import admin

from datamask.models import DataMaskRule

admin.site.register(DataMaskRule)
