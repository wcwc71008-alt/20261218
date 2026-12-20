"""集中配置：模型、钉钉应用、Redis、消息队列。

密钥类配置（模型 API key、钉钉 Client Secret）一律放在同目录的 .env 文件里，不写在代码里，也不提交到 git。
.env 里需要这些变量（等号两边不要加空格，值不要加引号）：

    MODEL_NAME=deepseek-chat
    BASE_URL=https://api.deepseek.com/v1
    OPENAI_API_KEY=你的 DeepSeek API key
    DINGDING_ID=开发者后台的 Client ID
    DINGDING_SECRET=开发者后台的 Client Secret
    REDIS_URL=redis://127.0.0.1:6379
"""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# ---------------- 模型（DeepSeek 的 OpenAI 兼容接口；变量名与老师 course.py 一致） ----------------
MODEL_NAME = os.getenv("MODEL_NAME", "deepseek-chat")
BASE_URL = os.getenv("BASE_URL", "https://api.deepseek.com/v1")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
MODEL_TIMEOUT = 120  # 单次请求模型最多等多少秒（等模型把话说完的时间）
MODEL_CONNECT_TIMEOUT = 15  # 只是"连上模型服务器"这一步最多等多少秒；连不上马上重试，不傻等
MODEL_MAX_STEPS = 60  # 一条消息里最多让模型思考多少轮，防止死循环一直烧 API

# ---------------- 钉钉应用（开发者后台「凭证与基础信息」页里的两个值） ----------------
DINGDING_ID = os.getenv("DINGDING_ID", "")  # Client ID
DINGDING_SECRET = os.getenv("DINGDING_SECRET", "")  # Client Secret

# ---------------- Redis：长期记忆、对话记录、消息队列都放在这里 ----------------
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379")
REDIS_STORE_PREFIX = "dingtalk_agent_memory"  # 长期记忆在 Redis 里的键前缀
REDIS_CHECKPOINT_PREFIX = "dingtalk_agent_checkpoint"  # 对话记录在 Redis 里的键前缀

# ---------------- 消息队列 ----------------
WORKER_COUNT = 2  # 处理消息的 worker 线程数，同时也是任务队列的分区数
MAX_QUEUE_LEN = 100  # 任务队列最多积压多少条，满了就提示用户稍后再试
TASK_STREAM = "dingtalk:task"  # 任务队列（实际键名后面带分区号，如 dingtalk:task:0）
REPLY_STREAM = "dingtalk:reply"  # 回复队列


def check_config() -> None:
    """启动前检查 .env 有没有填全，缺哪个直接说清楚，不要等到运行一半才报错。"""
    missing = [name for name, value in (
        ("OPENAI_API_KEY", OPENAI_API_KEY),
        ("DINGDING_ID", DINGDING_ID),
        ("DINGDING_SECRET", DINGDING_SECRET),
    ) if not value]
    if missing:
        raise RuntimeError(
            f".env 里缺少这些配置：{', '.join(missing)}。"
            f"请打开 {BASE_DIR / '.env'} 把它们补上后再运行。"
        )
