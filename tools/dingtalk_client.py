"""钉钉 OpenAPI 客户端：统一获取 access_token、发请求、把报错翻译成中文。

access_token 有效期 2 小时。拿到后缓存在内存里，到期前 2 分钟自动重新获取，工具函数只管调用。

两类接口的鉴权方式不一样，call() 里按域名自动区分（见 is_legacy_url）：
- 新版接口（api.dingtalk.com/v1.0/...）：token 放请求头 x-acs-dingtalk-access-token；出错时 HTTP 状态码不是 2xx。
- 旧版接口（oapi.dingtalk.com/...）：token 放 URL 查询参数 access_token；出错时 HTTP 仍是 200，
  但返回体里的 errcode 不是 0。
"""

import threading
import time

import requests

TOKEN_URL = "https://api.dingtalk.com/v1.0/oauth2/accessToken"
USER_GET_URL = "https://oapi.dingtalk.com/topapi/v2/user/get"
# 旧版接口里表示"token 无效或已过期"的错误码：40014 不合法的 token、42001 token 已过期、40001 token 无效
BAD_TOKEN_ERRCODES = {40001, 40014, 42001}
# 常见报错后面补一句人话，模型看到后能直接告诉用户该怎么办
HINTS = {
    "AccessTokenPermissionDenied": "（这个接口的应用权限还没开通：到开发者后台的「权限管理」里搜接口名开通）",
}


def is_legacy_url(url: str) -> bool:
    """旧版接口的判定：域名是 oapi.dingtalk.com。"""
    return "oapi.dingtalk.com" in url


class DingTalkAPIError(Exception):
    """钉钉接口调用失败。message 是可以直接给模型和用户看的中文说明。"""


class DingTalkClient:
    """一个进程里共用一个实例（多个 worker 线程共享，内部加了锁）。"""

    def __init__(self, client_id: str, client_secret: str, timeout: float = 10.0) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expire_at = 0.0
        self._union_ids: dict[str, str] = {}  # userid → unionId，同一个用户只向钉钉查一次

    # ---------------- access_token ----------------
    def get_access_token(self, refresh: bool = False) -> str:
        """返回可用的 access_token；没有或快到期就重新获取。refresh=True 强制重新获取。"""
        with self._lock:
            if refresh or self._token is None or time.time() > self._expire_at - 120:
                data = self._request(
                    "POST", TOKEN_URL, json_body={"appKey": self._client_id, "appSecret": self._client_secret}
                )
                token = data.get("accessToken")
                if not token:
                    raise DingTalkAPIError(f"获取 access_token 失败，钉钉返回：{data}")
                self._token = token
                self._expire_at = time.time() + int(data.get("expireIn", 7200))
            return self._token

    def get_union_id(self, userid: str) -> str:
        """userid → unionId。钉钉的待办、日程接口要在路径里带 unionId，所以先换算一次并缓存。"""
        with self._lock:
            cached = self._union_ids.get(userid)
        if cached:
            return cached
        result = self.call("POST", USER_GET_URL, form={"userid": userid}).get("result") or {}
        union_id = result.get("unionid", "")
        if not union_id:
            raise DingTalkAPIError(f"没有查到 userid 为 {userid} 的用户的 unionId")
        with self._lock:
            self._union_ids[userid] = union_id
        return union_id

    # ---------------- 通用请求 ----------------
    def call(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        form: dict | None = None,
    ) -> dict:
        """发请求，返回钉钉返回的 JSON 字典。

        params：URL 查询参数（GET 接口用）。
        json_body：请求体是 JSON（新版接口基本都是）。
        form：请求体是表单（少数旧版接口，例如查询用户详情）。
        token 失效时自动换一个新 token 重试一次。
        """
        legacy = is_legacy_url(url)
        for attempt in (1, 2):
            token = self.get_access_token(refresh=(attempt == 2))
            query = dict(params or {})
            headers = {}
            if legacy:
                query["access_token"] = token
            else:
                headers["x-acs-dingtalk-access-token"] = token
            try:
                response = requests.request(
                    method,
                    url,
                    params=query or None,
                    headers=headers,
                    json=json_body,
                    data=form,
                    timeout=self._timeout,
                )
            except requests.RequestException as exc:
                raise DingTalkAPIError(f"连接钉钉服务器失败（{type(exc).__name__}）") from exc
            try:
                data = response.json()
            except ValueError:
                data = {}
            if response.status_code >= 300:
                if response.status_code == 401 and attempt == 1:
                    continue  # token 被钉钉判定失效：换新 token 再试一次
                code = str(data.get("code", ""))
                message = str(data.get("message", response.text[:200]))
                hint = HINTS.get(code.split(".")[-1], "")
                raise DingTalkAPIError(
                    f"钉钉接口返回错误：HTTP {response.status_code}，code={code}，message={message}{hint}"
                )
            errcode = data.get("errcode", 0) if legacy else 0
            if errcode:
                if errcode in BAD_TOKEN_ERRCODES and attempt == 1:
                    continue
                raise DingTalkAPIError(f"钉钉接口返回错误：errcode={errcode}，errmsg={data.get('errmsg', '')}")
            return data
        raise DingTalkAPIError("钉钉接口调用失败：更换 access_token 后仍然不成功")

    # ---------------- 内部 ----------------
    def _request(self, method: str, url: str, *, json_body: dict | None = None) -> dict:
        """获取 token 这一步自己不能依赖 token，单独发。json_body 是项目里的叫法，requests 认的参数叫 json。"""
        try:
            response = requests.request(method, url, json=json_body, timeout=self._timeout)
        except requests.RequestException as exc:
            raise DingTalkAPIError(f"连接钉钉服务器失败（{type(exc).__name__}）") from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 300:
            raise DingTalkAPIError(
                f"获取 access_token 失败：请检查 .env 里的 DINGDING_ID / DINGDING_SECRET 是否填对"
                f"（HTTP {response.status_code}，code={data.get('code', '')}，message={data.get('message', '')}）"
            )
        return data


_client: DingTalkClient | None = None


def get_client() -> DingTalkClient:
    """整个进程共用一个客户端：所有 worker 的工具共享同一份 access_token 缓存。"""
    global _client
    if _client is None:
        from config import DINGDING_ID, DINGDING_SECRET  # 延迟导入，避免循环导入

        _client = DingTalkClient(DINGDING_ID, DINGDING_SECRET)
    return _client
