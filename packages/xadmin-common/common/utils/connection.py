import json
import threading
import time
from typing import Any

import redis
from django.core.cache import cache
from redis.client import PubSub

from common.core.db.utils import safe_db_connection
from common.utils import get_logger

logger = get_logger(__name__)


def get_redis_client(db: int = 0) -> Any:
    """取 Django cache 的底层 Redis 客户端。

    ``db`` 仅为兼容旧调用签名：连接池由 cache 配置统一管理（含测试档的每 worker
    逻辑库隔离），运行期另开逻辑库会绕过隔离，故不再切换。
    """
    client = cache.client.get_client()
    assert isinstance(client, redis.Redis)
    return client


class RedisPubSub:
    def __init__(self, ch: Any, db: int = 10) -> None:
        self.ch = ch
        self.db = db
        self.redis = get_redis_client(db)

    def subscribe(self, _next: Any, error: Any = None, complete: Any = None) -> Any:
        ps = self.redis.pubsub()
        ps.subscribe(self.ch)
        sub = Subscription(self, ps)
        sub.keep_handle_msg(_next, error, complete)
        return sub

    def resubscribe(self, _next: Any, error: Any = None, complete: Any = None) -> None:
        self.redis = get_redis_client(self.db)
        self.subscribe(_next, error, complete)

    def publish(self, data: Any) -> bool:
        data_json = json.dumps(data)
        self.redis.publish(self.ch, data_json)
        return True


class Subscription:
    def __init__(self, pb: RedisPubSub, sub: PubSub) -> None:
        self.pb = pb
        self.ch = pb.ch
        self.sub = sub
        self.unsubscribed = False

    def _handle_msg(self, _next: Any, error: Any, complete: Any) -> None:
        """
        handle arg is the pub published
        :param _next: next msg handler
        :param error: error msg handler
        :param complete: complete msg handler
        :return:
        """
        msgs = self.sub.listen()  # type: ignore[no-untyped-call]

        if error is None:

            def error(m: Any, i: Any) -> Any:
                return None

        if complete is None:

            def complete() -> Any:
                return None

        try:
            for msg in msgs:
                if msg["type"] != "message":
                    continue
                item = None
                try:
                    item_json = msg["data"].decode()
                    item = json.loads(item_json)

                    with safe_db_connection():
                        _next(item)
                except Exception as e:  # noqa: BLE001 订阅消息处理异常记录后继续
                    error(msg, item)
                    logger.error(f"Subscribe handler handle msg error: {e}")
        except Exception as e:  # noqa: BLE001 订阅循环异常记录后决定是否退出
            if self.unsubscribed:
                logger.debug("Subscription unsubscribed")
            else:
                logger.error(f"Consume msg error: {e}")
                self.retry(_next, error, complete)
                return

        try:
            complete()
        except Exception as e:  # noqa: BLE001 complete 回调异常仅记录
            logger.error(f"Complete subscribe error: {e}")
            pass

        try:
            self.unsubscribe()
        except Exception as e:  # noqa: BLE001 关闭 Redis 观察者异常仅记录
            logger.error(f"Redis observer close error: {e}")

    def keep_handle_msg(self, _next: Any, error: Any, complete: Any) -> Any:
        t = threading.Thread(target=self._handle_msg, args=(_next, error, complete))
        t.daemon = True
        t.start()
        return t

    def unsubscribe(self) -> None:
        self.unsubscribed = True
        logger.info(f"Unsubscribed from channel: {self.sub}")
        try:
            self.sub.close()
        except Exception as e:  # noqa: BLE001 退订异常仅告警
            logger.warning(f"Unsubscribe msg error: {e}")

    def retry(self, _next: Any, error: Any, complete: Any) -> None:
        logger.info(f"Retry subscribe channel: {self.ch}")
        times = 0

        while True:
            try:
                self.unsubscribe()
                self.pb.resubscribe(_next, error, complete)
                break
            except Exception as e:  # noqa: BLE001 订阅重试异常记录后继续重试
                logger.error(f"Retry #{times} {self.ch} subscribe channel error: {e}")
                times += 1
                time.sleep(times * 2)
