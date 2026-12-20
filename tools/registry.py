"""工具分级登记表。

老师的要求：至少 3 个大类的钉钉接口做成工具（一个权限分组算一类），而且不能把所有工具一股脑
塞给主 Agent——主 Agent 只保留"工具类别"。

这里把工具按类别登记。主 Agent 平时只看到类别名和一句话说明，调用 load_tools(类别) 之后，
该类别下的具体工具（名称、参数、描述）才会出现。子代理则是直接拿到自己那一类的全部工具。
"""

from dataclasses import dataclass

from langchain_core.tools import BaseTool

from tools import contact, schedule, todo
from tools.dingtalk_client import DingTalkClient


@dataclass(frozen=True)
class ToolCategory:
    """一类工具。key 是给模型用的标识，name / description 是给模型看的说明。"""

    key: str
    name: str
    description: str
    tools: tuple[BaseTool, ...]


def build_categories(client: DingTalkClient) -> list[ToolCategory]:
    """三大类钉钉工具。一个 DingTalkClient 由所有工具共用（access_token 只取一次）。"""
    return [
        ToolCategory(
            key="todo",
            name="待办类",
            description="创建、查询、完成、删除钉钉待办任务。用户提到待办、任务、提醒他做什么时用这一类。",
            tools=tuple(todo.build_tools(client)),
        ),
        ToolCategory(
            key="schedule",
            name="日程类",
            description="创建、查询、删除钉钉日历里的日程。用户提到日程、会议、约时间、排会时用这一类。",
            tools=tuple(schedule.build_tools(client)),
        ),
        ToolCategory(
            key="contact",
            name="通讯录类",
            description="查询钉钉用户的姓名、职位、部门等信息。用户想查某个人的信息时用这一类。",
            tools=tuple(contact.build_tools(client)),
        ),
    ]
