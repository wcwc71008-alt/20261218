"""组装 Deep Agent：后端 + 长期记忆 + 工具分级 + 子代理 + 对话记录。

每个 worker 持有一个 OfficeAgent（老师板书里每个 worker 一个 Agent）。
"""

import logging
import re
import zlib
from dataclasses import dataclass
from datetime import datetime

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StateBackend, StoreBackend
from deepagents.backends.utils import create_file_data
from langchain.agents.middleware import ModelCallLimitMiddleware, TodoListMiddleware
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import AIMessage
from langgraph.store.base import BaseStore
from langgraph.types import Checkpointer

from agent.memory import FreshMemoryMiddleware
from agent.prompts import SYSTEM_PROMPT
from agent.subagents import build_subagents
from agent.tiering import ToolTieringMiddleware
from config import MODEL_MAX_STEPS
from tools.context import clear_current_user, set_current_user
from tools.dingtalk_client import get_client
from tools.registry import build_categories

MEMORY_ROUTE = "/memories/"
MEMORY_KEY = "/AGENTS.md"  # StoreBackend 的键不含路由前缀
MEMORY_PATH = f"{MEMORY_ROUTE.rstrip('/')}{MEMORY_KEY}"  # Agent 眼里的完整路径：/memories/AGENTS.md
MEMORY_HEADER = "# 长期记忆\n"
# StoreBackend 只接受由这些字符组成的命名空间，不符合的 userid 由 namespace_user_id 换成哈希 id。
USER_ID_PATTERN = re.compile(r"[A-Za-z0-9\-_.@+:~]+")
logger = logging.getLogger("agent")


@dataclass
class UserContext:
    """调用 Agent 时传入的信息，运行期间不变：当前是哪个钉钉用户。"""

    user_id: str
    user_name: str


def namespace_user_id(user_id: str) -> str:
    """把钉钉 userid 变成能当 StoreBackend 命名空间用的形式。

    命名空间只接受英文字母、数字和 - _ . @ + : ~ 这几个符号。不符合的（例如带中文的 userid）
    换成一个稳定的哈希 id：同一个人每次算出来都一样，不同的人几乎不会撞。
    只在存记忆时用；调钉钉接口一律用原始 userid，不能改。
    """
    user_id = user_id.strip() or "unknown"
    if USER_ID_PATTERN.fullmatch(user_id):
        return user_id
    return f"user-{zlib.crc32(user_id.encode('utf-8')):08x}"


def memory_namespace(user_id: str) -> tuple[str, str]:
    """每个用户一份长期记忆。"""
    return ("dingtalk-users", namespace_user_id(user_id))


def initialize_memory(store: BaseStore, user_id: str) -> None:
    """用户第一次使用时建一个空的记忆文件，已经有内容的原样保留。"""
    namespace = memory_namespace(user_id)
    if store.get(namespace, MEMORY_KEY) is None:
        store.put(namespace, MEMORY_KEY, create_file_data(MEMORY_HEADER))


def build_backend() -> CompositeBackend:
    """文件按路径前缀分给两处：
    - /memories/ → Redis（StoreBackend，按用户分命名空间，长期保留）；
    - 其它（含框架自动写的 /scratch/ 大结果和被压缩的对话历史）→ StateBackend，只存在本次对话的状态里，
      不落磁盘，不同用户之间天然隔离。
    默认后端不支持执行命令，所以 Agent 没有可用的 execute 工具——聊天机器人不开放本机命令行。
    """
    return CompositeBackend(
        default=StateBackend(),
        routes={
            # rt.context 就是 invoke(..., context=UserContext(...)) 传进来的对象，每次读写记忆时现取。
            MEMORY_ROUTE: StoreBackend(namespace=lambda rt: memory_namespace(rt.context.user_id)),
        },
        artifacts_root="/scratch/",
    )


class ToolCallLogger(AgentMiddleware):
    """把 Agent 每次调用工具的名字和参数打进终端：演示和排错时能直接看到它调了哪个接口、传了什么。"""

    def wrap_tool_call(self, request, handler):
        logger.info("调用工具 %s %s", request.tool_call["name"], request.tool_call.get("args", {}))
        return handler(request)

    async def awrap_tool_call(self, request, handler):
        logger.info("调用工具 %s %s", request.tool_call["name"], request.tool_call.get("args", {}))
        return await handler(request)


def build_agent(model, store: BaseStore, checkpointer: Checkpointer):
    """create_deep_agent 一次把所有零件装上。"""
    backend = build_backend()
    categories = build_categories(get_client())
    return create_deep_agent(
        model=model,
        system_prompt=SYSTEM_PROMPT,
        # 自定义中间件插在 deepagents 自带的核心中间件之后、长期记忆中间件之前。
        # FreshMemoryMiddleware 与自带的记忆中间件同名，会原地替换它。
        middleware=[
            ToolCallLogger(),
            ToolTieringMiddleware(categories),
            FreshMemoryMiddleware(backend=backend, sources=[MEMORY_PATH]),
            TodoListMiddleware(),
            ModelCallLimitMiddleware(run_limit=MODEL_MAX_STEPS, exit_behavior="end"),
        ],
        subagents=build_subagents(model, categories),
        memory=[MEMORY_PATH],
        backend=backend,
        store=store,
        context_schema=UserContext,
        checkpointer=checkpointer,
    )


class OfficeAgent:
    """一个 worker 持有一个：Agent 实例 + 调用入口。"""

    def __init__(self, model, store: BaseStore, checkpointer: Checkpointer) -> None:
        self.store = store
        self.agent = build_agent(model, store, checkpointer)

    def chat(self, user_id: str, user_name: str, text: str, thread_id: str) -> str:
        """处理一条用户消息，返回要发回钉钉的文字。"""
        user_id = user_id.strip() or "unknown"
        initialize_memory(self.store, user_id)
        # 让同一线程里执行的模型、工具、子代理都知道"当前用户是谁"。
        set_current_user(user_id, user_name)
        try:
            result = self.agent.invoke(
                {"messages": [{"role": "user", "content": _wrap(text, user_id, user_name)}]},
                config={"configurable": {"thread_id": thread_id}},
                context=UserContext(user_id=user_id, user_name=user_name),
            )
        finally:
            clear_current_user()
        reply = _final_text(result["messages"])
        return reply or "这条任务步骤太多，我处理到一半停下了。请把任务拆小一点再发给我。"


def _wrap(text: str, user_id: str, user_name: str) -> str:
    """在用户消息前面加一行身份和时间。模型没有手表，也不知道自己在跟谁说话，"明天 3 点"全靠这一行换算。"""
    now = datetime.now()
    weekdays = "一二三四五六日"
    stamp = now.strftime("%Y-%m-%d %H:%M") + f"（周{weekdays[now.weekday()]}）"
    return f"[系统附加信息] 当前用户：{user_name}（userid：{user_id}）；当前时间：{stamp}\n{text}"


def _final_text(messages: list) -> str:
    """取最后一条模型回复的文字。"""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and message.text.strip():
            return message.text.strip()
    return ""
