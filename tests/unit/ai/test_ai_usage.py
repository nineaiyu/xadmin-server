# -*- coding: utf-8 -*-
"""AI 用量账本与配额单测：token 归一 + 记账 + 配额判定 + 并发信号量。

配额判定读账本当日汇总（60s 短缓存），这里用独立用户避免缓存串味；
并发信号量走缓存计数器，异常路径保证释放（with 上下文）。
"""

import pytest

from ai.models.ai import AiUsageRecord
from ai.services.assistant.ai_usage import (
    acquire_stream_slot,
    extract_tokens,
    invalidate_usage_cache,
    quota_error,
    quota_limits,
    record_usage,
    refresh_stream_slot,
    release_stream_slot,
    stream_slots_in_use,
    today_usage,
    usage_summary,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_usage():
    AiUsageRecord.objects.all().delete()
    yield
    AiUsageRecord.objects.all().delete()


class TestTokenExtraction:
    def test_openai_shape(self):
        assert extract_tokens({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}) == {
            "tokens_in": 10,
            "tokens_out": 5,
            "tokens_total": 15,
        }

    def test_alias_shape_and_missing_total(self):
        assert extract_tokens({"input_tokens": 3, "output_tokens": 4})["tokens_total"] == 7

    def test_empty_usage(self):
        assert extract_tokens(None) == {"tokens_in": 0, "tokens_out": 0, "tokens_total": 0}


class TestUsageLedger:
    def test_record_and_today_usage(self, superuser):
        record_usage(superuser, "docs", usage={"total_tokens": 30}, duration_ms=12)
        record_usage(superuser, "chat", usage={"total_tokens": 20}, ok=False, detail="boom")
        invalidate_usage_cache(superuser)
        summary = today_usage(superuser)
        assert summary == {"calls": 2, "tokens": 50}
        row = AiUsageRecord.objects.filter(ok=False).first()
        assert row.detail == "boom" and row.feature == "chat"

    def test_summary_groups(self, superuser):
        record_usage(superuser, "docs", usage={"prompt_tokens": 1, "completion_tokens": 1})
        record_usage(superuser, "nl", usage={"total_tokens": 5}, ok=False)
        data = usage_summary(days=7)
        assert data["total_calls"] == 2 and data["total_tokens"] == 7 and data["failed"] == 1
        assert {row["feature"] for row in data["by_feature"]} == {"docs", "nl"}
        assert data["top_users"][0]["username"] == superuser.username
        assert data["quota"] == quota_limits()

    def test_summary_by_track_double_track(self, superuser):
        """双轨对照：按轨道聚合成功率；无轨道记录（非草稿链路）不入表。"""
        record_usage(superuser, "action", track="native", usage={"total_tokens": 10})
        record_usage(superuser, "action", track="prompt", usage={"total_tokens": 20})
        record_usage(superuser, "action", track="prompt", ok=False, detail="boom")
        record_usage(superuser, "docs", usage={"total_tokens": 5})  # 无轨道
        tracks = {row["track"]: row for row in usage_summary(days=7)["by_track"]}
        assert set(tracks) == {"native", "prompt"}
        assert tracks["native"]["calls"] == 1 and tracks["native"]["success_rate"] == 100.0
        assert tracks["prompt"]["calls"] == 2 and tracks["prompt"]["failed"] == 1
        assert tracks["prompt"]["success_rate"] == 50.0


class TestUsageDimensions:
    """档案 / 模型维度与延迟统计（运行看板的数据源）。"""

    def test_by_profile_and_model_dimensions(self, superuser):
        record_usage(superuser, "docs", profile_name="prod", model="gpt-a", duration_ms=100, usage={"total_tokens": 10})
        record_usage(superuser, "docs", profile_name="prod", model="gpt-a", duration_ms=300, ok=False)
        record_usage(superuser, "nl", profile_name="local", model="qwen", duration_ms=50, usage={"total_tokens": 5})
        record_usage(superuser, "docs", duration_ms=10)  # 无档案 / 模型：不入维度表
        data = usage_summary(days=7)
        profiles = {row["profile_name"]: row for row in data["by_profile"]}
        assert set(profiles) == {"prod", "local"}
        assert profiles["prod"]["calls"] == 2 and profiles["prod"]["failed"] == 1
        assert profiles["prod"]["success_rate"] == 50.0
        assert profiles["prod"]["tokens"] == 10
        assert profiles["prod"]["avg_latency_ms"] == 200.0
        assert profiles["prod"]["p95_latency_ms"] is None  # 样本不足：不给分位数
        assert {row["model"] for row in data["by_model"]} == {"gpt-a", "qwen"}

    def test_overall_success_rate_and_latency(self, superuser):
        record_usage(superuser, "docs", duration_ms=100)
        record_usage(superuser, "docs", duration_ms=300, ok=False)
        data = usage_summary(days=7)
        assert data["success"] == 1 and data["failed"] == 1
        assert data["success_rate"] == 50.0
        assert data["avg_latency_ms"] == 200.0
        assert data["p95_latency_ms"] is None
        assert data["latency_samples"] == 2

    def test_p95_reported_with_enough_samples(self, superuser):
        """样本量足够时按最近秩给 P95（小样本给 None，避免把长尾读成正常）。"""
        from ai.services.assistant.ai_usage import P95_MIN_SAMPLES

        for index in range(P95_MIN_SAMPLES):
            record_usage(superuser, "docs", profile_name="p", model="m", duration_ms=(index + 1) * 10)
        row = usage_summary(days=7)["by_profile"][0]
        assert row["latency_samples"] == P95_MIN_SAMPLES
        # 最近秩：ceil(0.95 × 20) = 19 → 升序第 19 个（10..200 中为 190）
        assert row["p95_latency_ms"] == 190

    def test_empty_window_degrades_gracefully(self, superuser):
        data = usage_summary(days=7)
        assert data["total_calls"] == 0 and data["success_rate"] == 0.0
        assert data["avg_latency_ms"] is None and data["p95_latency_ms"] is None
        assert data["by_profile"] == [] and data["by_model"] == []


class TestQuota:
    def test_unlimited_by_default(self, superuser, settings):
        settings.AI_QUOTA_USER_DAILY_CALLS = 0
        settings.AI_QUOTA_USER_DAILY_TOKENS = 0
        for _ in range(5):
            record_usage(superuser, "docs")
        invalidate_usage_cache(superuser)
        assert quota_error(superuser, "docs") == ""

    def test_call_quota_blocks(self, superuser, settings, monkeypatch):
        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "AI_QUOTA_USER_DAILY_CALLS", property(lambda self: 2), raising=False)
        record_usage(superuser, "docs")
        record_usage(superuser, "docs")
        invalidate_usage_cache(superuser)
        detail = quota_error(superuser, "docs")
        assert detail and "2/2" in detail

    def test_token_quota_blocks(self, superuser, monkeypatch):
        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "AI_QUOTA_USER_DAILY_TOKENS", property(lambda self: 10), raising=False)
        record_usage(superuser, "nl", usage={"total_tokens": 12})
        invalidate_usage_cache(superuser)
        detail = quota_error(superuser, "nl")
        assert detail and "12/10" in detail

    def test_stream_slot_roundtrip(self, monkeypatch):
        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "AI_QUOTA_MAX_CONCURRENT_STREAMS", property(lambda self: 1), raising=False)
        assert acquire_stream_slot() is True
        assert acquire_stream_slot() is False  # 达到上限
        release_stream_slot()
        assert acquire_stream_slot() is True
        release_stream_slot()

    def test_stream_slot_unlimited(self, monkeypatch):
        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "AI_QUOTA_MAX_CONCURRENT_STREAMS", property(lambda self: 0), raising=False)
        assert acquire_stream_slot() is True
        assert acquire_stream_slot() is True

    def test_stream_slot_reads_setting_path(self, settings, monkeypatch):
        """AI 设置页（Setting → django settings）配置的并发上限必须生效。"""
        from common.core.config import SysConfig

        # 无 SystemConfig 行时不干预，读取回落到 django settings
        monkeypatch.setattr(
            type(SysConfig), "AI_QUOTA_MAX_CONCURRENT_STREAMS", property(lambda self: {}), raising=False
        )
        settings.AI_QUOTA_MAX_CONCURRENT_STREAMS = 1
        assert acquire_stream_slot() is True
        assert acquire_stream_slot() is False
        release_stream_slot()

    def test_default_concurrent_streams_is_nonzero(self):
        """默认并发流式上限非零：无上限时每条流独占线程，高并发会耗尽 HTTP 线程面。"""
        from server.conf import Config

        assert Config.defaults["AI_QUOTA_MAX_CONCURRENT_STREAMS"] > 0

    def test_slot_key_ttl_renewed_on_each_acquire(self, monkeypatch):
        """每次获取续期：长会话不让计数键中途过期（旧实现只在创建时设 TTL）。"""
        from django.core.cache import cache

        from ai.services.assistant.ai_usage import STREAM_SLOT_KEY, STREAM_SLOT_TTL

        calls = []
        original = cache.touch

        def _touch(key, timeout=None, version=None):
            calls.append((key, timeout))
            return original(key, timeout, version)

        monkeypatch.setattr(cache, "touch", _touch)
        assert acquire_stream_slot() is True
        assert calls and calls[-1] == (STREAM_SLOT_KEY, STREAM_SLOT_TTL)
        release_stream_slot()

    def test_rejected_acquire_rolls_back_counter(self, monkeypatch):
        """超限拒绝必须回退本次自增：否则计数越堆越高，恢复后长时间拒绝新请求。"""
        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "AI_QUOTA_MAX_CONCURRENT_STREAMS", property(lambda self: 2), raising=False)
        assert acquire_stream_slot() is True
        assert acquire_stream_slot() is True
        assert acquire_stream_slot() is False
        assert stream_slots_in_use() == 2  # 被拒的那次没有把计数推到 3
        release_stream_slot()
        assert stream_slots_in_use() == 1
        assert acquire_stream_slot() is True

    def test_expired_slot_recounted_by_heartbeat(self, monkeypatch):
        """长会话跨过 TTL 后计数键被清零：心跳把在途槽重新计回，避免上限被稀释。"""
        from django.core.cache import cache

        from ai.services.assistant.ai_usage import STREAM_SLOT_KEY
        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "AI_QUOTA_MAX_CONCURRENT_STREAMS", property(lambda self: 2), raising=False)
        assert acquire_stream_slot() is True
        cache.delete(STREAM_SLOT_KEY)  # 模拟 TTL 过期（在途流仍未结束）
        assert stream_slots_in_use() == 0
        refresh_stream_slot()
        assert stream_slots_in_use() == 1, "心跳必须把过期后的在途槽重新计入"
        release_stream_slot()
        assert stream_slots_in_use() == 0

    def test_stream_heartbeats_while_events_flow(self, monkeypatch):
        """流式事件推进时按时间窗续期（不是只在 acquire 时续一次）。"""
        from ai.services.assistant import ai_stream_slots
        from ai.services.assistant.ai_usage import tracked_chat_stream

        recorded = []
        monkeypatch.setattr(ai_stream_slots, "STREAM_SLOT_REFRESH_INTERVAL", 0)
        monkeypatch.setattr(ai_stream_slots, "refresh_stream_slot", lambda: recorded.append(True))

        class Client:
            model = "m"
            last_usage = None

            def chat_stream(self, messages, **overrides):
                for _ in range(3):
                    yield {"type": "content", "text": "x"}

        stream = tracked_chat_stream(None, "docs", Client(), [{"role": "user", "content": "hi"}])
        assert list(stream)
        assert len(recorded) == 3, "每个流式事件都应触发（节流窗口设为 0 时）续期"
        assert stream_slots_in_use() == 0


