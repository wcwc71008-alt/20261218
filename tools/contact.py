"""通讯录类工具：查询钉钉用户的详细信息。

接口：查询用户详情  POST https://oapi.dingtalk.com/topapi/v2/user/get
权限：成员信息读权限（权限点 qyapi_get_member），在开发者后台「权限管理」里开通
"""

from langchain_core.tools import BaseTool, tool

from tools.context import current_user_id
from tools.dingtalk_client import USER_GET_URL, DingTalkAPIError, DingTalkClient


def build_tools(client: DingTalkClient) -> list[BaseTool]:
    """创建这一类工具。client 由所有工具共用。"""

    @tool
    def get_user_detail(userid: str = "") -> str:
        """查询钉钉用户的详细信息：姓名、职位、所属部门 id、手机号、邮箱等。

        Args:
            userid: 要查询的用户的 userid。查"我自己/当前用户"时留空。
        """
        target = userid.strip() or current_user_id()
        if not target:
            return "无法确定要查询的用户：当前对话里没有 userid。"
        try:
            result = client.call("POST", USER_GET_URL, form={"userid": target}).get("result") or {}
        except DingTalkAPIError as exc:
            return str(exc)
        if not result:
            return f"没有查到 userid 为 {target} 的用户。"

        lines = [f"姓名：{result.get('name', '未知')}", f"userid：{target}"]
        for label, key in (("职位", "title"), ("手机号", "mobile"), ("邮箱", "email"), ("工号", "job_number")):
            if result.get(key):
                lines.append(f"{label}：{result[key]}")
        if result.get("dept_id_list"):
            lines.append("所属部门 id：" + "、".join(str(d) for d in result["dept_id_list"]))
        return "；".join(lines)

    return [get_user_detail]
