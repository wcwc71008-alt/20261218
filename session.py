"""对话线程：每个用户一个；发「新对话」就换一个新线程。

对话记录（谁说过什么）由 checkpointer 按 thread_id 存在 Redis 里，所以同一个人的消息能接得上。
长期记忆是另一回事——那是 /memories/AGENTS.md 文件，不随线程更换而消失。
"""

import redis

SESSION_KEY = "dingtalk:session:{user_id}"  # 每个用户当前是第几个对话
RESET_COMMANDS = {"新对话", "新会话", "清空对话", "重新开始"}


def thread_id(conn: redis.Redis, user_id: str) -> str:
    """这个用户当前对话线程的 id。"""
    session = conn.get(SESSION_KEY.format(user_id=user_id)) or "0"
    return f"dingtalk:{user_id}:{session}"


def is_reset_command(text: str) -> bool:
    return text.strip().lstrip("/").strip() in RESET_COMMANDS


def reset(conn: redis.Redis, user_id: str) -> None:
    """对话编号 +1 → 下一条消息会落到一个全新的线程上，旧对话不再影响后面的回答。"""
    conn.incr(SESSION_KEY.format(user_id=user_id))
