# -*- coding: utf-8 -*-
"""登录访问策略集成测试。

口径钉死：
- 按 priority 升序首个命中生效；accept 可豁免后续 reject（白名单窗口）；
- 时段（星期 + 起止，支持跨天）/ 网段（CIDR 与区间）匹配；
- reject 命中 → 登录被拒 + 登录日志记 policy_result；
- require_mfa 命中且用户有可用方式 → 返回 mfa_required；无可用方式降级放行（防自锁）；
- 并发会话限制：超限踢最久未活跃会话（会话级令牌失效）。
"""

from datetime import time

import pytest
from django.utils import timezone

from audit.models import UserLoginLog
from common.utils.verify_code import SendAndVerifyCodeUtil, TokenTempCache
from identity.models import DeptInfo, LoginAccessPolicy, UserRole, UserSession
from identity.utils.login_policy import evaluate_login_policy, match_ip, match_time, preview_login_policy

pytestmark = pytest.mark.django_db

BASIC_LOGIN_URL = "/api/identity/login/basic"
POLICY_URL = "/api/identity/login-policies"
PREVIEW_URL = "/api/identity/login-policies/preview"


def _send_login_code(api_client, target, query_key="username"):
    """构造验证码登录的验证码前置：缓存写码 + 生成 verify_token。

    query_key 决定登录分支：username 走「账号 + 密码」组合，email 走纯验证码。
    """
    code = "654321"
    SendAndVerifyCodeUtil(target, code=code, backend="email", dryrun=True).gen_and_send()
    verify_token = TokenTempCache.generate_cache_token(
        300,
        {"target": target, "form_type": query_key, "query_key": query_key, "extra": {}, "scene": "login"},
    )
    return verify_token, code


@pytest.fixture
def login_free(settings):
    settings.SECURITY_LOGIN_CAPTCHA_ENABLED = False
    settings.SECURITY_LOGIN_ENCRYPTED_ENABLED = False
    settings.SECURITY_LOGIN_TEMP_TOKEN_ENABLED = False


@pytest.fixture
def email_channel_on(settings):
    """email 通道开放:提交侧通道复核上线后,email 类型用例需显式打开。"""
    settings.SECURITY_LOGIN_BY_EMAIL_ENABLED = True
    settings.EMAIL_ENABLED = True


def _login(api_client):
    return api_client.post(BASIC_LOGIN_URL, {"username": "zhangsan", "password": "Test@123456"}, format="json")


class TestMatchHelpers:
    def test_match_time_weekday_and_window(self):
        policy = LoginAccessPolicy(name="work", weekdays=[1, 2, 3, 4, 5], start_time=time(9, 0), end_time=time(18, 0))
        # 2026-09-22 是周二
        assert match_time(policy, timezone.make_aware(timezone.datetime(2026, 9, 22, 10, 0))) is True
        assert match_time(policy, timezone.make_aware(timezone.datetime(2026, 9, 22, 20, 0))) is False
        # 周日
        assert match_time(policy, timezone.make_aware(timezone.datetime(2026, 9, 27, 10, 0))) is False

    def test_match_time_cross_day(self):
        policy = LoginAccessPolicy(name="night", start_time=time(22, 0), end_time=time(6, 0))
        assert match_time(policy, timezone.make_aware(timezone.datetime(2026, 9, 22, 23, 30))) is True
        assert match_time(policy, timezone.make_aware(timezone.datetime(2026, 9, 22, 5, 0))) is True
        assert match_time(policy, timezone.make_aware(timezone.datetime(2026, 9, 22, 12, 0))) is False

    def test_match_ip(self):
        policy = LoginAccessPolicy(name="intranet", ip_ranges="192.168.0.0/24\n10.1.1.1-10.1.1.20")
        assert match_ip(policy, "192.168.0.10") is True
        assert match_ip(policy, "10.1.1.5") is True
        assert match_ip(policy, "8.8.8.8") is False
        # 有网段限制但拿不到 IP → 不匹配（防绕过）
        assert match_ip(policy, "") is False