class TestTrackedWrappers:
    def test_prepare_ask_enforces_quota_at_service_layer(self, superuser, monkeypatch):
        """配额检查下沉到服务层：ask / ask_stream / prepare_ask 的新调用方不会漏检。"""
        from django.core.exceptions import ValidationError

        from ai.services.assistant import ai, ai_usage

        monkeypatch.setattr(ai_usage, "quota_error", lambda user, feature="": "quota hit")
        monkeypatch.setattr(ai, "is_enabled", lambda: True)
        with pytest.raises(ValidationError) as excinfo:
            ai.prepare_ask("问题", user=superuser)
        assert "quota hit" in str(excinfo.value)

    def test_tracked_chat_records_usage(self, superuser, monkeypatch):
        from ai.services.assistant.ai_usage import tracked_chat

        class Client:
            model = "m"
            last_usage = {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}

            def chat(self, messages, **overrides):
                return "ok"

        assert tracked_chat(superuser, "docs", [{"role": "user", "content": "hi"}], client=Client()) == "ok"
        row = AiUsageRecord.objects.get()
        assert (row.tokens_total, row.ok, row.model) == (5, True, "m")

    def test_tracked_chat_records_track(self, superuser):
        """双轨对照：包装器的 track 参数落账（prompt / native）。"""
        from ai.services.assistant.ai_usage import tracked_chat

        class Client:
            model = "m"
            last_usage = None

            def chat(self, messages, **overrides):
                return "ok"

        tracked_chat(superuser, "action", [], client=Client(), track="prompt")
        assert AiUsageRecord.objects.get().track == "prompt"

    def test_tracked_chat_records_failure(self, superuser):
        from ai.services.assistant.ai_usage import tracked_chat
        from integrations.sdk.ai.chat import AiSdkError

        class Client:
            model = "m"
            last_usage = None

            def chat(self, messages, **overrides):
                raise AiSdkError("boom")

        with pytest.raises(AiSdkError):
            tracked_chat(superuser, "docs", [], client=Client())
        row = AiUsageRecord.objects.get()
        assert row.ok is False and row.detail == "boom"

    def test_tracked_stream_releases_slot(self, superuser, monkeypatch):
        from ai.services.assistant.ai_usage import stream_slots_in_use, tracked_chat_stream
        from common.core.config import SysConfig

        monkeypatch.setattr(type(SysConfig), "AI_QUOTA_MAX_CONCURRENT_STREAMS", property(lambda self: 1), raising=False)

        class Client:
            model = "m"
            last_usage = {"total_tokens": 7}

            def chat_stream(self, messages, **overrides):
                yield {"type": "content", "text": "a"}
                yield {"type": "content", "text": "b"}

        events = list(tracked_chat_stream(superuser, "docs", Client(), []))
        assert [item["text"] for item in events] == ["a", "b"]
        assert stream_slots_in_use() == 0  # 生成器结束后释放
        assert AiUsageRecord.objects.get().tokens_total == 7

    def test_async_stream_interruption_records_usage(self, superuser, monkeypatch):
        """异步流被客户端关闭时也要记一次 interrupted（成本不能漏账）。"""
        import asyncio

        from ai.services.assistant import ai_usage
        from ai.services.assistant.ai_async import tracked_chat_stream_async

        recorded: list[dict[str, object]] = []
        monkeypatch.setattr(ai_usage, "record_usage", lambda *args, **kwargs: recorded.append(kwargs))
        monkeypatch.setattr(ai_usage, "invalidate_usage_cache", lambda user: None)
        monkeypatch.setattr(ai_usage, "acquire_stream_slot", lambda: True)
        monkeypatch.setattr(ai_usage, "release_stream_slot", lambda: None)

        class AsyncClient:
            model = "m"
            last_usage = None

            async def chat_stream(self, messages, **overrides):
                yield {"type": "content", "text": "a"}
                yield {"type": "content", "text": "b"}

        async def _consume() -> None:
            source = tracked_chat_stream_async(superuser, "docs", AsyncClient(), [])
            assert (await source.__anext__())["text"] == "a"
            await source.aclose()

        asyncio.run(_consume())
        assert len(recorded) == 1
        assert recorded[0]["ok"] is False and recorded[0]["detail"] == "interrupted"

    def test_sync_stream_interruption_records_partial_usage(self, superuser):
        """同步流被客户端关闭时同样记录已产生的 token（中断不等于免费）。"""
        from ai.services.assistant.ai_usage import tracked_chat_stream

        class Client:
            model = "m"
            last_usage = None

            def chat_stream(self, messages, **overrides):
                self.last_usage = {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}
                yield {"type": "content", "text": "a"}
                yield {"type": "content", "text": "b"}

        stream = tracked_chat_stream(superuser, "docs", Client(), [])
        assert next(stream)["text"] == "a"
        stream.close()

        row = AiUsageRecord.objects.get()
        assert (row.ok, row.detail, row.tokens_total) == (False, "interrupted", 3)


