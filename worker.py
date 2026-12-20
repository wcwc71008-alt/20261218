"""消费者：每个 worker 线程负责一个任务队列分区。

循环：取消息 → 交给 Agent → 回复放进回复队列 → 确认（XACK）。
处理出错也不能让线程死掉：记日志、给用户回一句说明，再接着取下一条。
"""

import logging
import threading
import time

import redis

from agent.build import OfficeAgent
from message_queue import ReplyQueue, TaskQueue
from session import is_reset_command, reset, thread_id

logger = logging.getLogger("worker")


class Worker(threading.Thread):
    def __init__(
        self,
        index: int,
        agent: OfficeAgent,
        conn: redis.Redis,
        task_queue: TaskQueue,
        reply_queue: ReplyQueue,
        stop_event: threading.Event,
    ) -> None:
        super().__init__(name=f"worker-{index}", daemon=True)
        self.index = index
        self.agent = agent
        self.conn = conn
        self.task_queue = task_queue
        self.reply_queue = reply_queue
        self.stop_event = stop_event

    def run(self) -> None:
        logger.info("worker %d 启动，负责任务队列分区 %d", self.index, self.index)
        while not self.stop_event.is_set():
            try:
                self._run_once()
            except redis.exceptions.ResponseError as exc:
                if "NOGROUP" not in str(exc):
                    raise
                self.task_queue.ensure_groups()  # Redis 里的消费组没了（比如清过库）：重建后继续
            except Exception:  # noqa: BLE001  任何异常都不能让 worker 线程死掉
                logger.exception("worker %d 出错，1 秒后继续", self.index)
                self.stop_event.wait(1)

    def _run_once(self) -> None:
        # 先把上次程序中途退出时"取走了但没确认"的消息处理掉。
        for message_id, payload in self.task_queue.take_over_pending(self.index):
            self._process(message_id, payload)
        item = self.task_queue.take(self.index)
        if item is not None:
            self._process(*item)

    def _process(self, message_id: str, payload: dict) -> None:
        user_id = payload["user_id"]
        text = payload.get("text", "")
        started = time.time()
        try:
            if is_reset_command(text):
                reset(self.conn, user_id)
                reply = "好的，已经开启一段新对话。之前记住的长期偏好（长期记忆）还在，只是不记得刚才聊过的内容了。"
            else:
                reply = self.agent.chat(user_id, payload.get("user_name", ""), text, thread_id(self.conn, user_id))
        except Exception:  # noqa: BLE001
            logger.exception("处理消息失败 message_id=%s", payload.get("message_id"))
            reply = "处理这条消息时出错了，请稍后再试一次。"
        # 先把回复放进回复队列，再确认任务完成：最坏情况是重复回一次，不会丢回复。
        self.reply_queue.enqueue({
            "webhook": payload["webhook"],
            "webhook_expired_at": payload.get("webhook_expired_at"),
            "at_user_id": user_id,
            "text": reply,
        })
        self.task_queue.ack(self.index, message_id)
        logger.info("worker %d 处理完 %s 的一条消息，用时 %.1f 秒", self.index, user_id, time.time() - started)