class TestEvaluatePolicy:
    def test_first_match_wins_and_accept_exempts_reject(self, normal_user):
        LoginAccessPolicy.objects.create(
            name="allow-all",
            priority=10,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.ACCEPT,
        )
        LoginAccessPolicy.objects.create(
            name="reject-all",
            priority=100,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REJECT,
        )
        result = evaluate_login_policy(normal_user, "127.0.0.1")
        assert result["action"] == "accept"
        assert result["policy"] == "allow-all"

    def test_role_target_match(self, normal_user, role):
        policy = LoginAccessPolicy.objects.create(
            name="role-reject",
            priority=10,
            target_type=LoginAccessPolicy.TargetType.ROLE,
            target_value=role.code,
            action=LoginAccessPolicy.Action.REJECT,
        )
        assert policy.pk
        result = evaluate_login_policy(normal_user, "127.0.0.1")
        assert result["action"] == "reject"

    def test_department_role_target_match(self, normal_user):
        """部门挂角色同样命中角色级登录策略。"""
        role = UserRole.objects.create(name="策略部门角色", code="login_policy_dept_role")
        dept = DeptInfo.objects.create(name="策略部门", code="login_policy_dept")
        dept.roles.add(role)
        normal_user.dept = dept
        normal_user.save(update_fields=["dept"])
        LoginAccessPolicy.objects.create(
            name="dept-role-reject",
            priority=10,
            target_type=LoginAccessPolicy.TargetType.ROLE,
            target_value=role.code,
            action=LoginAccessPolicy.Action.REJECT,
        )
        result = evaluate_login_policy(normal_user, "127.0.0.1")
        assert result["action"] == "reject"

    def test_no_policy_returns_none(self, normal_user):
        result = evaluate_login_policy(normal_user, "127.0.0.1")
        assert result["action"] is None
        assert result["result"] == ""

    def test_preview_reports_each_policy(self, normal_user):
        LoginAccessPolicy.objects.create(
            name="p1", priority=10, target_type=LoginAccessPolicy.TargetType.ALL, action=LoginAccessPolicy.Action.RECORD
        )
        LoginAccessPolicy.objects.create(
            name="p2",
            priority=20,
            target_type=LoginAccessPolicy.TargetType.USER,
            target_value="other",
            action=LoginAccessPolicy.Action.REJECT,
        )
        preview = preview_login_policy(normal_user, "127.0.0.1")
        assert preview["action"] == "record"
        assert preview["policy"] == "p1"
        assert [item["matched"] for item in preview["items"]] == [True, False]
        # 逐维度明细：p2 仅对象维度不匹配（时段/网段未配置即不限）
        p2 = preview["items"][1]
        assert p2["target_matched"] is False
        assert p2["time_matched"] is True
        assert p2["ip_matched"] is True

    def test_preview_lists_inactive_policy_but_never_decides(self, normal_user):
        """未启用策略在预演中列出（供评估启用后的影响）但不参与判定"""
        LoginAccessPolicy.objects.create(
            name="reject-all",
            priority=10,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REJECT,
            is_active=False,
        )
        preview = preview_login_policy(normal_user, "127.0.0.1")
        assert [item["name"] for item in preview["items"]] == ["reject-all"]
        item = preview["items"][0]
        assert item["is_active"] is False
        assert item["matched"] is True
        assert item["effective"] is False
        assert preview["action"] is None

    def test_preview_ip_dimension_detail(self, normal_user):
        LoginAccessPolicy.objects.create(
            name="intranet-only",
            priority=10,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REJECT,
            ip_ranges="192.168.0.0/24",
        )
        preview = preview_login_policy(normal_user, "8.8.8.8")
        item = preview["items"][0]
        assert item["matched"] is False
        assert item["ip_matched"] is False
        assert preview["action"] is None


