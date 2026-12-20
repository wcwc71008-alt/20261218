"""待办类工具：创建、查询、更新、完成、删除钉钉待办任务。

接口（都在 https://api.dingtalk.com/v1.0/todo/users/{unionId}/ 下）：
- 创建待办任务            POST tasks                 body 里 subject 必填；dueTime 是毫秒时间戳
- 查询企业下用户待办列表   POST org/tasks/query        只能查到通过接口创建、且 detailUrl 不为空的待办
- 更新钉钉待办任务        PUT  tasks/{taskId}         可改 subject / description / dueTime，done=true 表示完成
- 删除钉钉待办任务        DELETE tasks/{taskId}
权限：待办应用中待办写权限（Todo.Todo.Write）、待办应用中待办读权限（Todo.Todo.Read）
"""

from typing import Literal

from langchain_core.tools import BaseTool, tool

from tools.context import current_user_id
from tools.dingtalk_client import DingTalkAPIError, DingTalkClient
from tools.timeparse import fmt_ms, parse_time, to_ms

TODO_API = "https://api.dingtalk.com/v1.0/todo/users/{union_id}"
# 待办卡片点开后跳转的地址。接口规定：没有 detailUrl 的待办，查询接口查不到，所以创建时必须带。
TODO_URL = "https://www.dingtalk.com/"
PRIORITY_NAMES = {10: "较低", 20: "普通", 30: "较高", 40: "紧急"}


def build_tools(client: DingTalkClient) -> list[BaseTool]:
    """创建这一类工具。client 由所有工具共用。"""

    def union_id() -> str:
        return client.get_union_id(current_user_id())

    @tool
    def create_todo(
        subject: str,
        due_time: str = "",
        description: str = "",
        priority: Literal[10, 20, 30, 40] = 20,
        remind_before_minutes: int = 0,
    ) -> str:
        """给当前用户创建一条钉钉待办任务。

        Args:
            subject: 待办标题，要做什么事。
            due_time: 截止时间，格式 "YYYY-MM-DD HH:MM"，例如 "2026-12-21 15:00"；用户没说时间就留空。
            description: 备注说明，可留空。
            priority: 优先级：10 较低、20 普通、30 较高、40 紧急。
            remind_before_minutes: 提前多少分钟提醒（需要先有截止时间），0 表示不提醒。
        """
        due = parse_time(due_time) if due_time else None
        if due_time and due is None:
            return f'截止时间格式不对："{due_time}"。请用 "YYYY-MM-DD HH:MM" 的格式，例如 2026-12-21 15:00。'
        owner = union_id()  # 当前用户的 unionId
        body: dict = {
            "subject": subject,
            "description": description,
            "priority": priority,
            # 创建者和执行者都写成当前用户。不写 executorIds 的话，这条待办只挂在"创建者"名下，
            # 不会出现在用户自己的待办列表里。
            "creatorId": owner,
            "executorIds": [owner],
            "detailUrl": {"appUrl": TODO_URL, "pcUrl": TODO_URL},
        }
        if due:
            body["dueTime"] = to_ms(due)
            if remind_before_minutes > 0:
                body["reminderTimeStamp"] = to_ms(due) - remind_before_minutes * 60_000
        try:
            data = client.call("POST", f"{TODO_API}/tasks".format(union_id=owner), json_body=body)
        except DingTalkAPIError as exc:
            return str(exc)
        when = f"，截止 {fmt_ms(body.get('dueTime'))}" if due else "，没有设截止时间"
        return f"已创建待办「{subject}」{when}，优先级{PRIORITY_NAMES[priority]}，任务 id：{data.get('id', '')}"

    @tool
    def list_todos(done: bool = False) -> str:
        """查询当前用户的待办任务列表。

        Args:
            done: false 查未完成的（默认），true 查已完成的。
        """
        try:
            data = client.call(
                "POST",
                f"{TODO_API}/org/tasks/query".format(union_id=union_id()),
                # 三种角色都要带上：通过接口创建、没指定执行者的待办只出现在"创建者"名下，
                # 只查 executor 会漏掉（实测）。
                json_body={"isDone": done, "roleTypes": [["executor"], ["creator"], ["participant"]]},
            )
        except DingTalkAPIError as exc:
            return str(exc)
        cards = data.get("todoCards") or []
        if not cards:
            return "已完成的待办" if done else "没有未完成的待办"
        lines = []
        for index, card in enumerate(cards, start=1):
            lines.append(
                f"{index}. [id={card.get('taskId', '')}] {card.get('subject', '')}"
                f"（截止 {fmt_ms(card.get('dueTime'))}，{PRIORITY_NAMES.get(card.get('priority'), '普通')}）"
            )
        return "\n".join(lines)

    @tool
    def update_todo(
        task_id: str,
        subject: str = "",
        due_time: str = "",
        description: str = "",
        done: bool | None = None,
    ) -> str:
        """修改一条待办任务。只改填了的项；把 done 设为 true 就是把这条待办标记为完成。

        Args:
            task_id: 待办的任务 id（用 list_todos 查到的 id）。
            subject: 新标题，不改就留空。
            due_time: 新截止时间，格式 "YYYY-MM-DD HH:MM"，不改就留空。
            description: 新备注，不改就留空。
            done: true 表示完成；不改就留空。
        """
        body: dict = {}
        if subject:
            body["subject"] = subject
        if description:
            body["description"] = description
        if due_time:
            due = parse_time(due_time)
            if due is None:
                return f'截止时间格式不对："{due_time}"。请用 "YYYY-MM-DD HH:MM" 的格式。'
            body["dueTime"] = to_ms(due)
        if done is not None:
            body["done"] = done
        if not body:
            return "没有要修改的内容：请至少填标题、截止时间、备注、done 中的一项。"
        try:
            client.call("PUT", f"{TODO_API}/tasks/{task_id}".format(union_id=union_id()), json_body=body)
        except DingTalkAPIError as exc:
            return str(exc)
        changed = "、".join({"subject": "标题", "dueTime": "截止时间", "description": "备注", "done": "完成状态"}[k] for k in body)
        return f"已更新待办 {task_id}（改了：{changed}）"

    @tool
    def complete_todo(task_id: str) -> str:
        """把一条待办任务标记为已完成。

        Args:
            task_id: 待办的任务 id（用 list_todos 查到的 id）。
        """
        try:
            client.call("PUT", f"{TODO_API}/tasks/{task_id}".format(union_id=union_id()), json_body={"done": True})
        except DingTalkAPIError as exc:
            return str(exc)
        return f"已把待办 {task_id} 标记为完成"

    @tool
    def delete_todo(task_id: str) -> str:
        """删除一条待办任务。事情不做了、用户说"取消 / 删掉那条待办"时用；只是做完了应该用 complete_todo。

        Args:
            task_id: 待办的任务 id（用 list_todos 查到的 id）。
        """
        try:
            client.call("DELETE", f"{TODO_API}/tasks/{task_id}".format(union_id=union_id()))
        except DingTalkAPIError as exc:
            return str(exc)
        return f"已删除待办 {task_id}"

    return [create_todo, list_todos, update_todo, complete_todo, delete_todo]
