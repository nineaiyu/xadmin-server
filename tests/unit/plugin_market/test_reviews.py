# -*- coding: utf-8 -*-
"""插件评价单测：评分 / 长度校验、每用户唯一覆盖、审核状态与汇总。"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser
from plugin_market.models import PluginMarketReview
from plugin_market.services import reviews as reviews_module
from plugin_market.services.errors import PluginMarketError
from plugin_market.services.reviews import (
    list_reviews,
    moderate_review,
    recent_published_reviews,
    review_summary,
    upsert_review,
)

from identity.models import UserInfo

pytestmark = pytest.mark.django_db


@pytest.fixture
def user(normal_user):
    return normal_user


@pytest.fixture
def other_user(db):
    return UserInfo.objects.create_user(username="lisi", password="Test@123456")


class TestUpsertReview:
    def test_upsert_creates_published_review(self, user):
        review = upsert_review("demo_plugin", user, rating=5, content="  很好用  ")
        assert review["package_id"] == "demo_plugin"
        assert review["rating"] == 5
        assert review["content"] == "很好用"
        assert review["status"] == "published"
        assert review["username"] == user.username
        assert PluginMarketReview.objects.filter(package_id="demo_plugin", user=user).count() == 1

    def test_upsert_same_user_updates_single_row(self, user):
        upsert_review("demo_plugin", user, rating=5, content="first")
        second = upsert_review("demo_plugin", user, rating=3, content="second")
        assert second["rating"] == 3
        assert second["content"] == "second"
        assert second["status"] == "published"
        assert PluginMarketReview.objects.filter(package_id="demo_plugin", user=user).count() == 1

    def test_empty_content_allowed(self, user):
        review = upsert_review("demo_plugin", user, rating=1, content="   ")
        assert review["content"] == ""

    @pytest.mark.parametrize("bad_rating", [0, 6, -1, 3.5, "high", None, True, False])
    def test_invalid_rating_rejected(self, user, bad_rating):
        with pytest.raises(PluginMarketError) as exc:
            upsert_review("demo_plugin", user, rating=bad_rating)
        assert exc.value.code == "XADM-PKG-446"

    def test_overlong_content_rejected(self, user):
        with pytest.raises(PluginMarketError) as exc:
            upsert_review("demo_plugin", user, rating=4, content="x" * 2001)
        assert exc.value.code == "XADM-PKG-446"

    def test_unauthenticated_or_missing_package_rejected(self, user):
        for actor in (None, AnonymousUser()):
            with pytest.raises(PluginMarketError) as exc:
                upsert_review("demo_plugin", actor, rating=4)
            assert exc.value.code == "XADM-PKG-446"
        with pytest.raises(PluginMarketError) as exc:
            upsert_review("", user, rating=4)
        assert exc.value.code == "XADM-PKG-446"

    def test_numeric_string_rating_accepted(self, user):
        review = upsert_review("demo_plugin", user, rating="4")
        assert review["rating"] == 4


class TestListAndModerate:
    def test_list_reviews_filters_status_package_and_paginates(self, user, other_user):
        upsert_review("demo_plugin", user, rating=5, content="a")
        upsert_review("demo_plugin", other_user, rating=2, content="b")
        upsert_review("other_plugin", other_user, rating=4, content="c")
        PluginMarketReview.objects.filter(package_id="other_plugin").update(status="hidden")

        all_rows = list_reviews()
        assert all_rows["total"] == 3
        published = list_reviews(status="published")
        assert published["total"] == 2
        hidden = list_reviews(status="hidden")
        assert hidden["total"] == 1
        assert hidden["items"][0]["package_id"] == "other_plugin"
        scoped = list_reviews(package_id="demo_plugin")
        assert scoped["total"] == 2
        paged = list_reviews(page=2, page_size=1)
        assert paged["page"] == 2
        assert paged["page_size"] == 1
        assert len(paged["items"]) == 1
        clamped = list_reviews(page=0, page_size=999)
        assert clamped["page"] == 1
        assert clamped["page_size"] == 100
        with pytest.raises(PluginMarketError) as exc:
            list_reviews(status="removed")
        assert exc.value.code == "XADM-PKG-446"

    def test_premoderate_creates_pending_and_moderation_publishes(self, user, monkeypatch):
        monkeypatch.setenv("XADMIN_PLUGIN_MARKET_REVIEW_PREMODERATE", "1")
        review = upsert_review("demo_plugin", user, rating=4, content="先审后发")
        assert review["status"] == "pending"
        assert review_summary("demo_plugin")["count"] == 0
        assert recent_published_reviews("demo_plugin") == []
        assert list_reviews(status="pending")["total"] == 1

        published = moderate_review(review["id"], "published", actor=user)
        assert published["status"] == "published"
        assert review_summary("demo_plugin")["count"] == 1
        assert [item["content"] for item in recent_published_reviews("demo_plugin")] == ["先审后发"]

    def test_premoderate_disabled_by_default(self, user, monkeypatch):
        monkeypatch.delenv("XADMIN_PLUGIN_MARKET_REVIEW_PREMODERATE", raising=False)
        review = upsert_review("demo_plugin", user, rating=4, content="默认发布")
        assert review["status"] == "published"

    def test_moderate_review_toggles_status_and_writes_audit(self, user, monkeypatch):
        review = upsert_review("demo_plugin", user, rating=5, content="ok")
        recorded: list[dict] = []

        def _fake_audit(action, package_id, *, state="", error="", detail=None, actor=None):
            recorded.append(
                {"action": action, "package_id": package_id, "state": state, "detail": detail, "actor": actor}
            )

        monkeypatch.setattr("devtools.services.plugin_runtime_admin.record_plugin_audit", _fake_audit)

        hidden = moderate_review(review["id"], "hidden", actor=user)
        assert hidden["status"] == "hidden"
        assert PluginMarketReview.objects.get(pk=review["id"]).status == "hidden"
        assert recorded[0]["action"] == "review_moderate"
        assert recorded[0]["state"] == "hidden"
        assert recorded[0]["detail"] == {"review_id": review["id"], "status": "hidden"}

        published = moderate_review(review["id"], "published", actor=user)
        assert published["status"] == "published"

        with pytest.raises(PluginMarketError) as exc:
            moderate_review(review["id"], "pending")
        assert exc.value.code == "XADM-PKG-446"
        with pytest.raises(PluginMarketError) as exc:
            moderate_review(999999, "hidden")
        assert exc.value.code == "XADM-PKG-446"
        with pytest.raises(PluginMarketError) as exc:
            moderate_review("not-int", "hidden")
        assert exc.value.code == "XADM-PKG-446"


class TestSummary:
    def test_summary_and_recent_only_include_published(self, user, other_user):
        upsert_review("demo_plugin", user, rating=5, content="good")
        upsert_review("demo_plugin", other_user, rating=3, content="meh")
        hidden = PluginMarketReview.objects.get(package_id="demo_plugin", user=other_user)
        hidden.status = "hidden"
        hidden.save(update_fields=["status", "updated_at"])

        summary = review_summary("demo_plugin")
        assert summary["average"] == 5.0
        assert summary["count"] == 1
        assert summary["summary"] == {"1": 0, "2": 0, "3": 0, "4": 0, "5": 1}
        recent = recent_published_reviews("demo_plugin")
        assert [item["username"] for item in recent] == [user.username]
        assert recent_published_reviews("") == []
        assert review_summary("unknown_plugin")["count"] == 0
        assert reviews_module.MAX_CONTENT_LENGTH == 2000