class TestLoginBlockedByPolicy:
    def test_reject_policy_blocks_login(self, api_client, normal_user, login_free):
        LoginAccessPolicy.objects.create(
            name="仅工作时间可登录",
            priority=100,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REJECT,
        )
        resp = _login(api_client)
        assert resp.status_code == 200, resp.data
        assert resp.data["code"] == 1001
        assert "仅工作时间可登录" in str(resp.data["detail"])
        log = UserLoginLog.objects.filter(creator=normal_user).first()
        assert log is not None and log.policy_result.startswith("reject:")

    def test_reject_policy_blocks_verify_code_login(self, api_client, normal_user, login_free, email_channel_on):
        """验证码登录同样收口 reject_login：失败日志的 login_type 记真实来源。

        历史缺陷：策略拒绝分支漏传 login_type，验证码登录的失败日志被记成
        USERNAME；收口后短信/邮件来源由 reject_login 统一按 query_key 取。
        """
        LoginAccessPolicy.objects.create(
            name="禁止验证码登录",
            priority=100,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REJECT,
        )
        # email 分支：query_key=email → 日志 login_type 应为 EMAIL
        normal_user.email = "zhangsan@example.com"
        normal_user.save(update_fields=["email"])
        verify_token, verify_code = _send_login_code(api_client, "zhangsan@example.com", query_key="email")
        resp = api_client.post(
            "/api/identity/login/code",
            {"verify_token": verify_token, "verify_code": verify_code},
            format="json",
        )
        assert resp.status_code == 200, resp.data
        assert resp.data["code"] == 1001
        assert "禁止验证码登录" in str(resp.data["detail"])
        log = UserLoginLog.objects.filter(creator=normal_user, status=False).first()
        assert log is not None
        assert log.login_type == UserLoginLog.LoginTypeChoices.EMAIL
        assert log.policy_result.startswith("reject:")

    def test_record_policy_allows_login(self, api_client, normal_user, login_free):
        LoginAccessPolicy.objects.create(
            name="record-only",
            priority=100,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.RECORD,
        )
        resp = _login(api_client)
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["access"]
        log = UserLoginLog.objects.filter(creator=normal_user).first()
        assert log.policy_result == "record:record-only"

    def test_require_mfa_without_method_degrade(self, api_client, normal_user, login_free):
        """策略要求 MFA 但用户无可用方式 → 降级放行（避免策略把自己锁在门外）"""
        LoginAccessPolicy.objects.create(
            name="must-mfa",
            priority=100,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REQUIRE_MFA,
        )
        resp = _login(api_client)
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["access"]

    def test_require_mfa_with_otp_returns_mfa_required(self, api_client, normal_user, login_free):
        normal_user.otp_secret_key = "JBSWY3DPEHPK3PXP"
        normal_user.mfa_level = 1
        normal_user.save(update_fields=["otp_secret_key", "mfa_level"])
        LoginAccessPolicy.objects.create(
            name="must-mfa",
            priority=100,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REQUIRE_MFA,
        )
        resp = _login(api_client)
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["mfa_required"] is True
        assert resp.data["data"]["mfa_token"]


