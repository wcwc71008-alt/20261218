"""子代理（subagent）：主 Agent 用 task 工具把一类活整包交给它们去做。

1. todo-assistant：字典式 SubAgent（老师讲义里的写法），直接拿到待办类的全部工具，
   适合"批量整理待办"这种要连续调用好几个待办接口的活。
2. meeting-arranger：CompiledSubAgent，用 langchain.agents.create_agent 单独搭的小图，
   安排会议 = 查组织者信息 + 建日程 +（需要时）建提醒待办。
3. general-purpose：覆盖 deepagents 默认的通用子代理，把说明改得更贴合这个机器人。

子代理拿工具的方式和主 Agent 不同：它们是某一类的"专人"，所以直接给整类工具，不需要再走 load_tools。
"""

from deepagents import CompiledSubAgent
from deepagents.middleware.subagents import SubAgent
from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel

from agent.prompts import GENERAL_PURPOSE_PROMPT, MEETING_ARRANGER_PROMPT, TODO_ASSISTANT_PROMPT
from tools.registry import ToolCategory


def build_subagents(model: BaseChatModel, categories: list[ToolCategory]) -> list:
    by_key = {category.key: category for category in categories}

    # 1) 字典式：声明名字、说明、提示词和工具，由 deepagents 负责搭图。
    todo_assistant: SubAgent = {
        "name": "todo-assistant",
        "description": (
            "批量处理钉钉待办：一次创建多条、查询现有待办并整理、把多条标记完成。"
            "需要连续调用多个待办接口时交给它；只建一条待办不必找它。"
        ),
        "system_prompt": TODO_ASSISTANT_PROMPT,
        "tools": list(by_key["todo"].tools),
    }

    # 2) CompiledSubAgent：自己用 create_agent 搭好图，再交给主 Agent。
    meeting_graph = create_agent(
        model=model,
        tools=[*by_key["schedule"].tools, *by_key["contact"].tools],
        system_prompt=MEETING_ARRANGER_PROMPT,
        name="meeting-arranger",
    )
    meeting_arranger = CompiledSubAgent(
        name="meeting-arranger",
        description=(
            "安排会议或日程：在钉钉日历里创建日程，需要时附带一条会前提醒待办。"
            "涉及约会议、定时间、安排日程时交给它。"
        ),
        runnable=meeting_graph,
    )

    # 3) 和默认通用子代理同名，所以会覆盖掉默认的那个。
    general_purpose: SubAgent = {
        "name": "general-purpose",
        "description": (
            "通用多步任务助手：起草或修改文字、把复杂问题拆成几步逐一解决、整理资料。"
            "它不能操作钉钉（没有待办、日程、通讯录工具），需要调用钉钉接口的事情不要交给它。"
        ),
        "system_prompt": GENERAL_PURPOSE_PROMPT,
        "tools": [],
    }

    return [todo_assistant, meeting_arranger, general_purpose]
