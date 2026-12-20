"""工具分级中间件：主 Agent 平时只看到"工具类别"，调用 load_tools(类别) 之后才看到该类的具体工具。

对应老师板书：主 Agent 里"不包含工具的描述与参数，只包含类别（待办类、日程类……）"，
用到的时候再拿到"工具的名称、参数以及描述"。

做法：
- 每个类别的具体工具，加上 load_tools 本身，都登记在本中间件的 tools 属性上，
  所以它们都能被执行——只是默认不"给模型看"。
- wrap_model_call：按状态里"已加载的类别"过滤 request.tools，没加载的类别不给模型看。
- after_model：模型调用了 load_tools，就把类别记进状态 loaded_tool_categories（这个对话线程里一直有效）。
"""

import operator
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal, NotRequired

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.runtime import Runtime
from pydantic import BaseModel, Field

from tools.registry import ToolCategory

LOAD_TOOL_NAME = "load_tools"


class ToolTieringState(AgentState):
    """本中间件往对话状态里加的字段。operator.add：多次加载的类别累加，不互相覆盖。"""

    loaded_tool_categories: NotRequired[Annotated[list[str], operator.add]]


class ToolTieringMiddleware(AgentMiddleware[Any, Any, Any]):
    # 把"已加载的类别"存进对话状态：必须在这里声明，图才会给它建字段，after_model 才写得进去。
    state_schema = ToolTieringState

    def __init__(self, categories: list[ToolCategory]) -> None:
        self.categories = categories
        self._valid_keys = {category.key for category in categories}
        # 工具名 → 它属于哪个类别。不在这张表里的工具（文件工具、write_todos、task 等）不受本中间件影响。
        self._category_key_of = {t.name: category.key for category in categories for t in category.tools}
        self.tools: list[BaseTool] = [self._build_load_tools(), *[t for c in categories for t in c.tools]]

    # ---------------- 给模型看的 load_tools ----------------
    def _build_load_tools(self) -> BaseTool:
        keys = tuple(category.key for category in self.categories)
        catalog = "\n".join(f"- {c.key}：{c.name}。{c.description}" for c in self.categories)

        class LoadToolsArgs(BaseModel):
            category: Literal[keys] = Field(description="要加载的工具类别")  # type: ignore[valid-type]

        def load_tools(category: str) -> str:
            return self._describe(category)

        return StructuredTool.from_function(
            func=load_tools,
            name=LOAD_TOOL_NAME,
            description=(
                "加载某一类钉钉工具。加载之后，这一类工具的具体名称、参数和说明才会出现，才能调用。"
                "可以加载的类别：\n" + catalog
            ),
            args_schema=LoadToolsArgs,
        )

    def _describe(self, key: str) -> str:
        for category in self.categories:
            if category.key == key:
                names = "、".join(t.name for t in category.tools)
                return f"已加载【{category.name}】。现在可以调用这些工具：{names}。"
        return f"没有名为 {key} 的工具类别。"

    # ---------------- 中间件钩子 ----------------
    def _visible(self, tools: list[BaseTool], loaded: set[str]) -> list[BaseTool]:
        """load_tools 永远可见；类别里的工具只在加载后可见；别的中间件提供的工具原样放行。"""
        def visible(tool: BaseTool) -> bool:
            if tool.name == LOAD_TOOL_NAME:
                return True
            category = self._category_key_of.get(tool.name)  # None 表示不属于任何类别（文件工具、task、write_todos 等）
            return category is None or category in loaded

        return [t for t in tools if visible(t)]

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        loaded = set(request.state.get("loaded_tool_categories", []))
        return handler(request.override(tools=self._visible(request.tools, loaded)))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        loaded = set(request.state.get("loaded_tool_categories", []))
        return await handler(request.override(tools=self._visible(request.tools, loaded)))

    def after_model(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        return self._record_loaded(state)

    async def aafter_model(self, state: AgentState, runtime: Runtime) -> dict[str, Any] | None:
        return self._record_loaded(state)

    def _record_loaded(self, state: AgentState) -> dict[str, Any] | None:
        """模型这一轮要求加载了哪些类别 → 写进状态。"""
        last = state["messages"][-1] if state.get("messages") else None
        if not isinstance(last, AIMessage):
            return None
        requested = [
            call["args"].get("category")
            for call in last.tool_calls
            if call.get("name") == LOAD_TOOL_NAME
        ]
        valid = [key for key in requested if key in self._valid_keys]
        return {"loaded_tool_categories": valid} if valid else None