class TestPolicyApi:
    def test_crud_and_preview(self, auth_client, normal_user):
        resp = auth_client.post(
            POLICY_URL,
            {
                "name": "办公网段",
                "priority": 10,
                "target_type": "all",
                "action": "reject",
                "ip_ranges": "192.168.0.0/24",
            },
            format="json",
        )
        assert resp.data["code"] == 1000, resp.data
        pk = resp.data["data"]["pk"]
        resp = auth_client.post(PREVIEW_URL, {"username": normal_user.username, "ip": "192.168.0.8"}, format="json")
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["action"] == "reject"
        assert resp.data["data"]["items"][0]["effective"] is True
        # 时段只给一半 → 校验失败
        resp = auth_client.patch(f"{POLICY_URL}/{pk}", {"start_time": "09:00:00"}, format="json")
        assert resp.data["code"] != 1000

    def test_preview_unknown_user_rejected(self, auth_client):
        """样例用户查无此人必须报错：静默回退成当前操作者会让预演结果张冠李戴"""
        resp = auth_client.post(PREVIEW_URL, {"username": "ghost-user"}, format="json")
        assert resp.data["code"] != 1000
        assert "ghost-user" in str(resp.data["detail"])

    def test_preview_reports_mfa_usability(self, auth_client, normal_user):
        """预演附带给该用户是否有可用二次验证方式（require_mfa 降级放行的提示依据）"""
        resp = auth_client.post(PREVIEW_URL, {"username": normal_user.username}, format="json")
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["mfa_usable"] is False
        assert resp.data["data"]["username"] == normal_user.username

    def test_preview_sample_time_drives_result(self, auth_client, normal_user):
        """样例时间驱动判定：窗口外不命中、窗口内命中。

        回归：naive 样例时间（「YYYY-MM-DD HH:mm:ss」）曾在 localtime() 处抛
        ValueError，被误报成「时间格式无效」——端点级测试此前未覆盖 when 路径。
        """
        LoginAccessPolicy.objects.create(
            name="work-hours",
            priority=10,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REJECT,
            start_time=time(9, 0),
            end_time=time(18, 0),
        )
        # 窗口外（naive 墙上时间，按当前时区解释）→ 不命中
        resp = auth_client.post(
            PREVIEW_URL,
            {"username": normal_user.username, "when": "2026-10-04 21:11:42"},
            format="json",
        )
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["matched"] is False
        assert resp.data["data"]["items"][0]["time_matched"] is False
        # 窗口内 → 命中
        resp = auth_client.post(
            PREVIEW_URL,
            {"username": normal_user.username, "when": "2026-10-05 10:00:00"},
            format="json",
        )
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["matched"] is True
        assert resp.data["data"]["items"][0]["time_matched"] is True
        # 带时区的 ISO 输入同样接受：取「本地 10:00」对应的 UTC 时刻，
        # 断言与 TIME_ZONE 配置解耦
        import datetime as datetime_mod

        local_ten = timezone.make_aware(timezone.datetime(2026, 10, 5, 10, 0))
        utc_iso = local_ten.astimezone(datetime_mod.UTC).isoformat()
        resp = auth_client.post(
            PREVIEW_URL,
            {"username": normal_user.username, "when": utc_iso},
            format="json",
        )
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["matched"] is True

    def test_preview_invalid_time_still_rejected(self, auth_client):
        """真正无法解析的时间仍需报错，而不是静默按当前时间预演"""
        resp = auth_client.post(PREVIEW_URL, {"when": "not-a-time"}, format="json")
        assert resp.data["code"] != 1000


