#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LDAP/AD 目录同步官方包。

连接与搜索封装（``client``）、bind 认证 backend（``auth``）、目录同步服务
（``sync`` / ``sync_dir``）、周期任务（``tasks``）与设置页接口（``views``）。
配置经 settings app 的 Setting 体系（category=ldap）热更新到 django.conf.settings，
默认值登记在 server/conf.py；模型 ``LdapUserBinding`` 归本包（``ldap_ldapuserbinding``）。
"""
