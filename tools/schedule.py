"""日程类工具：创建、查询、删除钉钉日历里的日程。

接口（https://api.dingtalk.com/v1.0/calendar/users/{unionId}/calendars/primary/ 下）：
- 创建日程      POST events        时间用 ISO-8601 字符串，例如 2026-12-21T15:00:00+08:00
- 查询日程列表   GET  events        查询参数 timeMin / timeMax，两者相差不能超过一年
- 删除日程      DELETE events/{eventId}
路径里的 {userId} 位置按文档要求填的是 unionId；calendarId 固定用 primary（用户的主日历）。
权限：日历应用中日程写权限（Calendar.Event.Write）、日历应用中日程读权限（Calendar.Event.Read）
"""

from datetime import timedelta

from langchain_core.tools import BaseTool, tool

from tools.context import current_user_id
from tools.dingtalk_client import DingTalkAPIError, DingTalkClient
from tools.timeparse import now, parse_time, to_iso

CALENDAR_API = "https://api.dingtalk.com/v1.0/calendar/users/{union_id}/calendars/primary"
TIME_ZONE = "Asia/Shanghai"
MAX_DAYS = 365  # 文档规定 timeMin 和 timeMax 最多相差一年


def build_tools(client: DingTalkClient) -> list[BaseTool]:
    """创建这一类工具。client 由所有工具共用。"""

    def api() -> str:
        return CALENDAR_API.format(union_id=client.get_union_id(current_user_id()))

    @tool
    def create_schedule(
        summary: str,
        start_time: str,
        end_time: str,
        description: str = "",
        location: str = "",
        remind_before_minutes: int = 15,
    ) -> str:
        """在当前用户的钉钉日历里创建一条日程（会议、约会等）。

        Args:
            summary: 日程主题。
            start_time: 开始时间，格式 "YYYY-MM-DD HH:MM"，例如 "2026-12-21 15:00"。
            end_time: 结束时间，格式同上。用户只说了开始时间时，默认按 1 小时算。
            description: 日程说明，可留空。
            location: 地点，可留空。
            remind_before_minutes: 提前多少分钟提醒，0 表示不提醒。
        """
        start = parse_time(start_time)
        end = parse_time(end_time)
        if start is None or end is None:
            return f'时间格式不对：开始 "{start_time}"，结束 "{end_time}"。请用 "YYYY-MM-DD HH:MM" 的格式。'
        if end <= start:
            return "结束时间必须晚于开始时间。"
        body: dict = {
            "summary": summary,
            "start": {"dateTime": to_iso(start), "timeZone": TIME_ZONE},
            "end": {"dateTime": to_iso(end), "timeZone": TIME_ZONE},
        }
        if description:
            body["description"] = description
        if location:
            body["location"] = {"displayName": location}
        if remind_before_minutes > 0:
            body["reminders"] = [{"method": "dingtalk", "minutes": remind_before_minutes}]
        try:
            data = client.call("POST", f"{api()}/events", json_body=body)
        except DingTalkAPIError as exc:
            return str(exc)
        return (
            f"已创建日程「{summary}」：{start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M}，日程 id：{data.get('id', '')}"
        )

    @tool
    def list_schedules(days: int = 7, start_time: str = "", end_time: str = "") -> str:
        """查询当前用户日历里的日程列表。默认查从现在起未来 7 天。

        Args:
            days: 查多少天，最多 365。没给 start_time 时从现在开始算；给了就从 start_time 开始算。
            start_time: 开始时间，格式 "YYYY-MM-DD HH:MM"；留空表示从现在开始。
            end_time: 结束时间，格式 "YYYY-MM-DD HH:MM"；留空表示从开始时间往后 days 天。
        """
        begin = parse_time(start_time) if start_time else now()
        if begin is None:
            return f'开始时间格式不对："{start_time}"。请用 "YYYY-MM-DD HH:MM" 的格式。'
        if end_time:
            finish = parse_time(end_time)
            if finish is None:
                return f'结束时间格式不对："{end_time}"。请用 "YYYY-MM-DD HH:MM" 的格式。'
        else:
            finish = begin + timedelta(days=min(max(days, 1), MAX_DAYS))
        if finish <= begin:
            return "结束时间必须晚于开始时间。"
        try:
            data = client.call(
                "GET",
                f"{api()}/events",
                params={"timeMin": to_iso(begin), "timeMax": to_iso(finish), "maxResults": 50},
            )
        except DingTalkAPIError as exc:
            return str(exc)
        events = data.get("events") or []
        if not events:
            return f"{begin:%Y-%m-%d %H:%M} 到 {finish:%Y-%m-%d %H:%M} 之间没有日程"

        def shown(moment: dict) -> str:
            # 非全天日程有 dateTime，全天日程只有 date
            return moment.get("dateTime") or moment.get("date") or "?"

        lines = [
            f"{index}. [id={event.get('id', '')}] {event.get('summary', '')}："
            f"{shown(event.get('start') or {})} 至 {shown(event.get('end') or {})}"
            for index, event in enumerate(events, start=1)
        ]
        return "\n".join(lines)

    @tool
    def delete_schedule(event_id: str) -> str:
        """删除一条日程。会议不开了、用户说"取消 / 删掉那个会 / 那条日程"时用。

        Args:
            event_id: 日程 id（用 list_schedules 查到的 id）。
        """
        try:
            client.call("DELETE", f"{api()}/events/{event_id}")
        except DingTalkAPIError as exc:
            return str(exc)
        return f"已删除日程 {event_id}"

    return [create_schedule, list_schedules, delete_schedule]
