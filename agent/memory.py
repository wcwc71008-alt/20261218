"""长期记忆的"每次都重读"版本。

deepagents 自带的记忆中间件（老师用的那个）只在一次对话开始时读一次 /memories/AGENTS.md，
然后把内容放进系统提示词。单个对话线程连续聊很多轮时（钉钉机器人就是这样），后面的轮次一直
用第一次读到的旧内容——Agent 明明刚把新信息写进了记忆，下一步却"看不到"。

这里按名字（MemoryMiddleware）原地替换自带的那个，只改两处：
- before_agent 不再读记忆（返回 None）；
- before_model 每次调用模型前都重新读一遍记忆文件，刚写进去的内容下一步就能看到。
"""

from typing import Any

from deepagents.middleware.memory import MemoryMiddleware
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime


class FreshMemoryMiddleware(MemoryMiddleware):
    @property
    def name(self) -> str:
        # 与自带的记忆中间件同名：create_deep_agent 会用本类原地替换它，位置不变。
        return "MemoryMiddleware"

    def before_agent(self, state, runtime: Runtime, config: RunnableConfig) -> None:
        return None

    async def abefore_agent(self, state, runtime: Runtime, config: RunnableConfig) -> None:
        return None

    def before_model(self, state, runtime: Runtime) -> dict[str, Any]:
        responses = self._backend.download_files(list(self.sources))
        return {"memory_contents": self._contents(responses)}

    async def abefore_model(self, state, runtime: Runtime) -> dict[str, Any]:
        responses = await self._backend.adownload_files(list(self.sources))
        return {"memory_contents": self._contents(responses)}

    def _contents(self, responses) -> dict[str, str]:
        """读取结果 → {文件路径: 内容}。文件还不存在就跳过（显示为"没有记忆"）。"""
        contents: dict[str, str] = {}
        for path, response in zip(self.sources, responses, strict=True):
            if response.error is not None:
                if response.error == "file_not_found":
                    continue
                raise ValueError(f"读取长期记忆失败 {path}: {response.error}")
            if response.content is not None:
                contents[path] = response.content.decode("utf-8")
        return contents
