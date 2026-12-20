"""时间换算。

模型给出的是 "2026-12-21 15:00" 这样的字符串；钉钉待办接口要毫秒时间戳，日程接口要 ISO-8601 字符串。
统一按北京时间处理（本机和用户都在东八区）。
"""

from datetime import datetime, timedelta, timezone

CN_TZ = timezone(timedelta(hours=8))
TIME_FORMATS = (
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H",
    "%Y-%m-%d",
)


def parse_time(text: str) -> datetime | None:
    """把模型给的时间字符串解析成带时区的 datetime；解析不了返回 None。"""
    text = text.strip()
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=CN_TZ)
        except ValueError:
            continue
    return None


def now() -> datetime:
    return datetime.now(CN_TZ)


def to_ms(moment: datetime) -> int:
    """datetime → 毫秒时间戳（待办接口用）。"""
    return int(moment.timestamp() * 1000)


def to_iso(moment: datetime) -> str:
    """datetime → ISO-8601，例如 2026-12-21T15:00:00+08:00（日程接口用）。"""
    return moment.isoformat()


def fmt_ms(milliseconds: int | float | None) -> str:
    """毫秒时间戳 → "2026-12-21 15:00"，给模型和用户看。"""
    if not milliseconds:
        return "未设置"
    return datetime.fromtimestamp(milliseconds / 1000, CN_TZ).strftime("%Y-%m-%d %H:%M")
