"""钉钉机器人接入（Stream 模式）+ 回复服务。

消息流向（老师板书的结构）：

    钉钉 App → 钉钉服务器 → [本文件] 收消息并入任务队列 → worker 调 Agent
            → 回复队列 → [本文件] 回复服务 → session_webhook → 钉钉服务器 → 钉钉 App

- 收消息的回调只做一件事：把消息放进任务队列，马上告诉钉钉"收到了"。不在回调里调 Agent。
- 回复服务从回复队列取出结果，往这条消息自带的 session_webhook 发 POST（和官方 SDK 的 reply_text 是同一个地址）。
  session_webhook 有有效期，所以入队时把地址和过期时间一起带上。
"""

import json
import logging
import re
import threading
import time

import dingtalk_stream
import redis
import requests

from config import DINGDING_ID, DINGDING_SECRET, MAX_QUEUE_LEN
from message_queue import ReplyQueue, TaskQueue

logger = logging.getLogger("ding_server")

_SEEN_KEY = "dingtalk:seen:{message_id}"  # 钉钉偶尔会重复推送同一条消息，用它去重


class QueueHandler(dingtalk_stream.ChatbotHandler):
    """收到机器人消息 → 入任务队列。"""

    def __init__(self, conn, task_queue: TaskQueue) -> None:
        super().__init__()
        self.conn = conn
        self.task_queue = task_queue

    async def process(self, callback: dingtalk_stream.CallbackMessage):
        message = dingtalk_stream.ChatbotMessage.from_dict(callback.data)
        try:
            self._enqueue(message)
        except Exception:  # noqa: BLE001  回调里不能抛异常，否则这条消息会一直被重新推送
            logger.exception("处理钉钉消息时出错")
        return dingtalk_stream.AckMessage.STATUS_OK, "OK"

    def _enqueue(self, message: dingtalk_stream.ChatbotMessage) -> None:
        webhook = message.session_webhook
        if message.message_type != "text" or message.text is None:
            send_text(webhook, "我目前只能看懂文字消息，请直接打字告诉我。", message.sender_staff_id)
            return
        message_id = message.message_id or ""
        if message_id and not self.conn.set(_SEEN_KEY.format(message_id=message_id), "1", nx=True, ex=900):
            return  # 这条消息已经收过了
        text = re.sub(r"^@\S+\s*", "", message.text.content.strip())  # 群聊里开头的"@机器人"去掉
        if not text:
            return
        user_id = str(message.sender_staff_id or message.sender_id or "unknown")
        payload = {
            "message_id": message_id,
            "user_id": user_id,
            "user_name": message.sender_nick or "",
            "text": text,
            "webhook": webhook,
            "webhook_expired_at": message.session_webhook_expired_time,
            "received_at": int(time.time() * 1000),
        }
        if not self.task_queue.enqueue(user_id, payload):
            send_text(webhook, f"现在排队的事情太多（已有 {MAX_QUEUE_LEN} 件），请过几分钟再发。", message.sender_staff_id)
            return
        logger.info("收到消息：%s", text)


def send_text(webhook: str, text: str, at_user_id: str | None = None, retries: int = 1) -> None:
    """往 session_webhook 发一条文字消息（等价于官方 SDK 的 reply_text）。网络超时时重试 retries 次。"""
    body = {"msgtype": "text", "text": {"content": text}}
    if at_user_id:
        body["at"] = {"atUserIds": [at_user_id]}
    for attempt in range(retries + 1):
        try:
            response = requests.post(
                webhook,
                headers={"Content-Type": "application/json"},
                data=json.dumps(body),
                timeout=10,
            )
            break
        except (requests.Timeout, requests.ConnectionError):
            if attempt == retries:
                raise
            time.sleep(1)
    response.raise_for_status()
    data = response.json() if response.text else {}
    if data.get("errcode", 0) != 0:
        raise RuntimeError(f"钉钉拒绝发送回复：errcode={data.get('errcode')}，errmsg={data.get('errmsg')}")


class ReplyService(threading.Thread):
    """回复服务：从回复队列取结果，发回钉钉。"""

    def __init__(self, queue: ReplyQueue, stop_event: threading.Event) -> None:
        super().__init__(name="reply-service", daemon=True)
        self.queue = queue
        self.stop_event = stop_event

    def run(self) -> None:
        logger.info("回复服务启动")
        while not self.stop_event.is_set():
            try:
                for message_id, payload in self.queue.take_over_pending():
                    self._send(message_id, payload)
                for message_id, payload in self.queue.take_many():
                    self._send(message_id, payload)
            except redis.exceptions.ResponseError as exc:
                if "NOGROUP" not in str(exc):
                    raise
                self.queue.ensure_group()  # 消费组没了：重建后继续
            except Exception:  # noqa: BLE001
                logger.exception("回复服务出错，1 秒后继续")
                self.stop_event.wait(1)

    def _send(self, message_id: str, payload: dict) -> None:
        expired_at = payload.get("webhook_expired_at")
        try:
            if expired_at and int(time.time() * 1000) > int(expired_at):
                raise RuntimeError("这条消息的回复通道已过期")
            send_text(payload["webhook"], payload["text"], payload.get("at_user_id"))
            logger.info("已回复 %s：%s", payload.get("at_user_id"), payload["text"][:60].replace("\n", " "))
        except Exception as exc:  # noqa: BLE001
            logger.error("回复发送失败（%s）：%s", exc, payload["text"][:60].replace("\n", " "))
        finally:
            # 不论成败都确认掉。发不出去的回复（比如过期了）重试也没用，不能让它堵住队列。
            self.queue.ack(message_id)


def start_dingtalk_client(task_queue: TaskQueue, conn, stop_event: threading.Event) -> None:
    """启动钉钉 Stream 客户端并一直运行（阻塞当前线程，所以放在主线程里）。"""
    credential = dingtalk_stream.Credential(DINGDING_ID, DINGDING_SECRET)
    client = dingtalk_stream.DingTalkStreamClient(credential)
    client.register_callback_handler(dingtalk_stream.chatbot.ChatbotMessage.TOPIC, QueueHandler(conn, task_queue))
    logger.info("正在连接钉钉（Stream 模式）……看到 endpoint is {...} 的日志就是连上了")
    try:
        client.start_forever()
    finally:
        stop_event.set()
