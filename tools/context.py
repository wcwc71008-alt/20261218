"""工具的运行时上下文：当前是哪个钉钉用户在和我们说话。

worker 线程在调用 Agent 之前设置；这次调用里执行的模型、工具、子代理都能读到。
这样工具函数不用让模型每次都传 userid（查"我的信息"、给我建待办时，直接用当前用户的）。

用 contextvars 而不是 threading.local：框架会把工具放到别的线程里执行，线程本地变量带不过去；
上下文变量会随任务一起被复制过去。
"""

from contextvars import ContextVar

_current: ContextVar[tuple[str, str] | None] = ContextVar("dingtalk_current_user", default=None)


def set_current_user(user_id: str, user_name: str) -> None:
    _current.set((user_id, user_name))


def clear_current_user() -> None:
    _current.set(None)


def current_user_id() -> str:
    info = _current.get()
    return info[0] if info else ""


def current_user_name() -> str:
    info = _current.get()
    return info[1] if info else ""