class TestIpRangesValidation:
    """ip_ranges 保存期校验：口径与运行时网段匹配（contains_ip）同语义。

    运行时把无法识别的条目退化为与登录 IP 的字符串比对（对真实登录 IP 永远
    不会命中，配置等于静默失效），保存期必须把这类条目挡下并回显条目原文。
    """

    LEGAL_NAME = "办公网段"

    def _create(self, auth_client, ip_ranges):
        return auth_client.post(
            POLICY_URL,
            {
                "name": self.LEGAL_NAME,
                "priority": 10,
                "target_type": "all",
                "action": "reject",
                "ip_ranges": ip_ranges,
            },
            format="json",
        )

    @pytest.mark.parametrize(
        "ip_ranges",
        [
            "192.168.10.1",  # 单个 IPv4
            "2001:db8:2de::e13",  # 单个 IPv6
            "2001:DB8:2DE::E13",  # IPv6 十六进制大小写：解析口径与运行时一致
            "192.168.1.0/24",  # IPv4 CIDR
            "0.0.0.0/0",
            "2001:db8:1a:1110::/64",  # IPv6 CIDR
            "10.1.1.1-10.1.1.20",  # IPv4 区间
            "2001:db8::1-2001:db8::ff",  # IPv6 区间
            "*",  # 运行时视为匹配全部
            "",  # 空 = 该维度不限制
            "  192.168.0.0/24  \n\n 10.1.1.1-10.1.1.20 \n",  # 行首尾空白与空行：运行时 strip 后可用，不得误拒
        ],
    )
    def test_legal_ip_ranges_saved(self, auth_client, ip_ranges):
        resp = self._create(auth_client, ip_ranges)
        assert resp.data["code"] == 1000, resp.data

    @pytest.mark.parametrize(
        "ip_ranges",
        [
            "not-an-ip",  # 乱串
            "example.com",  # 域名：运行时只做字符串比对，永不命中
            "192.168.1.*",  # 通配网段：运行时不支持
            "192.168.1.0/",  # 半截 CIDR
            "192.168.1.0/33",  # 前缀长度越界
            "192.168.1.1/24",  # 网络位含主机位：运行时按死条目忽略
            "10.0.0.1-10.0.0.5-10.0.0.9",  # 多段区间：运行时解析抛错、整条策略被跳过
            "10.0.0.20-10.0.0.1",  # 倒置区间
            "10.0.0.1-2001:db8::1",  # 跨协议族区间：运行时按整数比较会误匹配
            "10.0.0.1 - 10.0.0.20",  # 区间内带空格：运行时解析失败按死条目忽略
        ],
    )
    def test_illegal_ip_ranges_rejected_with_entry(self, auth_client, ip_ranges):
        resp = self._create(auth_client, ip_ranges)
        assert resp.data["code"] != 1000, resp.data
        # 报错需带条目原文，便于管理员定位是哪一行配置有问题
        assert ip_ranges in str(resp.data["detail"]), resp.data

    def test_illegal_entry_flagged_in_mixed_lines(self, auth_client):
        """多行混合时只报非法条目本身，合法行不被牵连"""
        resp = self._create(auth_client, "192.168.0.0/24\nbad-entry")
        assert resp.data["code"] != 1000, resp.data
        assert "bad-entry" in str(resp.data["detail"]), resp.data
        assert "192.168.0.0/24" not in str(resp.data["detail"]), resp.data

    def test_partial_update_also_validated(self, auth_client):
        resp = self._create(auth_client, "192.168.0.0/24")
        assert resp.data["code"] == 1000, resp.data
        pk = resp.data["data"]["pk"]
        resp = auth_client.patch(f"{POLICY_URL}/{pk}", {"ip_ranges": "garbage"}, format="json")
        assert resp.data["code"] != 1000, resp.data
        assert "garbage" in str(resp.data["detail"]), resp.data
        resp = auth_client.patch(f"{POLICY_URL}/{pk}", {"ip_ranges": "10.0.0.0/24"}, format="json")
        assert resp.data["code"] == 1000, resp.data

    def test_saved_policy_runtime_matching_unchanged(self, auth_client):
        """保存合法策略后，运行时命中/不命中行为与校验前一致（含带空格的历史写法）"""
        resp = self._create(
            auth_client,
            " 192.168.0.0/24 \n\n10.1.1.1-10.1.1.20\n2001:db8:1a:1110::/64\n2001:db8::1-2001:db8::ff",
        )
        assert resp.data["code"] == 1000, resp.data
        policy = LoginAccessPolicy.objects.get(pk=resp.data["data"]["pk"])
        assert match_ip(policy, "192.168.0.10") is True
        assert match_ip(policy, "10.1.1.15") is True
        assert match_ip(policy, "2001:db8:1a:1110::1") is True
        assert match_ip(policy, "2001:db8::50") is True
        assert match_ip(policy, "8.8.8.8") is False
        assert match_ip(policy, "2001:db8:1a:1111::1") is False
        # 端到端：预演按保存后的策略判定
        resp = auth_client.post(PREVIEW_URL, {"ip": "192.168.0.10"}, format="json")
        assert resp.data["data"]["matched"] is True, resp.data
        assert resp.data["data"]["action"] == "reject"
        resp = auth_client.post(PREVIEW_URL, {"ip": "8.8.8.8"}, format="json")
        assert resp.data["data"]["matched"] is False, resp.data


