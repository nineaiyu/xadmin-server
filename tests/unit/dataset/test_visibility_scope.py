# -*- coding: utf-8 -*-
"""数据集 / 仪表盘可见域判定单源（``dataset.models.visibility.visible_queryset``）。

两档可见性：``personal`` 仅创建者、``shared`` 全员；超管直通。数据集列表、仪表盘
列表与大屏引用校验都复用本函数，本文件守护这一口径：

- 本人 personal 可见、他人 personal 不可见；
- shared 对任意登录用户可见；
- 无请求上下文（``user_obj=None``）只给 shared，不能靠 ``creator=None`` 命中
  「无创建者」的历史行（旧写法 ``Q(creator=None)`` 会把它当成创建者匹配）。
"""

import uuid

import pytest

from dataset.models import Dashboard, Dataset
from dataset.models.visibility import visible_queryset
from identity.models import UserInfo

pytestmark = pytest.mark.django_db


def _dataset(name, creator, visibility):
    return Dataset.objects.create(
        name=f"{name}-{uuid.uuid4().hex[:6]}",
        bound_model="demo.book",
        columns=["name"],
        row_limit=10,
        visibility=visibility,
        creator=creator,
    )


@pytest.fixture
def other_user(dept):
    return UserInfo.objects.create_user(username=f"visor-{uuid.uuid4().hex[:6]}", password="Test@123456", dept=dept)


def _visible_pks(model, user):
    return set(visible_queryset(model.objects.all(), user).values_list("pk", flat=True))


class TestDatasetVisibilityScope:
    def test_own_personal_visible(self, normal_user):
        mine = _dataset("本人个人数据集", normal_user, "personal")
        assert _visible_pks(Dataset, normal_user) == {mine.pk}

    def test_other_personal_hidden(self, normal_user, other_user):
        mine = _dataset("本人个人数据集", normal_user, "personal")
        assert _visible_pks(Dataset, other_user) == set()
        assert _visible_pks(Dataset, normal_user) == {mine.pk}

    def test_shared_visible_to_everyone(self, normal_user, other_user):
        shared = _dataset("共享数据集", normal_user, "shared")
        assert shared.pk in _visible_pks(Dataset, normal_user)
        assert shared.pk in _visible_pks(Dataset, other_user)

    def test_no_request_context_only_shared(self, normal_user):
        """user_obj=None（无请求上下文 / 匿名）：只给 shared，不命中无创建者的行。"""
        shared = _dataset("共享数据集", normal_user, "shared")
        orphan = _dataset("无创建者数据集", None, "personal")
        visible = _visible_pks(Dataset, None)
        assert visible == {shared.pk}
        assert orphan.pk not in visible

    def test_superuser_sees_all(self, superuser, normal_user):
        personal = _dataset("他人个人数据集", normal_user, "personal")
        assert personal.pk in _visible_pks(Dataset, superuser)


class TestDashboardVisibilityScope:
    def test_personal_and_shared(self, normal_user, other_user):
        personal = Dashboard.objects.create(name=f"私人看板-{uuid.uuid4().hex[:6]}", creator=normal_user)
        shared = Dashboard.objects.create(
            name=f"共享看板-{uuid.uuid4().hex[:6]}", creator=normal_user, visibility="shared"
        )
        assert _visible_pks(Dashboard, normal_user) == {personal.pk, shared.pk}
        assert _visible_pks(Dashboard, other_user) == {shared.pk}
