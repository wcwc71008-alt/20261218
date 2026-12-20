"""启动入口：在 VS Code 里打开本文件，点右上角的绿色三角运行的就是它。

启动顺序：连 Redis（记忆库 + 对话记录 + 消息队列）→ 起 worker 线程 → 起回复服务 → 连钉钉。
终端里出现 "endpoint is {'endpoint': 'wss://... 就说明钉钉连上了，这时在钉钉里给机器人发消息即可。
停止：点 VS Code 右上角的红色方块（或按 Ctrl+C）。

运行前要准备好（缺一样启动时会直接提示）：
1. Redis 在跑：docker start dingtalk-agent-redis（第一次：见 docs/接口文档.md 里的启动命令）
2. 同目录的 .env 填好模型 key 和钉钉应用的 Client ID / Client Secret
"""

import logging
import sys
import threading

import redis
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.redis import RedisSaver
from langgraph.store.redis import RedisStore

from agent.build import OfficeAgent
from config import (
    BASE_URL,
    MAX_QUEUE_LEN,
    MODEL_CONNECT_TIMEOUT,
    MODEL_NAME,
    MODEL_TIMEOUT,
    REPLY_STREAM,
    REDIS_CHECKPOINT_PREFIX,
    REDIS_STORE_PREFIX,
    REDIS_URL,
    TASK_STREAM,
    WORKER_COUNT,
    OPENAI_API_KEY,
    check_config,
)
from ding_server import ReplyService, start_dingtalk_client
from message_queue import ReplyQueue, TaskQueue
from worker import Worker

logger = logging.getLogger("main")


def build_model() -> ChatOpenAI:
    """DeepSeek 走 OpenAI 兼容接口；变量名和参数与老师 course.py 里的 course_model() 一致。"""
    return ChatOpenAI(
        model=MODEL_NAME,
        api_key=OPENAI_API_KEY,
        base_url=BASE_URL,
        use_responses_api=False,  # 用 Chat Completions，不用 Responses API
        # 超时分两段（四个数依次是：建连接、等响应、发请求、等连接池）：
        # 连不上服务器最多等 MODEL_CONNECT_TIMEOUT 秒就重试，不傻等；连上以后等模型把话说完，最多等 MODEL_TIMEOUT 秒。
        # 实测程序刚启动时第一次连 DeepSeek 偶尔会卡住，全用 120 秒的话要干等两分钟才重试。
        timeout=(MODEL_CONNECT_TIMEOUT, MODEL_TIMEOUT, MODEL_TIMEOUT, MODEL_CONNECT_TIMEOUT),
        max_retries=1,
    )


def main() -> None:
    check_config()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    )
    # 第三方库每个请求都打一行日志，太吵，只留警告及以上。
    # 我们自己的日志（main / worker / ding_server / agent）和钉钉 SDK 的连接日志仍是 INFO。
    for noisy in ("httpx", "httpx2", "httpcore", "urllib3", "openai", "websocket", "langchain_openai", "redisvl",
                  "langgraph.store.redis", "langgraph.checkpoint.redis", "langsmith"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    conn = redis.from_url(REDIS_URL, decode_responses=True)
    conn.ping()
    logger.info("Redis 已连接：%s", REDIS_URL)

    model = build_model()
    # RedisStore：长期记忆（/memories/AGENTS.md，按用户分命名空间）
    # RedisSaver：对话记录（每个用户一个对话线程），消息一条条接着聊靠它
    with (
        RedisStore.from_conn_string(REDIS_URL, store_prefix=REDIS_STORE_PREFIX) as store,
        RedisSaver.from_conn_string(REDIS_URL, checkpoint_prefix=REDIS_CHECKPOINT_PREFIX) as checkpointer,
    ):
        store.setup()  # 第一次运行时在 Redis 里建索引，之后重复调用也没关系
        checkpointer.setup()

        task_queue = TaskQueue(conn, TASK_STREAM, WORKER_COUNT, MAX_QUEUE_LEN)
        task_queue.ensure_groups()
        reply_queue = ReplyQueue(conn, REPLY_STREAM, MAX_QUEUE_LEN)
        reply_queue.ensure_group()

        stop_event = threading.Event()
        for index in range(WORKER_COUNT):
            Worker(index, OfficeAgent(model, store, checkpointer), conn, task_queue, reply_queue, stop_event).start()
        ReplyService(reply_queue, stop_event).start()

        try:
            start_dingtalk_client(task_queue, conn, stop_event)
        except KeyboardInterrupt:
            logger.info("收到停止信号，正在退出……")
        finally:
            stop_event.set()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 终端里中文日志不乱码
    main()