class TestBuiltinDefaultPolicies:
    """内置默认登录策略：新装即具备基础安全策略，且不得把任何人锁在门外。

    口径（loadjson/loginaccesspolicy.json）：
    - priority 取 500+，管理员自建策略（表单默认 100）先命中，内置项只兜底；
    - 夜间 require_mfa 在用户无可用 MFA 方式时降级放行（复用既有防自锁语义）；
    - 管理员角色策略为 record，只留痕不改行为。
    """

    @staticmethod
    def _load_seed():
        from django.core.management import call_command

        call_command("loaddata", "loadjson/loginaccesspolicy.json", verbosity=0)

    def test_builtin_policies_loaded(self, superuser, seed_creator_user):
        self._load_seed()
        policies = {p.name: p for p in LoginAccessPolicy.objects.all()}
        assert set(policies) == {"非工作时间登录需二次验证", "管理员账号登录留痕"}
        night = policies["非工作时间登录需二次验证"]
        assert night.action == LoginAccessPolicy.Action.REQUIRE_MFA
        assert night.start_time == time(22, 0) and night.end_time == time(6, 0)
        assert night.priority >= 500
        admin = policies["管理员账号登录留痕"]
        assert admin.action == LoginAccessPolicy.Action.RECORD
        assert admin.target_type == LoginAccessPolicy.TargetType.ROLE
        assert admin.target_value == "SystemAdmin"

    def test_builtin_priorities_do_not_shadow_admin_policies(self, superuser, normal_user, seed_creator_user):
        self._load_seed()
        LoginAccessPolicy.objects.create(
            name="管理员自建拒绝",
            priority=100,
            target_type=LoginAccessPolicy.TargetType.ALL,
            action=LoginAccessPolicy.Action.REJECT,
        )
        # 深夜登录：自建策略 priority 更小 → 先命中，内置夜间策略不得掩盖它
        when = timezone.make_aware(timezone.datetime(2026, 9, 22, 23, 30))
        result = evaluate_login_policy(normal_user, "8.8.8.8", when)
        assert result["policy"] == "管理员自建拒绝"
        assert result["action"] == "reject"

    def test_night_policy_requires_mfa_but_never_locks_out(
        self, api_client, normal_user, login_free, seed_creator_user
    ):
        self._load_seed()
        # 无可用 MFA 方式 → 降级放行（即使命中内置夜间策略也不得拒登）
        result = evaluate_login_policy(
            normal_user, "8.8.8.8", timezone.make_aware(timezone.datetime(2026, 9, 22, 23, 30))
        )
        assert result["policy"] == "非工作时间登录需二次验证"
        assert result["action"] == "require_mfa"
        resp = _login(api_client)
        assert resp.data["code"] == 1000, resp.data
        assert resp.data["data"]["access"]


class TestSessionLimit:
    def test_limit_kicks_oldest_session(self, normal_user, settings):
        from identity.utils.session import register_user_session

        settings.SECURITY_LOGIN_MAX_SESSIONS = 2
        sessions = [register_user_session(None, normal_user, UserLoginLog.LoginTypeChoices.USERNAME) for _ in range(3)]
        online = UserSession.objects.filter(creator=normal_user, status=UserSession.Status.ONLINE)
        assert online.count() == 2
        assert not online.filter(pk=sessions[0].pk).exists()
        # 被踢会话写会话级失效标记（token 立即失效）
        from common.cache.storage import SessionTokenRevokedCache

        assert SessionTokenRevokedCache(sessions[0].pk).get_storage_cache()

    def test_limit_zero_means_unlimited(self, normal_user, settings):
        from identity.utils.session import register_user_session

        settings.SECURITY_LOGIN_MAX_SESSIONS = 0
        for _ in range(3):
            register_user_session(None, normal_user, UserLoginLog.LoginTypeChoices.USERNAME)
        assert UserSession.objects.filter(creator=normal_user, status=UserSession.Status.ONLINE).count() == 3