class TestProfileAttribution:
    """账本档案归因：结构化链路记 structured 激活档案，聊天链路记 chat 激活档案。"""

    @staticmethod
    def _activate_profiles() -> None:
        from ai.models.ai import AiProfile
        from ai.services.assistant.ai_config import PURPOSE_CHAT, PURPOSE_STRUCTURED, set_active_profile

        chat = AiProfile.objects.create(
            name="chat-profile", base_url="https://ai.example.com/v1", model="m-chat", purpose=PURPOSE_CHAT
        )
        structured = AiProfile.objects.create(
            name="structured-profile",
            base_url="https://ai.example.com/v1",
            model="m-structured",
            purpose=PURPOSE_STRUCTURED,
        )
        set_active_profile(chat, True)
        set_active_profile(structured, True)

    @staticmethod
    def _client() -> object:
        class Client:
            model = "m"
            last_usage = {"total_tokens": 3}

            def chat(self, messages, **overrides):
                return "ok"

        return Client()

    def test_structured_purpose_recorded(self, superuser):
        from ai.services.assistant.ai_config import PURPOSE_STRUCTURED
        from ai.services.assistant.ai_usage import tracked_chat

        self._activate_profiles()
        tracked_chat(
            superuser,
            "nl",
            [{"role": "user", "content": "hi"}],
            client=self._client(),
            profile_purpose=PURPOSE_STRUCTURED,
        )
        assert AiUsageRecord.objects.get().profile_name == "structured-profile"

    def test_default_purpose_records_chat_profile(self, superuser):
        from ai.services.assistant.ai_usage import tracked_chat

        self._activate_profiles()
        tracked_chat(superuser, "docs", [{"role": "user", "content": "hi"}], client=self._client())
        assert AiUsageRecord.objects.get().profile_name == "chat-profile"
